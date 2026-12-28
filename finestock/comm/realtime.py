"""증권사와 무관한 웹소켓 수신 공통 처리: 접속, 수신 루프, 끊김 알림, 재접속, 구독 복원.

증권사 클래스는 자기 형식에 따라 다른 부분만 채운다.
  _send_subscription(channel, key, status)  구독·해지 메시지 하나를 보낸다
  _handle_message(raw)                      받은 프레임 하나를 해석해 큐에 넣는다
  _before_connect / _after_connect / _restore_subscriptions / _on_connection_end  (필요할 때만)
"""
import asyncio
from datetime import datetime, timedelta, timezone

import websockets
from loguru import logger

from finestock.model import StreamEvent, StreamEventKind
from .subscription import NoAnswer, SubscriptionMixin


class RealtimeClient(SubscriptionMixin):
    _KST = timezone(timedelta(hours=9))
    _NOTICE_CHANNELS = ()          # 주문통보 채널. 처리에 실패하면 PARSE_ERROR가 아니라 NOTICE_ERROR로 알린다
    _CLOSE_AFTER_RUN = True        # stop()으로 수신이 끝나면 연결도 닫는지. KIS·키움은 열어 둔다(기존 동작)
    _RESUBSCRIBE_INTERVAL = 0.2    # 초. 재접속 뒤 구독 메시지 사이 간격

    def __init__(self):
        super().__init__()
        self.ws = None
        self.queue = None
        self.event_queue = None
        self.is_run = False
        self.dropped_frames = 0    # 해석·복호화하지 못해 버린 프레임 수(PARSE_ERROR·NOTICE_ERROR 이벤트와 같이 센다)
        self._subscriptions = {}   # (channel, key) -> True. 재접속 때 복원할 구독 목록
        self._confirmed_channels = set()  # 서버가 한 번이라도 구독을 승인한 채널
        self._reconnecting = False        # run()이 끊긴 연결을 다시 맺는 중
        self._session_replaced = False    # 같은 앱키의 다른 연결에 밀려났다. 다시 접속하면 서로를 계속 끊는다

    # --- 증권사별로 채우는 부분 -----------------------------------------------
    async def _send_subscription(self, channel, key, status):
        raise NotImplementedError

    async def _handle_message(self, raw):
        raise NotImplementedError

    async def _before_connect(self):
        """접속 직전(예: 실시간 접속키 발급)."""

    async def _after_connect(self):
        """접속 직후(예: 로그인 메시지 전송)."""

    async def _restore_subscriptions(self):
        await self._restore_entries(list(self._subscriptions))

    def _on_connection_end(self):
        """연결이 끊기거나 수신이 끝났을 때 그 연결에 딸린 상태를 정리한다."""

    def _end_connection(self):
        self._on_connection_end()
        self._reset_subscription_state()

    # --- 이벤트 ---------------------------------------------------------------
    def set_event_queue(self, queue):
        """Inject a queue for stream status/error events (StreamEvent), separate from the data queue."""
        self.event_queue = queue

    def add_event(self, event):
        if self.event_queue is not None:
            self.event_queue.put(event)

    @classmethod
    def _now_kst(cls):
        return datetime.now(cls._KST).isoformat(timespec="seconds")

    def _emit(self, kind, detail="", tr_id=None, key=None, **extra):
        """상태·오류 이벤트를 이벤트 큐로 보낸다(큐가 없으면 카운터만)."""
        if kind in (StreamEventKind.PARSE_ERROR, StreamEventKind.NOTICE_ERROR):
            self.dropped_frames += 1
        self.add_event(StreamEvent(kind, self._now_kst(), detail, tr_id, key, **extra))

    def _emit_parse_error(self, detail, tr_id=None, key=None):
        """해석하지 못한 실시간 프레임을 PARSE_ERROR 이벤트로 알린다(이벤트 큐가 없으면 로그만)."""
        logger.warning(f"[{type(self).__name__}.run] {tr_id} {detail}")
        self._emit(StreamEventKind.PARSE_ERROR, detail, tr_id, key)

    def _emit_frame_error(self, error, tr_id=None, key=None):
        """프레임 하나의 처리 실패를 알린다. 수신은 계속한다. 주문통보는 주문 증거가 유실됐을 수 있어
        NOTICE_ERROR로 구분하고, 계좌·주문 내용이 새지 않게 오류 종류만 남긴다."""
        if tr_id not in self._NOTICE_CHANNELS:
            self._emit_parse_error(f"parse failed: {type(error).__name__}: {error}", tr_id, key)
            return
        detail = f"order notice failed: {type(error).__name__}"
        logger.error(f"[{type(self).__name__}.run] {tr_id} {detail}")
        self._emit(StreamEventKind.NOTICE_ERROR, detail, tr_id)

    # --- 접속·구독 -------------------------------------------------------------
    async def connect(self, callback=None):
        """접속한다. 실패하면 예외를 그대로 던진다."""
        await self._before_connect()
        self.ws = await websockets.connect(self.DOMAIN_WS)
        self._reset_subscription_state()
        self._session_replaced = False
        await self._after_connect()
        logger.debug(f"[{type(self).__name__}] websocket connected")
        self._emit(StreamEventKind.CONNECTED, self.DOMAIN_WS)
        if callback is not None:
            callback()

    async def disconnect(self, callback=None):
        """수신을 멈추고 연결을 닫는다. 구독 목록도 비운다. 연결 전이나 이미 닫힌 뒤에 불러도 된다."""
        self.stop()
        self._subscriptions.clear()
        self._confirmed_channels.clear()
        self._managed.clear()
        self._restore_timeouts.clear()
        self._end_connection()
        await self._close_quietly(self.ws)
        if callback is not None:
            callback()

    def stop(self):
        self.is_run = False

    async def _subscribe(self, channel, key, status=True):
        """구독·해지를 보내고, 재접속 때 복원할 목록을 갱신한다."""
        await self._send_tracked(channel, key, status)
        entry = (channel, key or "")
        if status:
            self._subscriptions[entry] = True
        else:
            self._subscriptions.pop(entry, None)
            self._managed.discard(entry)
            self._accepted.discard(entry)

    def _handle_subscription_ack(self, channel, ok, code="", message="", keys=None, on=None):
        """구독·해지에 대한 서버 응답을 처리한다. 승인은 SUBSCRIBED, 거절은 로그와 SUBSCRIBE_ERROR 이벤트로 알린다.

        keys와 on은 _settle 참고. recv_*()로 구독했고 한 번도 승인된 적 없는 채널은 재접속 때 복원할 목록에서도 뺀다. LS는 없는
        채널을 구독하면 거절한 뒤 연결을 끊어서(2026-12-24 실서버), 그대로 두면 재접속과 거절이 끝없이 되풀이된다. 승인된 적이
        있는 채널의 거절은 종목 하나의 문제일 수 있어 목록을 건드리지 않는다.
        """
        sent, sure = self._settle(channel, ok, code, message, keys, on)
        if ok:
            self._confirmed_channels.add(channel)
            self._report_settled(sent, sure)
            return
        if channel not in self._confirmed_channels and (sent is None or not sent.confirm):
            for entry in [entry for entry in self._subscriptions if entry[0] == channel]:
                del self._subscriptions[entry]
        detail = f"subscription rejected [{code}]"
        if message and not self._is_notice(channel) and not (sent is not None and self._is_notice(sent.channel)):
            detail += f" {message}"  # 주문통보 쪽 문구에는 계좌 정보가 섞일 수 있다
        logger.error(f"[{type(self).__name__}.run] {channel} {detail}")
        known = sure and not self._is_notice(sent.channel)
        self._emit(StreamEventKind.SUBSCRIBE_ERROR, detail, sent.channel if known else channel,
                   self._symbol(sent.channel, sent.key) if known else None)

    @staticmethod
    async def _close_quietly(ws):
        if ws is None:
            return
        try:
            await ws.close()
        except Exception as e:  # 이미 끊긴 연결을 닫다가 난 오류는 할 일이 없다
            logger.debug(f"websocket close failed: {type(e).__name__}")

    async def _process_frame(self, raw):
        """프레임 하나를 처리한다. 해석하지 못하면 알리고 넘어간다. 연결이 끊긴 것만 예외로 낸다."""
        try:
            await self._handle_message(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except websockets.ConnectionClosed:
            raise
        except Exception as e:  # 한 프레임의 오류로 수신을 멈추지 않는다
            self._emit_frame_error(e)

    # --- 수신 루프 -------------------------------------------------------------
    async def _reconnect(self, reason, max_reconnects, backoff, lost_at):
        """끊긴 연결을 다시 열고 구독을 복원한다. 성공하면 True, 포기하면 False."""
        attempt = 0
        unanswered = self._RESTORE_MAX_TIMEOUTS * len(self._managed)  # 응답이 없어 다시 접속하는 것은 이만큼까지 세지 않는다
        while attempt < max_reconnects:
            attempt += 1
            self._emit(StreamEventKind.RECONNECTING, f"attempt {attempt}/{max_reconnects}")
            await asyncio.sleep(min(backoff * (2 ** (attempt - 1)), 60))
            if not self.is_run:
                return False
            previous = self.ws
            try:
                await self.connect()
                await self._restore_subscriptions()
            except Exception as e:
                logger.error(f"[{type(self).__name__}.run] 재접속 실패({attempt}/{max_reconnects}): {e}")
                self._emit(StreamEventKind.RECONNECT_FAILED, f"attempt {attempt}: {e}")
                if self.ws is not previous:  # 접속은 됐지만 로그인·구독 복원에 실패한 연결을 남기지 않는다
                    self._end_connection()
                    await self._close_quietly(self.ws)
                if self._session_replaced:
                    self._emit(StreamEventKind.GIVE_UP, "another connection uses the same app key")
                    return False
                if isinstance(e, NoAnswer) and unanswered > 0:
                    unanswered -= 1
                    attempt -= 1
                continue
            if not self.is_run:  # 재접속하는 사이에 stop()·disconnect()가 불렸다
                await self._close_quietly(self.ws)
                return False
            self._emit(StreamEventKind.RESUBSCRIBED, f"{len(self._subscriptions)} subscriptions")
            self._emit(StreamEventKind.GAP, reason, gap_start=lost_at, gap_end=self._now_kst())
            return True
        self._emit(StreamEventKind.GIVE_UP, f"reconnect failed {max_reconnects} times")
        return False

    async def _lost_connection(self, reason, auto_reconnect, max_reconnects, backoff):
        """연결이 끊겼을 때: 이벤트를 내고, 옵트인이면 재접속한다. 계속 수신할 수 있으면 True."""
        lost_at = self._now_kst()
        logger.error(f"[{type(self).__name__}.run] 웹소켓 연결이 끊어졌습니다: {reason}")
        self._emit(StreamEventKind.DISCONNECTED, reason)
        self._end_connection()
        self._reading_ws = None  # 다시 접속해 구독을 복원하는 동안에는 복원하는 쪽이 읽는다
        await self._close_quietly(self.ws)
        if auto_reconnect and self._session_replaced:
            self._emit(StreamEventKind.GIVE_UP, "another connection uses the same app key")
            return False
        if not auto_reconnect:
            return False
        self._reconnecting = True
        try:
            return await self._reconnect(reason, max_reconnects, backoff, lost_at)
        finally:
            self._reconnecting = False

    async def run(self, *, auto_reconnect=False, max_reconnects=5, reconnect_backoff=1.0, heartbeat_timeout=None):
        """수신 루프. stop()할 때까지 해석한 시세·호가·통보를 데이터 큐에 넣는다.

        상태·오류는 set_event_queue()로 등록한 큐에 StreamEvent로 나간다(등록하지 않으면 로그만). 프레임 하나를
        해석하지 못하면 알리고 계속 받는다. 연결이 끊기면 서버가 정상 종료한 경우를 포함해 DISCONNECTED를 낸다.
        auto_reconnect=True면 끊겼을 때 reconnect_backoff초부터 두 배씩(최대 60초) 늘려 가며 max_reconnects번
        다시 접속하고 구독을 복원한다. 복원한 뒤 GAP 이벤트로 끊긴 구간을 알리니 호출자가 REST로 보충한다.
        heartbeat_timeout(초)을 주면 그 시간 동안 아무 프레임도 오지 않을 때 HEARTBEAT_TIMEOUT 이벤트를 내고
        연결이 끊긴 것으로 처리한다(기본은 끔). 거래가 뜸한 종목만 구독하면 정상이어도 프레임이 없을 수 있다.

        run()은 시작할 때의 연결에 묶인다. 수신 중에 connect()를 다시 부르면 이 루프는 끝나므로 run()도 다시 부른다.
        """
        ws = self.ws
        if ws is None:
            raise RuntimeError(f"{type(self).__name__} websocket is not connected; call connect() first")
        loop = asyncio.get_running_loop()
        self.is_run = True
        self._reading_ws = ws
        last_received = loop.time()
        try:
            while self.is_run and self.ws is ws:
                if self._pumping:  # run() 전에 부른 subscribe_*()가 응답을 읽고 있다. 두 곳에서 동시에 읽을 수 없다
                    await asyncio.sleep(0.01)
                    last_received = loop.time()
                    continue
                lost = None
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1)
                except asyncio.TimeoutError:
                    if heartbeat_timeout and loop.time() - last_received > heartbeat_timeout:
                        self._emit(StreamEventKind.HEARTBEAT_TIMEOUT, f"no frame for {heartbeat_timeout:g}s")
                        lost = "heartbeat timeout"
                except Exception as e:  # 수신 자체가 실패하면 다시 받아도 같은 오류라 끊긴 것으로 본다
                    lost = f"{type(e).__name__}: {e}"
                else:
                    if self.ws is not ws:
                        break
                    last_received = loop.time()
                    try:
                        await self._process_frame(raw)
                    except websockets.ConnectionClosed as e:  # PING 응답을 보내는 중에 끊긴 경우
                        lost = f"{type(e).__name__}: {e}"

                if lost is None:
                    continue
                if not self.is_run or self.ws is not ws:  # stop()·disconnect()로 닫았거나 연결이 교체됐다
                    break
                alive = await self._lost_connection(lost, auto_reconnect, max_reconnects, reconnect_backoff)
                ws, last_received = self.ws, loop.time()  # 재접속을 시도했으면 새 연결이 들어 있다
                self._reading_ws = ws if alive else None
                if not alive:
                    break
        finally:
            replaced = self.ws is not ws
            if self._reading_ws is ws:
                self._reading_ws = None
            if replaced:
                logger.warning(f"[{type(self).__name__}.run] 연결이 교체되어 이전 수신을 끝냅니다")
            else:
                self.is_run = False
                if self._CLOSE_AFTER_RUN:
                    self._end_connection()
                else:
                    self._on_connection_end()
                    self._pause_subscription_state()
            if replaced or self._CLOSE_AFTER_RUN:
                await self._close_quietly(ws)
