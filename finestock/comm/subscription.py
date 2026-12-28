"""실시간 구독의 승인 확인. RealtimeClient가 상속해 쓴다.

보낸 구독을 순서대로 적어 두고(_sent) 서버 응답과 짝을 맞춘다. 응답에 종목이 없는 증권사(LS·DB 모의·키움)는 보낸 순서로
짝을 맞추므로 한 번에 하나씩만 보내고, 응답을 한 번이라도 놓치면 그 연결의 응답을 더는 믿지 않는다.
"""
import asyncio

import websockets

from finestock.model import StreamEventKind, SubscriptionResult, SubscriptionStatus


class NoAnswer(Exception):
    """재접속 뒤 구독 하나의 응답이 오지 않았다. 연결은 됐으므로 접속 실패로 세지 않는다."""


class _Sent:
    """서버 응답을 기다리는 구독(status=True)이나 해지 하나."""

    def __init__(self, channel, key, status, confirm):
        self.channel, self.key, self.status, self.confirm = channel, key, status, confirm
        self.accepted = None  # None 대기 중, True 승인, False 거절
        self.lost = False     # 응답 전에 연결이 끝났다
        self.cancelled = False  # 응답을 기다리는 사이에 같은 종목을 해지했다
        self.code = self.message = None
        self.tries = 0        # 서버가 잠시 뒤 다시 신청하라고 해 다시 보낸 횟수(DB)

    @property
    def done(self):
        return self.accepted is not None or self.lost


