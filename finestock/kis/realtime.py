"""KIS 실시간 구독과 수신 프레임 해석. Kis 클래스가 상속해 쓴다."""
import base64
from datetime import datetime, timedelta, timezone
import json
from math import isfinite
import re

from loguru import logger

import finestock


class KisRealtime:
    _CLOSE_AFTER_RUN = False
    _ACK_HAS_KEY = True
    # 내부 오류, 등록 수 초과, 전송 실패, 앱키 사용 중, 자원 부족(공식 오류코드표). 종목의 문제가 아니다
    _TEMPORARY_ACK_CODES = frozenset({"OPSP0007", "OPSP0008", "OPSP0009", "OPSP8996", "OPSP8999"})

    async def _before_connect(self):
        self.approval()  # 재접속 때도 접속키를 다시 발급받는다

    async def _after_connect(self):
        self._notice_keys.clear()

    async def _send_subscription(self, tr_id, code, status):
        """Send registration (1) or cancellation (2); leave responses to the reader."""
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a non-empty subscription key")
        if self.ws is None or not self.approval_key:
            raise finestock.FinestockAPIError("Call await connect() before subscribing to KIS realtime data")
        header = self.headers_rt.copy()
        header.update(approval_key=self.approval_key, tr_type="1" if status else "2")
        await self.ws.send(json.dumps({
            "header": header,
            "body": {"input": {"tr_id": tr_id, "tr_key": code}},
        }))

    # 실시간 체결가/호가 TR. 거래소별로 TR이 따로 있다(koreainvestment/open-trading-api examples_llm 기준).
    REALTIME_PRICE_TR_IDS = {
        finestock.QuoteExchange.KRX: "H0STCNT0",
        finestock.QuoteExchange.NXT: "H0NXCNT0",
        finestock.QuoteExchange.UNIFIED: "H0UNCNT0",
    }
    REALTIME_ORDERBOOK_TR_IDS = {
        finestock.QuoteExchange.KRX: "H0STASP0",
        finestock.QuoteExchange.NXT: "H0NXASP0",
        finestock.QuoteExchange.UNIFIED: "H0UNASP0",
    }

    @staticmethod
    def _realtime_tr_id(tr_ids, exchange, method):
        # 생략하면 통합(get_price와 같다).
        exchange = finestock.QuoteExchange.UNIFIED if exchange is None else exchange
        try:
            return tr_ids[exchange]
        except KeyError:
            raise ValueError(f"Kis.{method} does not support exchange {exchange!r}") from None

    async def recv_price(self, code, status=True, *, exchange=None):
        """Subscribe/unsubscribe to real-time prices; code is a stock code (005930).

        exchange: QuoteExchange.UNIFIED(H0UNCNT0, 생략 시) / KRX(H0STCNT0) / NXT(H0NXCNT0).
        run()이 받은 체결을 건별·누적 거래량이 있는 Price로 큐에 넣는다.
        """
        await self._subscribe(*self._price_channel(code, exchange), status)

    def _price_channel(self, code, exchange):
        return self._realtime_tr_id(self.REALTIME_PRICE_TR_IDS, exchange, "recv_price"), code

    def _index_channel(self, code):
        return self._INDEX_TR_ID, self._resolve_index_code(code)

    def _is_notice(self, channel):
        return channel == self._TRADE_TR_ID

    async def recv_index(self, code, status=True):
        """Subscribe or unsubscribe to IndexPrice updates by sector code or index name."""
        if not isinstance(code, str):
            raise ValueError("code must be a non-empty subscription key")
        await self._subscribe(*self._index_channel(code), status)

    async def recv_orderbook(self, code, status=True, *, exchange=None):
        """Subscribe/unsubscribe to real-time order books; code is a stock code.

        exchange: QuoteExchange.UNIFIED(H0UNASP0, 생략 시) / KRX(H0STASP0) / NXT(H0NXASP0).
        run()이 받은 호가를 OrderBook(10단계, exchange 채움)으로 큐에 넣는다.
        """
        await self._subscribe(self._realtime_tr_id(self.REALTIME_ORDERBOOK_TR_IDS, exchange, "recv_orderbook"),
                              code, status)

    async def recv_order_status(self, code=None, status=True):
        """계좌 체결통보를 구독하거나 해제한다. code 생략 시 self.hts_id를 사용한다.

        KisV uses H0STCNI9. 통보는 AES-256-CBC로 암호화되어 오므로 pycryptodome(필수 의존성)이
        필요하다. 환경에서 빠져 있으면 구독 전에 FinestockAPIError를 낸다.
        run()이 서버가 구독 응답으로 준 key/iv로 복호화해 Trade로 큐에 넣는다.
        """
        if code is None:
            code = self.hts_id
            if code is None:
                raise ValueError("Set api.hts_id or pass the KIS HTS ID as code")
        if status:
            self._load_aes()  # 라이브러리가 없으면 구독하기 전에 알린다
        await self._subscribe(self._TRADE_TR_ID, code, status)

    # --- 실시간 수신 -------------------------------------------------------
    # 데이터 프레임: "0|TR_ID|건수|v^v^v..." (0=평문, 1=암호화). 건수가 2 이상이면 레코드가 한 줄로 이어진다.
    # 필드 수는 TR마다/버전마다 달라질 수 있어 건수로 나눠서 레코드 길이를 구하고, 앞쪽 필드만 위치로 읽는다.
    _TRADE_MIN_FIELDS = 34   # BSOP_DATE(34번째)까지
    _ORDERBOOK_MIN_FIELDS = 45  # TOTAL_BIDP_RSQN(45번째)까지

    # 체결통보(H0STCNI0/H0STCNI9) 필드 위치. 공식 예제의 컬럼 순서(CUST_ID, ACNT_NO, ODER_NO, ...).
    # 체결통보 필드 수. 공식 문서의 열 목록은 26개(...ORD_EXG_GB, POPUP_YN, FILLER, CRDT_CLS, CRDT_LOAN_DATE, CNTG_ISNM40,
    # ODER_PRC)인데 모의투자 서버는 FILLER·CRDT_CLS·CRDT_LOAN_DATE가 빠진 23개를 보낸다(2026-10-28 실제 통보로 확인).
    # 앞쪽 17개(0~16)의 위치는 같고 종목명·주문가는 항상 마지막 두 필드라서, 뒤에서부터 읽어 두 구조를 모두 받는다.
    _NOTICE_MIN_FIELDS = 23

    @staticmethod
    def _load_aes():
        """Import AES lazily so that only the notice path needs pycryptodome at runtime."""
        try:
            from Crypto.Cipher import AES
            from Crypto.Util.Padding import unpad
        except ImportError:
            try:
                from Cryptodome.Cipher import AES
                from Cryptodome.Util.Padding import unpad
            except ImportError:
                raise finestock.FinestockAPIError(
                    "KIS 체결통보는 암호화되어 있어 pycryptodome이 필요합니다: pip install pycryptodome") from None
        return AES, unpad

    @classmethod
    def _decrypt_notice(cls, key, iv, cipher_text):
        """base64 -> AES-256-CBC(key, iv는 구독 응답의 문자열을 UTF-8 바이트로) -> PKCS7 제거 -> UTF-8."""
        AES, unpad = cls._load_aes()
        cipher = AES.new(key.encode("utf-8"), AES.MODE_CBC, iv.encode("utf-8"))
        return unpad(cipher.decrypt(base64.b64decode(cipher_text)), AES.block_size).decode("utf-8")

    @staticmethod
    def _int(value):
        return int(float(value)) if value.strip() else 0

    @staticmethod
    def _valid_hhmmss(value):
        if len(value) != 6 or not value.isascii() or not value.isdigit():
            return False
        return int(value[:2]) < 24 and int(value[2:4]) < 60 and int(value[4:]) < 60

    def _notice_trade_time(self, raw, order_num):
        """체결 통보의 시각을 (HHMMSS, 출처)로. 비었거나 HHMMSS가 아니면 수신 시각(KST)으로 대신하고 이벤트를 낸다."""
        value = raw.strip()
        if self._valid_hhmmss(value):
            return value, "BROKER"
        logger.warning(f"[Kis.run] 체결통보 시각이 올바르지 않아 수신 시각으로 대신합니다: {raw!r} 주문번호 {order_num}")
        self._emit(finestock.StreamEventKind.NOTICE_TIME_FALLBACK, f"invalid fill time {raw!r}",
                   self._TRADE_TR_ID, order_num)
        return datetime.now(timezone(timedelta(hours=9))).strftime("%H%M%S"), "RECEIVED"

    def _parse_notice(self, fields):
        """체결통보 한 건을 Trade로.

        fields[11]은 STCK_CNTG_HOUR(주식체결시간, KST HHMMSS)다. 체결 통보(CNTG_YN=2)면 Trade.trade_time으로 노출하고
        (출처 "BROKER"), 값이 비었거나 형식이 틀리면 수신 시각으로 채워 출처를 "RECEIVED"로 표시한다. 통보에는 날짜가
        없다. 재접속 뒤 늦게 도착한 통보는 수신 날짜가 체결 날짜와 다를 수 있다. 모의 실통보(2026-10-28)의 이 위치는
        HHMMSS였지만, 주문 직후 체결만 봤으므로 지연·부분 체결 시각이 다른지는 확인하지 못했다.

        CNTG_YN 2=체결, 1=접수(RCTF_CLS 0 정상/1 정정/2 취소). RFUS_YN 1=거부(TRADE_FLAG.REJECT,
        체결가·수량 0). 접수 통보의 체결가·체결수량은 LS처럼 주문가·주문수량으로 채운다.
        매수/매도(SELN_BYOV_CLS) 02=매수, 01=매도, RCTF_CLS·CNTG_YN 값은 모의투자 실제 통보로 확인했다.
        종목명(끝에서 두 번째)·주문가(마지막)는 구조(23/26필드)와 무관하게 뒤에서 읽는다.
        """
        name = fields[-2].strip()
        order_flag = {"01": finestock.ORDER_FLAG.SELL, "02": finestock.ORDER_FLAG.BUY}.get(fields[4].strip())
        # 주문가(ODER_PRC)는 체결 통보에만 채워지고 접수·정정·취소 통보는 비어 있다. 비면 CNTG_UNPR(주문가)을 쓴다.
        order_price = self._int(fields[-1]) or self._int(fields[10])
        order_qty = self._int(fields[16])
        # OODER_NO: 정정·취소가 가리키는 원주문번호. 일반 주문은 비어 있거나 0으로만 채워져 온다.
        orig_order_num = fields[3].strip()
        if not orig_order_num.strip("0"):
            orig_order_num = ""
        if fields[12].strip() == "1":
            logger.warning(f"[Kis.run] 주문 거부 통보: 주문번호 {fields[2]} 종목 {fields[8]}")
            return finestock.Trade(fields[8], name, finestock.TRADE_FLAG.REJECT, order_flag,
                                   order_price, order_qty, 0, 0, fields[2], fields[11], orig_order_num)
        if fields[13].strip() == "2":
            trade_flag = finestock.TRADE_FLAG.COMPLETE
        else:
            trade_flag = {"1": finestock.TRADE_FLAG.MODIFY, "2": finestock.TRADE_FLAG.CANCEL}.get(
                fields[5].strip(), finestock.TRADE_FLAG.ORDER)
        if trade_flag == finestock.TRADE_FLAG.COMPLETE:
            trade_price, trade_qty = self._int(fields[10]), self._int(fields[9])
        else:
            trade_price, trade_qty = order_price, order_qty
        trade_time, source = "", ""
        if trade_flag == finestock.TRADE_FLAG.COMPLETE:
            trade_time, source = self._notice_trade_time(fields[11], fields[2])
        return finestock.Trade(fields[8], name, trade_flag, order_flag, order_price, order_qty,
                               trade_price, trade_qty, fields[2], fields[11], orig_order_num, trade_time, source)

    @staticmethod
    def _split_records(count, payload):
        fields = payload.split("^")
        count = max(count, 1)
        size, rest = divmod(len(fields), count)
        if rest:  # 건수와 필드 수가 맞지 않으면 한 레코드로 본다
            return [fields]
        return [fields[i * size:(i + 1) * size] for i in range(count)]

    def _records(self, tr_id, count, payload):
        """건수로 payload를 레코드로 나눈다. 건수와 필드 수가 맞지 않으면 한 레코드로 보고 PARSE_ERROR를 낸다."""
        count = int(count) if count.isdigit() else 1
        records = self._split_records(count, payload)
        if count > 1 and len(records) == 1:
            kind = (finestock.StreamEventKind.NOTICE_ERROR if tr_id == self._TRADE_TR_ID
                    else finestock.StreamEventKind.PARSE_ERROR)
            self._emit(kind, f"record count {count} does not divide the field count", tr_id)
            logger.warning(f"[Kis.run] {tr_id} 건수({count})와 필드 수가 맞지 않습니다")
        return records

    def _parse_realtime_price(self, fields, exchange):
        # workday는 서버가 준 영업일자(BSOP_DATE, KST 기준 거래일)만 쓴다. 비어 있으면 오늘 날짜로 대신하지
        # 않고 파싱 실패로 본다(자정 근처·지연 프레임에서 거래일이 달력일과 다를 수 있다).
        if not fields[33].strip():
            raise ValueError("BSOP_DATE is empty")
        return finestock.Price.from_realtime_trade(
            fields[33], fields[0], fields[2], fields[7], fields[8], fields[9],
            fields[12], time=fields[1], hightime=fields[27], lowtime=fields[30], exchange=exchange,
            volume_amt=fields[14], acc_volume=fields[13])

    def _parse_realtime_orderbook(self, fields, exchange):
        sells = [finestock.Hoga(int(float(fields[3 + i])), int(float(fields[23 + i]))) for i in range(10)]
        buys = [finestock.Hoga(int(float(fields[13 + i])), int(float(fields[33 + i]))) for i in range(10)]
        return finestock.OrderBook(fields[0], int(float(fields[44])), int(float(fields[43])), buys, sells,
                                  exchange)

    def _parse_realtime_index(self, fields, workday):
        code, event_time = fields[0].strip(), fields[1].strip()
        if not re.fullmatch(r"[0-9]{4}", code):
            raise ValueError("invalid BSTP_CLS_CODE")
        if not self._valid_hhmmss(event_time):
            raise ValueError("invalid BSOP_HOUR")
        price, open_, high, low = (float(fields[i]) for i in (2, 10, 11, 12))
        if not all(isfinite(value) for value in (price, open_, high, low)):
            raise ValueError("non-finite index price")
        return finestock.IndexPrice.from_realtime_trade(
            workday, code, price, open_, high, low, fields[7],
            time=event_time, volume_amt=fields[6], acc_volume=fields[5],
        )

    def _dispatch_realtime(self, raw):
        """Dispatch one KIS WebSocket data frame."""
        parts = raw.split("|", 3)
        if len(parts) < 4:
            logger.warning(f"[Kis.run] 알 수 없는 실시간 프레임: {raw[:80]}")
            self._emit(finestock.StreamEventKind.PARSE_ERROR, "malformed realtime frame")
            return
        flag, tr_id, count, payload = parts
        if flag == "1":  # 암호화 프레임(체결통보)
            self._dispatch_notice(tr_id, count, payload)
            return
        if flag != "0":
            return
        price_exchange = {v: k for k, v in self.REALTIME_PRICE_TR_IDS.items()}.get(tr_id)
        book_exchange = {v: k for k, v in self.REALTIME_ORDERBOOK_TR_IDS.items()}.get(tr_id)
        is_index = tr_id == self._INDEX_TR_ID
        if not is_index and price_exchange is None and book_exchange is None:
            return
        if is_index:
            field_count = payload.count("^") + 1
            if (not count.isascii() or not count.isdecimal()
                    or int(count) * self._INDEX_RECORD_FIELDS != field_count):
                logger.warning(f"[Kis.run] {tr_id} 건수와 필드 수가 맞지 않습니다")
                self._emit(finestock.StreamEventKind.PARSE_ERROR, "index record count and field count mismatch", tr_id)
                return
            # H0UPCNT0은 거래일자를 제공하지 않는다.
            workday = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
        for fields in self._records(tr_id, count, payload):
            try:
                if is_index:
                    self.add_data(self._parse_realtime_index(fields, workday))
                elif price_exchange is not None and len(fields) >= self._TRADE_MIN_FIELDS:
                    self.add_data(self._parse_realtime_price(fields, price_exchange))
                elif book_exchange is not None and len(fields) >= self._ORDERBOOK_MIN_FIELDS:
                    self.add_data(self._parse_realtime_orderbook(fields, book_exchange))
                else:
                    logger.warning(f"[Kis.run] {tr_id} 필드 수 부족: {len(fields)}")
                    self._emit(finestock.StreamEventKind.PARSE_ERROR, f"too few fields: {len(fields)}", tr_id)
            except (ValueError, IndexError) as e:
                logger.error(f"[Kis.run] {tr_id} 파싱 실패: {e}")
                self._emit(finestock.StreamEventKind.PARSE_ERROR, f"parse failed: {e}", tr_id)

    def _dispatch_notice(self, tr_id, count, payload):
        received_at = datetime.now(timezone.utc)
        keys = self._notice_keys.get(tr_id)
        if tr_id != self._TRADE_TR_ID or keys is None:
            logger.warning(f"[Kis.run] 복호화 키가 없는 암호화 프레임을 무시합니다: {tr_id}")
            self._emit(finestock.StreamEventKind.NOTICE_ERROR, "encrypted frame without a decryption key", tr_id)
            return
        try:
            text = self._decrypt_notice(keys[0], keys[1], payload)
            for fields in self._records(tr_id, count, text):
                if len(fields) < self._NOTICE_MIN_FIELDS:
                    logger.warning(f"[Kis.run] {tr_id} 필드 수 부족: {len(fields)}")
                    self._emit(finestock.StreamEventKind.NOTICE_ERROR, f"too few fields: {len(fields)}", tr_id)
                    continue
                trade = self._parse_notice(fields)
                if trade is not None:
                    self.add_data(trade)
                    state = (finestock.OrderState.CANCEL_ACCEPTED
                             if trade.trade_flag == finestock.TRADE_FLAG.CANCEL else None)
                    self._publish_order_notice(trade, state=state, received_at=received_at,
                                               account_num=fields[1].strip() or None)
        except (ValueError, IndexError, KeyError, finestock.FinestockAPIError) as e:
            # 복호화 실패(잘못된 key/iv/패딩)·해석 실패. 주문 증거가 유실됐을 수 있어 이벤트로 알린다.
            logger.error(f"[Kis.run] {tr_id} 체결통보 처리 실패: {e}")
            self._emit(finestock.StreamEventKind.NOTICE_ERROR, f"notice failed: {e}", tr_id)

    async def _handle_control(self, raw):
        """JSON frames: answer PINGPONG, log subscription acknowledgements."""
        try:
            res = json.loads(raw)
        except ValueError:
            logger.warning(f"[Kis.run] 알 수 없는 프레임: {raw[:80]}")
            self._emit(finestock.StreamEventKind.PARSE_ERROR, "unknown control frame")
            return
        header = res.get("header", {})
        if header.get("tr_id") == "PINGPONG":
            await self.ws.pong(raw)  # 서버가 보낸 프레임을 그대로 돌려줘야 연결이 유지된다
            return
        body = res.get("body") or {}
        output = body.get("output") or {}
        tr_id = header.get("tr_id")
        if tr_id == self._TRADE_TR_ID and body.get("rt_cd") == "0" and output.get("key") and output.get("iv"):
            # 암호화되는 TR(체결통보)의 구독 응답: 이후 프레임을 복호화할 key/iv
            self._notice_keys[tr_id] = (output["key"], output["iv"])
            self._emit(finestock.StreamEventKind.ORDER_NOTICE_READY, "order notice subscription confirmed", tr_id)
        if body.get("rt_cd") is None:
            return
        key, code = header.get("tr_key"), body.get("msg_cd")
        ok = body["rt_cd"] == "0" or code == "OPSP0002"  # OPSP0002: 이미 구독 중(ALREADY IN SUBSCRIBE)
        # 주문통보의 key는 HTS ID라 이벤트와 로그에 넣지 않는다
        shown = None if self._is_notice(tr_id) else key
        sent, sure = self._settle(tr_id, ok, code, body.get("msg1"), [str(key)] if key else None,
                                  {"OPSP0001": False, "OPSP0003": False}.get(code, True))
        if ok and (body["rt_cd"] == "0" or (sent is not None and sent.confirm)):
            self._report_settled(sent, sure)
            return  # recv_*()로 이미 구독한 것을 다시 구독했을 때(OPSP0002)는 기존처럼 SUBSCRIBE_ERROR로 알린다
        logger.error(f"[Kis.run] {tr_id} {shown}: {code} {body.get('msg1')}")
        self._emit(finestock.StreamEventKind.SUBSCRIBE_ERROR, f"{code} {body.get('msg1')}", tr_id, shown)

    async def _handle_message(self, raw):
        if raw[:1] in ("0", "1"):
            self._dispatch_realtime(raw)
        else:
            await self._handle_control(raw)
