"""DB 실시간 구독과 수신 프레임 해석. Db 클래스가 상속해 쓴다."""
import asyncio
import json
import re
from dataclasses import replace
from datetime import datetime, timezone

from loguru import logger

import finestock


class DbRealtime:
    # ------------------------------------------------------------------
    # 실시간(웹소켓)
    # ------------------------------------------------------------------
    # tr_type: 시세는 1(등록)/2(해제), 계좌 주문통보는 3/4. 4(해제)는 문서에 명시돼 있지 않아 동작을 확인하지 못했다.
    #
    # 주문통보(IS0·IS1)는 하나씩 신청한다. 연달아 보내면 서버가 두 응답을 모두 IS0으로 보내거나 10016(서버 연결
    # 대기 중)을 준다(2026-12-24 실서버). 10016은 거절이 아니라 잠시 뒤 다시 신청하라는 뜻이다. 그대로 두면 접수
    # 통보만 오고 체결 통보는 오지 않는다.
    _NOTICE_PENDING_CODE = "10016"
    _TEMPORARY_ACK_CODES = frozenset({"10011", "10016", "IGW00203"})  # 세션 수 초과, 서버 연결 대기, 분당 접속 초과
    _NOTICE_ACK_WAIT = 3     # 초. 앞 신청의 응답을 기다리는 최대 시간. run() 전이라 응답을 읽지 못해도 간격이 된다
    _NOTICE_RETRY_WAIT = 1   # 초
    _NOTICE_MAX_RETRIES = 5

    async def _send_subscription(self, channel, key, status):
        on, off = ("3", "4") if channel in self._NOTICE_CHANNELS else ("1", "2")
        if channel in self._NOTICE_CHANNELS and status:
            previous = self._notice_ack
            if previous is not None and not previous.is_set():
                try:
                    await asyncio.wait_for(previous.wait(), self._NOTICE_ACK_WAIT)
                except asyncio.TimeoutError:
                    pass
            self._notice_ack = asyncio.Event()  # 기다린 뒤에 바꾼다. 먼저 바꾸면 앞 신청의 응답을 놓친다
        header = {"token": self.access_token, "tr_type": on if status else off}
        await self.ws.send(json.dumps({"header": header, "body": {"tr_cd": channel, "tr_key": key}}))

    def _on_connection_end(self):
        for task in self._notice_tasks:
            task.cancel()
        self._notice_tasks.clear()
        self._notice_retries.clear()
        self._notice_ack = None

    def _handle_notice_ack(self, channel, code):
        """주문통보 구독의 응답. 다시 신청하기로 했으면 True(거절로 알리지 않는다)."""
        if self._notice_ack is not None:
            self._notice_ack.set()
        if code != self._NOTICE_PENDING_CODE:
            self._notice_retries.pop(channel, None)
            return False
        tries = self._notice_retries.get(channel, 0)
        if tries >= self._NOTICE_MAX_RETRIES or (channel, "") not in self._subscriptions:
            return False
        self._notice_retries[channel] = tries + 1
        logger.warning(f"[{self.api_type}.run] {channel} 서버 연결 대기 중({code}). "
                       f"다시 신청합니다({tries + 1}/{self._NOTICE_MAX_RETRIES})")
        task = asyncio.get_running_loop().create_task(self._retry_notice(channel, self.ws))
        self._notice_tasks.add(task)
        task.add_done_callback(self._notice_tasks.discard)
        return True

    async def _retry_notice(self, channel, ws):
        await asyncio.sleep(self._NOTICE_RETRY_WAIT)
        if self.ws is not ws or (channel, "") not in self._subscriptions:  # 그사이 재접속했거나 해지했다
            return
        try:
            await self._send_subscription(channel, "", True)
        except Exception as e:  # 연결이 끊긴 것이면 수신 루프가 재접속하며 구독을 복원한다
            logger.warning(f"[{self.api_type}.run] {channel} 다시 신청하지 못했습니다: {type(e).__name__}")

    def _retry_quote(self, channel):
        """시세 구독이 10016(서버 연결 대기 중)이면 잠시 뒤 다시 신청한다. 다시 신청하기로 했으면 True.

        2026-12-28 실전: 접속 직후 두 종목을 연달아 구독하자 첫 종목에 10016이 오고 등록되지 않았다.
        """
        sent = next((sent for sent in self._lane(channel) if sent.status), None)
        if sent is None or sent.tries >= self._NOTICE_MAX_RETRIES:
            return False
        sent.tries += 1
        self._sent.remove(sent)
        self._sent.append(sent)  # 다시 보낼 것이므로 응답 순서도 맨 뒤다
        logger.warning(f"[{self.api_type}.run] {channel} 서버 연결 대기 중. 다시 신청합니다({sent.tries}/{self._NOTICE_MAX_RETRIES})")
        task = asyncio.get_running_loop().create_task(self._resend_quote(sent, self.ws))
        self._notice_tasks.add(task)
        task.add_done_callback(self._notice_tasks.discard)
        return True

    async def _resend_quote(self, sent, ws):
        await asyncio.sleep(self._NOTICE_RETRY_WAIT)
        if self.ws is not ws or sent not in self._sent:  # 그사이 재접속했거나 기다리기를 그만뒀다
            return
        if sent.cancelled:  # 다시 신청하기 전에 해지했다. 보내지 않으므로 응답도 오지 않는다
            self._sent.remove(sent)
            sent.lost = True
            return
        try:
            await self._send_subscription(sent.channel, sent.key, True)
        except Exception as e:  # 연결이 끊긴 것이면 수신 루프가 재접속하며 구독을 복원한다
            logger.warning(f"[{self.api_type}.run] {sent.channel} 다시 신청하지 못했습니다: {type(e).__name__}")

    async def recv_price(self, code, status=True, *, exchange=None):
        await self._subscribe(*self._price_channel(code, exchange), status)

    def _price_channel(self, code, exchange):
        market_div_code, symbol = self._market_and_symbol(code, self._resolve_exchange(exchange))
        # 실시간 현재가 전용 TR이 따로 없어 실시간체결가(S00)를 그대로 쓴다.
        return "S00", self._tr_key(symbol, market_div_code)

    def _symbol(self, channel, key):
        return self._extract_exchange_and_symbol(key)[0] if channel in ("S00", "S01") else super()._symbol(channel, key)

    async def recv_orderbook(self, code, status=True, *, exchange=None):
        exchange = self._resolve_exchange(exchange)
        market_div_code, symbol = self._market_and_symbol(code, exchange)
        await self._subscribe("S01", self._tr_key(symbol, market_div_code), status)

    async def recv_order_status(self, code=None, status=True):
        # IS1(실시간주문체결)은 종목별이 아니라 tr_type=3(계좌등록)으로 계좌 전체를
        # 구독하는 방식이라 tr_key(종목코드)를 받지 않는다(문서상 "입력 X") — code
        # 파라미터는 다른 브로커와의 인터페이스 호환용으로만 받고 실제로는 쓰지 않는다.
        # tr_type=4(해제)는 문서에 명시돼 있지 않아 동작을 검증하지 못했다.
        await self._subscribe("IS1", None, status)

    _NOTICE_CHANNELS = ("IS0", "IS1")  # 주문 접수·체결

    async def _subscribe_account_notices(self, status):
        for channel in self._NOTICE_CHANNELS:
            await self._subscribe(channel, "", status)

    async def recv_index(self, code, status=True):
        """[실시간]업종지수체결가(U00)를 구독하거나 해제한다.

        code: KOSPI/KOSDAQ/KOSPI200/KOSDAQ150 또는 DB 4자리 업종코드(예: 1001, 2203, K001).
        tr_key는 주식과 달리 시장분류코드 없이 업종코드만 보낸다(공식 예제 주석 기준, 실계정 미확인).
        run()이 정규 지수(AntcNmixclscode=1)만 IndexPrice로 큐에 넣고 예상지수는 버린다.
        """
        await self._subscribe(*self._index_channel(code), status)

    def _index_channel(self, code):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a non-empty subscription key")
        tr_key = self._resolve_index_code(code)
        if not re.fullmatch(r"[0-9A-Z][0-9]{3}", tr_key):
            raise ValueError("DB index requires KOSPI/KOSDAQ/KOSPI200/KOSDAQ150 or a four-character sector code")
        return "U00", tr_key

    def _parse_index(self, code, body):
        # BsopDate(실시간일자)를 거래일로 쓴다. CntgVol=건별 체결량, AcmlVol=누적 거래량.
        return self._build_realtime_index(
            body.get("BsopDate"), code or body.get("BstpClscode"), body.get("BsopHour"), body["PrprNmix"],
            body["OprcNmix"], body["NmixHgpr"], body["NmixLwpr"], body.get("CntgVol"),
            volume_amt=body.get("AcmlTrpbmn"), acc_volume=body.get("AcmlVol"))

    async def _handle_message(self, raw):
        received_at = datetime.now(timezone.utc)
        res = json.loads(raw)
        header = res.get("header") or {}
        try:
            self._handle_frame(header, res.get("body"), received_at)
        except Exception as e:
            self._emit_frame_error(e, header.get("tr_cd"), str(header.get("tr_key") or "").strip() or None)

    def _handle_frame(self, header, body, received_at):
        tr_cd = header.get("tr_cd")
        if "rsp_cd" in header:
            if tr_cd in self._NOTICE_CHANNELS and self._handle_notice_ack(tr_cd, header["rsp_cd"]):
                return
            if not self._is_notice(tr_cd) and header["rsp_cd"] == self._NOTICE_PENDING_CODE and self._retry_quote(tr_cd):
                return
            self._handle_subscription_ack(tr_cd, header["rsp_cd"] == self.RSP_OK, header["rsp_cd"], header.get("rsp_msg"),
                                          self._ack_keys(body), {"1": True, "2": False}.get(str(header.get("tr_type"))))
            return
        if not body:
            return

        if tr_cd == "U00":
            index_kind = str(body.get("AntcNmixclscode")).strip()
            if index_kind == "0":  # 예상지수
                return
            if index_kind != "1":
                raise ValueError("missing or invalid AntcNmixclscode")
            self.add_price(self._parse_index(str(header.get("tr_key") or "").strip(), body))
            return

        raw_code = header.get("tr_key") or (body.get("ShrnIscd") if isinstance(body, dict) else None)
        code, exch = self._extract_exchange_and_symbol(raw_code)
        if tr_cd == "S00":
            self.add_price(self._parse_price(code, body, exchange=exch))
        elif tr_cd == "S01":
            self.add_orderbook(self._parse_orderbook(code, body, exchange=exch))
        elif tr_cd == "IS1":
            trade = self._parse_trade(body)
            self.add_trade(trade)
            self._publish_db_notice(tr_cd, body, trade, received_at)
        elif tr_cd == "IS0" and getattr(self, "order_notice_queue", None) is not None:
            self._publish_db_notice(tr_cd, body, self._parse_trade(body), received_at)

    @staticmethod
    def _extract_exchange_and_symbol(tr_key_or_code):
        if not tr_key_or_code:
            return tr_key_or_code, finestock.QuoteExchange.KRX
        text = str(tr_key_or_code).strip()
        if text.startswith("NJ") or text.startswith("N-"):
            code = text[2:].lstrip("N-").strip()
            return code, finestock.QuoteExchange.NXT
        elif text.startswith("UJ") or text.startswith("U-"):
            code = text[2:].lstrip("U-").strip()
            return code, finestock.QuoteExchange.UNIFIED
        elif text.startswith("J"):
            code = text[1:].strip()
            return code, finestock.QuoteExchange.KRX
        return text, finestock.QuoteExchange.KRX

    @staticmethod
    def _parse_price(code, data, exchange=None):
        today = datetime.now().strftime("%Y%m%d")
        return finestock.Price.from_realtime_trade(
            today, code, data["StckPrpr"], data["StckOprc"], data["StckHgpr"], data["StckLwpr"],
            data.get("CntgVol"), time=data.get("StckCntghour"), exchange=exchange,
            volume_amt=data.get("AcmlTrpbmn"), acc_volume=data.get("AcmlVol"))

    @staticmethod
    def _parse_orderbook(code, data, exchange=None):
        sells = [finestock.Hoga(int(data.get(f"askp{i}") or 0), int(data.get(f"AskpRsqn{i}") or 0))
                 for i in range(1, 11)]
        buys = [finestock.Hoga(int(data.get(f"bidp{i}") or 0), int(data.get(f"BidpRsqn{i}") or 0))
                for i in range(1, 11)]
        total_buy = int(data.get("TotalBidprsqn") or 0)
        total_sell = int(data.get("TotalAskprsqn") or 0)
        return finestock.OrderBook(code, total_buy, total_sell, buys, sells, exchange=exchange)

    @staticmethod
    def _parse_trade(data):
        # IS1(실시간주문체결)의 Sordxctptncode(주문체결유형코드)/Sbnstp(매매구분) 값
        # 목록을 문서에서 확인하지 못했다 — Sbnstp는 주문의 BnsTpCode(1:매도 2:매수)와
        # 같은 체계일 것으로 보고 매핑했고, trade_flag는 체결수량(Sexecqty) 존재 여부로만
        # 대략 구분한다. 실거래로 검증 전에는 참고용으로만 쓸 것.
        bns = data.get("Sbnstp")
        if bns == "2":
            order_flag = finestock.ORDER_FLAG.BUY
        elif bns == "1":
            order_flag = finestock.ORDER_FLAG.SELL
        else:
            order_flag = finestock.ORDER_FLAG.VIEW

        exec_qty = int(data.get("Sexecqty") or 0)
        trade_flag = finestock.TRADE_FLAG.COMPLETE if exec_qty else finestock.TRADE_FLAG.ORDER

        return finestock.Trade(
            data.get("Sisuno", ""), data.get("Sisunm", ""), trade_flag, order_flag,
            int(data.get("Sordprc") or 0), int(data.get("Sordqty") or 0),
            int(data.get("Sexecprc") or 0), exec_qty,
            data.get("Sordno", ""), data.get("Sexectime"),
        )

    def _publish_db_notice(self, channel, data, trade, received_at):
        if getattr(self, "order_notice_queue", None) is None:
            return
        state_type = finestock.OrderState
        state = {
            "01": state_type.ACCEPTED,
            "02": state_type.ACCEPTED,
            "03": state_type.CANCEL_ACCEPTED,
            "11": state_type.FILL,
            "12": state_type.MODIFIED,
            "13": state_type.CANCELED,
            "14": state_type.REJECTED,
        }.get(str(data.get("Sordxctptncode") or "").strip(), state_type.UNKNOWN)
        confirmed_field = {
            state_type.MODIFIED: "Smdfycnfqty",
            state_type.CANCELED: "Scanccnfqty",
            state_type.REJECTED: "Srjtqty",
        }.get(state)
        if confirmed_field:
            quantity = str(data.get(confirmed_field)).strip()
            if not quantity.isdecimal() or int(quantity) == 0:
                state = state_type.UNKNOWN
        if state == state_type.UNKNOWN and channel == "IS1" and trade.trade_qty > 0:
            state = state_type.FILL
        remaining = str(data.get("Sunercqty")).strip()
        symbol = str(data.get("Sshtnisuno") or trade.code or "").strip()
        if len(symbol) == 7 and symbol.startswith("A"):
            symbol = symbol[1:]
        flag = {
            state_type.ACCEPTED: finestock.TRADE_FLAG.ORDER,
            state_type.MODIFIED: finestock.TRADE_FLAG.MODIFY,
            state_type.CANCEL_ACCEPTED: finestock.TRADE_FLAG.CANCEL,
            state_type.CANCELED: finestock.TRADE_FLAG.CANCEL,
            state_type.REJECTED: finestock.TRADE_FLAG.REJECT,
            state_type.FILL: finestock.TRADE_FLAG.COMPLETE,
        }.get(state)
        trade = replace(
            trade, code=symbol, orig_order_num=str(data.get("Sorgordno") or "").strip(),
            remaining_qty=int(remaining) if remaining.isdecimal() else None,
            fill_id=str(data.get("Sexecno") or "").strip() or None,
            order_time=data.get("Sordtm") if channel == "IS0" else trade.order_time,
            trade_flag=flag,
        )
        self._publish_order_notice(trade, state=state, received_at=received_at,
                                   account_num=str(data.get("Sacntno") or "").strip() or None)
