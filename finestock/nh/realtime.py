"""NH 실시간 구독과 수신 프레임 해석. Nh 클래스가 상속해 쓴다."""
import asyncio
import json
import re
from datetime import datetime

from loguru import logger

import finestock
from finestock.comm.support import unsupported


class NhRealtime:
    _ACK_HAS_KEY = True
    _SEND_INTERVAL = 0.11  # 초. 구독 전송 한도는 초당 10건이다
    _TEMPORARY_ACK_CODES = frozenset({"WSS10010", "WSS10015"})  # 전송 속도 초과, 동시 세션 초과(비정상 종료 직후)
    _ALREADY_SUBSCRIBED = "WSS10014"  # 이미 구독 중인 종목. 기존 시세는 계속 온다(2026-12-28 실전 실측)

    # ------------------------------------------------------------------
    # 실시간 (WebSocket)
    # ------------------------------------------------------------------
    async def _after_connect(self):
        self._reset_notice_acks()

    def _on_connection_end(self):
        if self._notice_attempt is not None:
            self._finish_notice_attempt(finestock.StreamEventKind.SUBSCRIBE_ERROR,
                                        "connection closed before order notice acknowledgements")
        self._reset_notice_acks()

    async def disconnect(self, callback=None):
        self._reset_notice_acks()  # 사용자가 직접 끊은 것이라 승인 대기 중이어도 오류로 알리지 않는다
        await super().disconnect(callback)

    async def _restore_subscriptions(self):
        """주문통보 두 채널을 함께 구독했으면 승인 확인(ORDER_NOTICE_READY)까지 다시 거친다."""
        notices = {(channel, "") for channel in self._NOTICE_CHANNELS}
        both = notices <= set(self._subscriptions)
        await self._restore_entries([entry for entry in self._subscriptions if not (both and entry in notices)])
        if both:
            await self._subscribe_account_notices(True)

    REALTIME_PRICE_TR_CDS = {
        finestock.QuoteExchange.KRX: "oc",
        finestock.QuoteExchange.NXT: "nc",
        finestock.QuoteExchange.UNIFIED: "mc",
    }
    REALTIME_ORDERBOOK_TR_CDS = {
        finestock.QuoteExchange.KRX: "ob",
        finestock.QuoteExchange.NXT: "nb",
        finestock.QuoteExchange.UNIFIED: "mb",
    }

    _NOTICE_CHANNELS = ("d2", "d3")
    _NOTICE_ACK_TIMEOUT = 10

    def _finish_notice_attempt(self, kind=None, detail="", tr_id=None):
        self._notice_attempt = None
        if self._notice_ack_timer is not None:
            self._notice_ack_timer.cancel()
            self._notice_ack_timer = None
        if kind is not None:
            self._emit(kind, detail, tr_id)

    def _reset_notice_acks(self):
        self._finish_notice_attempt()
        for acks in self._notice_acks.values():
            acks.clear()

    def _timeout_notice_attempt(self, attempt):
        if self._notice_attempt is attempt:
            self._finish_notice_attempt(finestock.StreamEventKind.SUBSCRIBE_TIMEOUT,
                                        "missing order notice acknowledgements: " + ", ".join(sorted(attempt)))

    @staticmethod
    def _safe_code(rsp_cd):
        return rsp_cd if isinstance(rsp_cd, str) and re.fullmatch(r"(?:IGW|WSS)?[0-9]{5}", rsp_cd) else "unknown"

    def _handle_notice_ack(self, tr_cd, rsp_cd):
        acks = self._notice_acks.get(tr_cd)
        if not acks:
            return
        attempt = acks.popleft()
        if attempt is None and rsp_cd != self.RSP_OK:  # recv_order_status()로 직접 구독한 경우
            self._handle_subscription_ack(tr_cd, False, self._safe_code(rsp_cd))
        if attempt is None or attempt is not self._notice_attempt:
            return
        if rsp_cd != self.RSP_OK:
            code = self._safe_code(rsp_cd)
            self._finish_notice_attempt(finestock.StreamEventKind.SUBSCRIBE_ERROR,
                                        f"order notice subscription rejected ({code})", tr_cd)
            return
        attempt.remove(tr_cd)
        if not attempt:
            self._finish_notice_attempt(finestock.StreamEventKind.ORDER_NOTICE_READY,
                                        "d2 and d3 order notice subscriptions confirmed")

    async def _send_subscription(self, tr_cd, tr_key, status=True, *, notice_attempt=None):
        header = {"token": self.access_token, "tr_type": "1" if status else "2"}
        body = {"tr_cd": tr_cd, "tr_key": tr_key}
        if tr_cd in self._notice_acks:
            if notice_attempt is None and self._notice_attempt is not None:
                self._finish_notice_attempt(finestock.StreamEventKind.SUBSCRIBE_ERROR,
                                            "overlapping order notice requests", tr_cd)
            self._notice_acks[tr_cd].append(notice_attempt)
        await self.ws.send(json.dumps({"header": header, "body": body}))

    async def recv_price(self, code, status=True, *, exchange=None):
        await self._subscribe(*self._price_channel(code, exchange), status)

    def _price_channel(self, code, exchange):
        return self.REALTIME_PRICE_TR_CDS[self._resolve_exchange(exchange)], code

    @unsupported
    async def recv_index(self, code, status=True):
        # krstock 실시간 21채널에 국내 업종지수 체결 채널이 없다(uB는 채권지수). 명세 261218 기준.
        raise NotImplementedError("Nh.recv_index is not supported; NH PLUG offers no domestic index realtime channel")

    @unsupported
    async def subscribe_index(self, code, *, timeout=8.0):
        raise NotImplementedError("Nh.subscribe_index is not supported; NH PLUG offers no domestic index realtime channel")

    async def recv_orderbook(self, code, status=True, *, exchange=None):
        exchange = self._resolve_exchange(exchange)
        tr_cd = self.REALTIME_ORDERBOOK_TR_CDS[exchange]
        await self._subscribe(tr_cd, code, status)

    async def recv_order_status(self, code=None, status=True):
        """인증된 사용자 단위로 국내주식 체결통보를 구독하거나 해제한다. code는 호환용이다."""
        await self._subscribe("d2", "", status)

    async def _subscribe_account_notices(self, status):
        ws = self.ws
        self._finish_notice_attempt()
        attempt = None
        if status:
            if any(self._notice_acks.values()):
                # A response only identifies its channel. An earlier unanswered request could
                # supply the next acknowledgement, so this request cannot establish readiness.
                self._finish_notice_attempt(finestock.StreamEventKind.SUBSCRIBE_ERROR,
                                            "earlier order notice acknowledgements still outstanding")
            else:
                attempt = set(self._NOTICE_CHANNELS)
                self._notice_attempt = attempt
                self._notice_ack_timer = asyncio.get_running_loop().call_later(
                    self._NOTICE_ACK_TIMEOUT, self._timeout_notice_attempt, attempt)
        try:
            for tr_cd in self._NOTICE_CHANNELS:
                if self.ws is not ws:
                    raise RuntimeError("NH order notice connection changed during subscription")
                await self._send_subscription(tr_cd, "", status, notice_attempt=attempt)
                if status:
                    self._subscriptions[(tr_cd, "")] = True
                else:
                    self._subscriptions.pop((tr_cd, ""), None)
        except (Exception, asyncio.CancelledError):
            if attempt is not None and self._notice_attempt is attempt:
                self._finish_notice_attempt(finestock.StreamEventKind.SUBSCRIBE_ERROR,
                                            "order notice subscription send failed")
            raise

    async def recv_trade(self, code=None, status=True):
        await self.recv_order_status(code, status)

    async def _handle_message(self, raw):
        res = json.loads(raw)
        header = res.get('header') or {}
        tr_cd = header.get('tr_cd')
        if 'rsp_cd' in header:
            if tr_cd in self._NOTICE_CHANNELS:
                self._handle_notice_ack(tr_cd, header['rsp_cd'])
            else:
                keys = self._ack_keys(res.get('body'))
                ok = header['rsp_cd'] == self.RSP_OK
                if header['rsp_cd'] == self._ALREADY_SUBSCRIBED:  # recv_*()로 다시 구독한 것은 기존처럼 오류로 알린다
                    ok = any(sent.confirm and sent.key in (keys or ()) for sent in self._lane(tr_cd))
                self._handle_subscription_ack(tr_cd, ok, header['rsp_cd'], header.get('rsp_msg'), keys,
                                              {"1": True, "2": False}.get(str(header.get('tr_type'))))
            return
        if not res.get('body'):
            return
        try:
            self._handle_frame(tr_cd, header.get('tr_key', ''), res['body'])
        except Exception as e:
            self._emit_frame_error(e, tr_cd, header.get('tr_key'))

    def _handle_frame(self, tr_cd, code, body):
        price_exchange = {v: k for k, v in self.REALTIME_PRICE_TR_CDS.items()}.get(tr_cd)
        book_exchange = {v: k for k, v in self.REALTIME_ORDERBOOK_TR_CDS.items()}.get(tr_cd)
        if price_exchange is not None:
            self.add_data(self._parse_price(code, body, exchange=price_exchange))
        elif book_exchange is not None:
            self.add_data(self._parse_orderbook(code, body, exchange=book_exchange))
        elif tr_cd == "d2":
            trade = self._parse_trade(body)
            self.add_data(trade)
            self._publish_order_notice(trade)
        elif tr_cd == "d3" and getattr(self, "order_notice_queue", None) is not None:
            self._publish_order_receipt(body)

    def _publish_order_receipt(self, data):
        side = {"1": finestock.ORDER_FLAG.SELL, "2": finestock.ORDER_FLAG.BUY}.get(str(data.get("slbygb")))
        original = str(data.get("orgordno") or "").strip()
        # ordercd: 10 매수, 11 매도, 12 정정, 13 취소(2026-12-24 모의·실전에서 받은 값)
        kind = str(data.get("ordercd"))
        received_new = kind in ("10", "11") and str(data.get("procnm")) == "00" and not original.strip("0")
        flag = {"12": finestock.TRADE_FLAG.MODIFY, "13": finestock.TRADE_FLAG.CANCEL}.get(kind)
        trade = finestock.Trade(
            code=str(data.get("issuecd") or "").strip(), name=str(data.get("issuename") or "").strip(),
            trade_flag=finestock.TRADE_FLAG.ORDER if received_new else flag, order_flag=side,
            price=int(data.get("orderprc") or 0), qty=int(data.get("ordergty") or 0),
            trade_price=0, trade_qty=0, order_num=str(data.get("orderno") or "").strip(),
            order_time=str(data.get("order_time") or "").strip(), orig_order_num=original,
            account_num=str(data.get("accountno") or "").strip() or None,
        )
        # 이 채널은 접수만 알린다. 정정·취소가 끝났다는 확인은 d2로 따로 온다. 정정 접수에 맞는 상태는 없다.
        state = {finestock.TRADE_FLAG.CANCEL: finestock.OrderState.CANCEL_ACCEPTED,
                 finestock.TRADE_FLAG.MODIFY: finestock.OrderState.UNKNOWN}.get(trade.trade_flag)
        self._publish_order_notice(trade, state=state)

    @staticmethod
    def _notice_kind(data):
        """d2 통보의 종류. d2는 체결뿐 아니라 정정·취소 확인도 같은 모양으로 보낸다.

        ucgb: 0 체결, 1 정정 확인, 2 취소 확인(2026-12-24 모의 서버에서 주문별로 확인). 정정·취소에도 concgty가 채워져
        오므로 수량만 보면 체결로 오해한다. 모르는 값은 체결로 단정하지 않고 None이다.
        """
        if str(data.get("rejgb") or "").strip() not in ("", "0"):
            return finestock.TRADE_FLAG.REJECT
        return {"": finestock.TRADE_FLAG.COMPLETE, "0": finestock.TRADE_FLAG.COMPLETE,
                "1": finestock.TRADE_FLAG.MODIFY, "2": finestock.TRADE_FLAG.CANCEL}.get(str(data.get("ucgb") or "").strip())

    def _parse_trade(self, data):
        order_flag = {
            "1": finestock.ORDER_FLAG.SELL,
            "2": finestock.ORDER_FLAG.BUY,
        }[str(data["slbygb"]).strip()]
        kind = self._notice_kind(data)
        filled = kind is finestock.TRADE_FLAG.COMPLETE
        if kind is None:
            logger.warning(f"[Nh.run] 주문통보의 종류를 알 수 없어 체결로 보지 않습니다: ucgb={data.get('ucgb')!r}")
        price, qty = int(data.get("concprc") or 0), int(data.get("concgty") or 0)
        trade_time = str(data.get("conctime") or "").strip()
        return finestock.Trade(
            code=data["issuecd"].strip(),
            name=data["issue_nm"].strip(),
            trade_flag=kind,
            order_flag=order_flag,
            price=0 if filled else price,
            qty=0 if filled else qty,
            trade_price=price if filled else 0,
            trade_qty=qty if filled else 0,
            order_num=data["orderno"].strip(),
            order_time=trade_time,
            trade_time=trade_time,
            trade_time_source="BROKER" if trade_time else "",
            account_num=data["accountno"].strip(),
        )

    # 실시간호가 응답필드는 레벨2~10이 관례적 순번(offer, P_, S_, S4_..S10_)으로 붙는다.
    _ASK_LEVEL_PREFIXES = ('', 'P_', 'S_', 'S4_', 'S5_', 'S6_', 'S7_', 'S8_', 'S9_', 'S10_')

    def _parse_orderbook(self, code, data, exchange=None):
        sells = [finestock.Hoga(int(data[f'{p}offer']), int(data[f'{p}offerrem'])) for p in self._ASK_LEVEL_PREFIXES]
        buys = [finestock.Hoga(int(data[f'{p}bid']), int(data[f'{p}bidrem'])) for p in self._ASK_LEVEL_PREFIXES]
        total_sell = int(data.get('T_offerrem', 0))
        total_buy = int(data.get('T_bidrem', 0))
        return finestock.OrderBook(code, total_buy, total_sell, buys, sells, exchange=exchange)

    def _parse_price(self, code, data, exchange=None):
        today = datetime.now().strftime('%Y%m%d')
        try:
            acc_volume = int(data.get('volume'))
        except (TypeError, ValueError, OverflowError):
            acc_volume = data.get('new_volume')
        try:
            volume_amt = int(data.get('value_won'))
        except (TypeError, ValueError, OverflowError):
            volume_amt = data.get('value')
        return finestock.Price.from_realtime_trade(
            today, code, data['price'], data['open'], data['high'], data['low'], data.get('movolume'),
            time=data.get('time'), exchange=exchange, volume_amt=volume_amt, acc_volume=acc_volume)