class SubscriptionMixin:
    _ACK_HAS_KEY = False       # 응답에 늘 종목이 있는지(KIS·NH). 없으면 보낸 순서로 짝을 맞춘다
    _SEND_INTERVAL = 0.0       # 초. 승인을 확인하며 보내는 구독 사이의 최소 간격. 증권사의 초당 전송 한도에 맞춘다
    _TEMPORARY_ACK_CODES = frozenset()  # 종목이 아니라 세션·전송량 때문에 거절한 코드. 복원 목록에서 빼지 않는다
    _RESTORE_ACK_TIMEOUT = 8   # 초. 재접속 뒤 종목마다 승인을 기다리는 시간
    _RESTORE_MAX_TIMEOUTS = 3  # 같은 종목이 이만큼 잇달아 응답이 없으면 복원 목록에서 뺀다

    def __init__(self):
        super().__init__()
        self._sent = []              # 응답을 기다리는 _Sent. 보낸 순서다
        self._accepted = set()       # 이 연결에서 승인된 (channel, key)
        self._managed = set()        # subscribe_*()로 승인받은 것. 재접속 때도 승인을 확인한다
        self._ack_lost = False       # 응답을 놓쳐 이 연결에서는 짝을 맞출 수 없다
        self._ack_missed = False     # 응답을 놓쳤지만 종목이 적힌 응답은 여전히 가릴 수 있다(KIS·NH)
        self._restore_timeouts = {}  # (channel, key) -> 잇달아 응답이 없던 접속 수
        self._reading_ws = None      # run()이 읽고 있는 연결
        self._pumping = False        # subscribe_*()나 복원이 직접 읽는 중. 그동안 run()은 읽지 않는다
        self._lock_of_loop = (None, None)
        self._last_sent = 0.0        # 마지막으로 구독을 보낸 시각(이벤트 루프 기준)

    # --- 증권사별로 바꿀 수 있는 부분 --------------------------------------------
    def _price_channel(self, code, exchange):
        """체결가 구독의 (channel, key)."""
        raise NotImplementedError

    def _index_channel(self, code):
        """지수 구독의 (channel, key)."""
        raise NotImplementedError

    def _symbol(self, channel, key):
        """이벤트에 넣을 종목코드. key에서 거래소 접두어·접미어를 뗀 값이다."""
        return str(key or "").strip()

    @staticmethod
    def _ack_keys(body):
        """NH·DB 응답의 body.tr_key. 그 채널(DB 실전은 연결)에서 구독 중인 종목 전체다. 없거나 비었으면 None이다(DB 모의).

        NH는 숫자를 섞어 보내기도 하고, 이미 구독 중이라는 응답(WSS10014)에서는 목록 대신 종목 하나를 문자열로 보낸다
        (2026-12-28 실전 실측).
        """
        keys = body.get("tr_key") if isinstance(body, dict) else None
        if not isinstance(keys, list):
            keys = [keys] if keys else []
        return [str(key) for key in keys] or None

    def _is_notice(self, channel):
        return channel in self._NOTICE_CHANNELS

    def _tracks(self, channel):
        """응답과 짝을 맞출 채널인지. 주문통보는 증권사마다 따로 처리한다."""
        return not self._is_notice(channel)

    def _lane(self, channel):
        """응답이 서로 헷갈릴 수 있는, 아직 답을 받지 못한 것들. 응답에 채널이 있으면 같은 채널끼리다."""
        return [sent for sent in self._sent if sent.channel == channel]

    def _login_state(self):
        """구독해도 되면 True, 아직이면 None, 로그인이 거절됐으면 (코드, 문구)."""
        return True

    async def _prepare_restore(self):
        """재접속 뒤 구독을 다시 보내기 전에 기다릴 것(키움의 로그인 승인). 구독 잠금 안에서 부른다."""

    # --- 공개 함수 -------------------------------------------------------------
    async def subscribe_price(self, code, *, exchange=None, timeout=8.0):
        """종목 하나의 실시간 체결가를 구독하고 서버의 승인을 기다려 SubscriptionResult로 돌려준다.

        run() 전에도 수신 중에도 부를 수 있다. 기다리는 동안 온 다른 시세와 통보는 평소처럼 큐에 들어간다. run()이 도는
        이벤트 루프에서 부른다(다른 스레드에서는 asyncio.run_coroutine_threadsafe). 여러 곳에서 불러도 하나씩 처리한다.
        timeout은 자기 차례가 된 뒤부터 잰 초다. 이미 승인된 종목이면 다시 보내지 않고 ACCEPTED다.

        승인된 종목만 재접속 때 복원하며, 복원할 때도 종목마다 승인을 확인한다. 승인은 시세가 온다는 보장이 아니다. KIS·NH·키움과
        DB 모의는 없는 종목코드도 승인한다(2026-12-28 실측). LS는 finestock이 종목 목록으로 먼저 거른다. reconnect_required가 True면 이 연결로는 더 확인할 수 없어 다시 접속해야 한다.
        LS·DB·키움에서는 응답 전에 recv_price()·recv_orderbook()·해지와 섞어 부르지 않는다.
        """
        self._check_subscription(code, timeout)
        return await self._subscribe_and_wait(*self._price_channel(code, exchange), code, timeout)

    async def subscribe_index(self, code, *, timeout=8.0):
        """지수 하나의 실시간 체결을 구독하고 승인을 기다린다. code는 recv_index와, 나머지는 subscribe_price와 같다."""
        self._check_subscription(code, timeout)
        return await self._subscribe_and_wait(*self._index_channel(code), code, timeout)

    @staticmethod
    def _check_subscription(code, timeout):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a non-empty subscription key")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < float("inf"):
            raise ValueError("timeout must be a positive number of seconds")

    # --- 보내기와 기다리기 -------------------------------------------------------
    def _subscribe_lock(self):
        loop = asyncio.get_running_loop()
        if self._lock_of_loop[0] is not loop:  # 같은 객체를 asyncio.run()마다 새 루프에서 쓸 수 있다
            self._lock_of_loop = (loop, asyncio.Lock())
        return self._lock_of_loop[1]

    async def _send_tracked(self, channel, key, status=True, confirm=False):
        sent = _Sent(channel, key or "", status, confirm)
        loop = asyncio.get_running_loop()
        if confirm and self._last_sent + self._SEND_INTERVAL > loop.time():
            await asyncio.sleep(self._last_sent + self._SEND_INTERVAL - loop.time())
        self._last_sent = loop.time()
        if not status:
            for waiting in self._sent:
                if waiting.status and (waiting.channel, waiting.key) == (sent.channel, sent.key):
                    waiting.cancelled = True
        if not self._tracks(channel):
            await self._send_subscription(channel, key, status)
            return sent
        self._sent.append(sent)
        try:
            await self._send_subscription(channel, key, status)
        except BaseException:
            if sent in self._sent:
                self._sent.remove(sent)
            raise
        return sent

    async def _subscribe_and_wait(self, channel, key, code, timeout):
        if self.ws is None:
            raise RuntimeError(f"{type(self).__name__} websocket is not connected; call connect() first")

        def result(status, sent=None, *, broker=(None, None)):
            code_, message = (sent.code, sent.message) if sent is not None else broker
            return SubscriptionResult(code, status, code_, message, self._ack_lost and self.ws is ws)

        async with self._subscribe_lock():
            ws, entry = self.ws, (channel, key)
            if entry in self._accepted:
                self._keep(entry)
                return result(SubscriptionStatus.ACCEPTED)
            if self._ack_lost:
                return result(SubscriptionStatus.TIMEOUT)
            deadline = asyncio.get_running_loop().time() + timeout
            sent = None
            try:
                await self._wait_until(lambda: self._login_state() is not None, deadline, ws)
                state = self._login_state()
                if state is not None and state is not True:
                    return result(SubscriptionStatus.REJECTED, broker=state)
                ready = state is True
                if ready and not self._ACK_HAS_KEY:  # 앞서 recv_*()로 보낸 것의 응답을 이 종목의 응답으로 읽지 않는다
                    ready = await self._wait_until(lambda: not self._lane(channel), deadline, ws)
                    self._ack_lost = self._ack_lost or (not ready and self.ws is ws)
                if ready:
                    sent = await self._send_tracked(channel, key, confirm=True)
                    await self._wait_until(lambda: sent.done, deadline, ws)
            except (websockets.ConnectionClosed, OSError):
                return result(SubscriptionStatus.DISCONNECTED)
            finally:
                if sent is not None and not sent.done and self.ws is ws:  # 시간 초과나 취소. 응답이 늦게 올 수 있다
                    self._forget(sent)
            if self.ws is not ws or (sent is not None and sent.lost):
                return result(SubscriptionStatus.DISCONNECTED)
            if sent is None or sent.accepted is None:
                return result(SubscriptionStatus.TIMEOUT)
            if not sent.accepted:
                return result(SubscriptionStatus.REJECTED, sent)
            if not sent.cancelled:
                self._keep(entry)
            return result(SubscriptionStatus.ACCEPTED, sent)

    def _keep(self, entry):
        self._subscriptions[entry] = True
        self._managed.add(entry)

    def _forget(self, sent):
        """응답을 더 기다리지 않는다. 종목으로 가릴 수 없는 증권사는 이 연결의 다음 응답을 믿을 수 없게 된다."""
        if sent in self._sent:
            self._sent.remove(sent)
        if self._ACK_HAS_KEY:
            self._ack_missed = True
        else:
            self._ack_lost = True

    async def _wait_until(self, ready, deadline, ws):
        """ready()가 참이 될 때까지 기다린다. run()이 읽고 있으면 맡기고, 아니면 직접 읽는다. 시간이 지나면 False."""
        loop = asyncio.get_running_loop()
        while not ready():
            left = deadline - loop.time()
            if left <= 0 or self.ws is not ws:
                return False
            if self._reading_ws is ws:
                await asyncio.sleep(min(left, 0.01))
                continue
            self._pumping = True
            try:
                raw = await asyncio.wait_for(ws.recv(), min(left, 1))
            except asyncio.TimeoutError:
                continue
            finally:
                self._pumping = False
            await self._process_frame(raw)
        return True

    # --- 응답 처리 -------------------------------------------------------------
    def _settle(self, channel, ok, code="", message="", keys=None, on=None):
        """서버 응답을 보낸 구독과 짝짓는다. (짝, 어느 종목인지 확실한지)를 돌려준다. 짝이 없으면 (None, False).

        keys는 응답에 적힌 종목 목록, on은 구독(True)·해지(False) 응답인지다. 모르면 None이다. DB 실전의 keys는 이 연결에서
        구독 중인 전체 목록이라 해지한 종목은 들어 있지 않다. 종목이 없는 응답은, 앞에서 놓친 응답이 있으면 그것의 늦은
        응답일 수 있어 짝짓지 않는다.
        """
        if keys is None and (self._ack_missed or self._ack_lost):
            return None, False
        lane = self._sent if channel is None else self._lane(channel)
        candidates = [sent for sent in lane if on is None or sent.status == on]
        matched = [sent for sent in candidates if sent.key in keys] if keys else candidates
        if on is False:
            matched = matched or candidates
        if not matched:
            return None, False
        sent = matched[0]
        self._sent.remove(sent)
        sent.accepted, sent.code, sent.message = bool(ok), str(code) if code not in (None, "") else None, message or None
        entry = (sent.channel, sent.key)
        if ok and sent.status:
            if not sent.cancelled:
                self._accepted.add(entry)
        elif ok:
            self._accepted.discard(entry)
        return sent, bool(keys) or len(candidates) == 1

    def _report_settled(self, sent, sure):
        """승인을 SUBSCRIBED로 알린다. 어느 종목인지 확실하지 않으면 key는 None이다."""
        if sent is not None and sent.status and sent.accepted and not self._is_notice(sent.channel):
            self._emit(StreamEventKind.SUBSCRIBED, "", sent.channel, self._symbol(sent.channel, sent.key) if sure else None)

    def _reset_subscription_state(self):
        """연결이 끝났거나 새로 맺었을 때. 기다리던 구독은 응답을 받지 못한 것으로 끝낸다."""
        for sent in self._sent:
            sent.lost = True
        self._sent.clear()
        self._accepted.clear()
        self._ack_lost = self._ack_missed = False

    def _pause_subscription_state(self):
        """수신은 끝났지만 연결은 열어 둘 때(KIS·키움의 stop()). 승인 기록은 그대로 두고, 기다리던 응답은 놓친 것으로 적는다."""
        for sent in list(self._sent):
            sent.lost = True
            self._forget(sent)

    # --- 재접속 뒤 복원 ----------------------------------------------------------
    async def _restore_entries(self, entries):
        """subscribe_*()로 받은 종목은 하나씩 승인을 확인하고, recv_*()로 받은 것은 간격을 두고 보내기만 한다."""
        async with self._subscribe_lock():
            await self._prepare_restore()
            confirmed = [entry for entry in entries if entry in self._managed]
            for entry in confirmed:
                if entry in self._managed:  # 앞 종목을 기다리는 사이에 해지했으면 다시 구독하지 않는다
                    await self._restore_confirmed(*entry)
            for entry in entries:
                if entry not in confirmed and entry in self._subscriptions:
                    await self._send_tracked(*entry)
                    await asyncio.sleep(self._RESUBSCRIBE_INTERVAL)

    async def _restore_confirmed(self, channel, key):
        entry, ws = (channel, key), self.ws
        sent = await self._send_tracked(channel, key, confirm=True)
        await self._wait_until(lambda: sent.done, asyncio.get_running_loop().time() + self._RESTORE_ACK_TIMEOUT, ws)
        if sent.accepted:
            self._restore_timeouts.pop(entry, None)
            return
        if sent.accepted is False:
            if sent.code in self._TEMPORARY_ACK_CODES:
                raise ConnectionError(f"subscription refused for now [{sent.code}]")
            self._drop(entry)
            return
        if sent.lost or self.ws is not ws:
            raise ConnectionError("connection changed while restoring subscriptions")
        self._forget(sent)
        symbol, count = self._symbol(channel, key), self._restore_timeouts.get(entry, 0) + 1
        self._restore_timeouts[entry] = count
        if count >= self._RESTORE_MAX_TIMEOUTS:
            self._drop(entry)
            self._emit(StreamEventKind.SUBSCRIBE_ERROR, f"no subscription answer in {count} connections; dropped",
                       channel, symbol)
            if self._ACK_HAS_KEY:
                return
        raise NoAnswer(f"no subscription answer for {symbol}")

    def _drop(self, entry):
        self._subscriptions.pop(entry, None)
        self._managed.discard(entry)
        self._restore_timeouts.pop(entry, None)
