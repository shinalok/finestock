"""LS 실시간 구독과 수신 프레임 해석. LS 클래스가 상속해 쓴다."""
import asyncio
import datetime
import json
import re


import finestock
from finestock.model.flag import MARKET_FLAG


class LSRealtime:
    # tr_type: 시세는 3(등록)/4(해제), 계좌 주문통보는 1/2
    async def _send_subscription(self, channel, key, status):
        on, off = ("1", "2") if channel in self._NOTICE_CHANNELS else ("3", "4")
        header = {"token": self.access_token, "tr_type": on if status else off}
        await self.ws.send(json.dumps({"header": header, "body": {"tr_cd": channel, "tr_key": key}}))

    async def recv_price(self, code, status=True, *, exchange=None):
        await self._subscribe(*self._price_channel(code, exchange), status)

    def _price_channel(self, code, exchange):
        self._reject_exchange(exchange, "recv_price")
        return "K3_" if self._get_market_flag(code) == MARKET_FLAG.KOSDAQ else "S3_", code

    _stock_master_day = None  # subscribe_price()가 종목 목록을 받은 한국 날짜

    async def subscribe_price(self, code, *, exchange=None, timeout=8.0):
        """RealtimeClient.subscribe_price와 같다. 채널을 정할 종목 목록은 처음 한 번 REST로 받는데, 다른 스레드에서 받아 그동안에도
        수신이 멈추지 않는다(timeout에 넣지 않는다). 목록에 없는 종목은 보내지 않고 REJECTED로 돌려준다."""
        self._check_subscription(code, timeout)
        self._reject_exchange(exchange, "subscribe_price")
        today = self._kst_today()
        if self.stock_master is None or (code not in self.stock_master and self._stock_master_day != today):
            # 며칠씩 도는 프로그램에서 새로 상장한 종목을 없는 종목으로 보지 않게, 없으면 하루 한 번 다시 받는다
            await asyncio.get_running_loop().run_in_executor(None, self._get_stock_master)
            self._stock_master_day = today
        if code not in self.stock_master:
            return finestock.SubscriptionResult(code, finestock.SubscriptionStatus.REJECTED,
                                                broker_message="not in the LS stock list; nothing was sent")
        return await super().subscribe_price(code, exchange=exchange, timeout=timeout)

    async def recv_index(self, code, status=True):
        """지수 실시간체결(IJ_)을 구독하거나 해제한다.

        code: KOSPI/KOSDAQ/KOSPI200 또는 LS 3자리 업종코드(t8424). run()이 IndexPrice를 큐에 넣는다.
        """
        await self._subscribe(*self._index_channel(code), status)

    def _index_channel(self, code):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a non-empty subscription key")
        tr_key = self._resolve_index_code(code)
        if not re.fullmatch(r"[0-9]{3}", tr_key):
            raise ValueError("LS index requires KOSPI/KOSDAQ/KOSPI200 or a three-digit sector code")
        return "IJ_", tr_key

    async def recv_orderbook(self, code, status=True, *, exchange=None):
        self._reject_exchange(exchange, "recv_orderbook")
        channel = "HA_" if self._get_market_flag(code) == MARKET_FLAG.KOSDAQ else "H1_"
        await self._subscribe(channel, code, status)

    async def recv_order_status(self, code=None, status=True):
        if isinstance(code, bool):  # 기존 recv_order_status(False) 호출 호환
            status = code
        await self._subscribe("SC0", "", status)

    _NOTICE_CHANNELS = ("SC0", "SC1", "SC2", "SC3", "SC4")  # 주문 접수·체결·정정·취소·거부

    async def _subscribe_account_notices(self, status):
        for channel in self._NOTICE_CHANNELS:
            await self._subscribe(channel, "", status)

    async def recv_trade(self, code=None, status=True):
        await self.recv_order_status(code, status)

    async def _handle_message(self, raw):
        received_at = datetime.datetime.now(datetime.timezone.utc)
        res = json.loads(raw)
        header = res["header"]
        try:
            self._handle_frame(header, res.get("body"), received_at)
        except Exception as e:
            self._emit_frame_error(e, header.get("tr_cd"), header.get("tr_key"))

    def _handle_frame(self, header, data, received_at):
        tr_cd = header["tr_cd"]
        if "rsp_cd" in header:
            self._handle_subscription_ack(tr_cd, header["rsp_cd"] == "00000", header["rsp_cd"], header.get("rsp_msg"),
                                          on={"3": True, "4": False}.get(str(header.get("tr_type"))))
            return
        if not data:
            return
        code = header.get("tr_key", "")

        if tr_cd in ("H1_", "HA_"):
            self.add_data(self._parse_orderbook(code, data))
        elif tr_cd in ("S3_", "K3_"):
            self.add_data(self._parse_price(code, data))
        elif tr_cd == "IJ_":
            self.add_data(self._parse_index(code, data))
        elif tr_cd == "SC0":
            trade = self._parse_order_status_order(code, data)
            self.add_data(trade)
            self._publish_ls_notice(tr_cd, data, received_at, trade)
        elif tr_cd == "SC1":
            trade = self._parse_order_status_trade(code, data)
            self.add_data(trade)
            self._publish_ls_notice(tr_cd, data, received_at, trade)
        elif tr_cd in ("SC2", "SC3", "SC4"):
            self._publish_ls_notice(tr_cd, data, received_at)

    def _parse_orderbook(self, code, data):
        sells = []
        for i in range(1, 11):
            sells.append(finestock.Hoga(int(data[f'offerho{i}']), int(data[f'offerrem{i}'])))

        buys = []
        for i in range(1, 11):
            buys.append(finestock.Hoga(int(data[f'bidho{i}']), int(data[f'bidrem{i}'])))

        total_buy = int(data['totbidrem'])
        total_sell = int(data['totofferrem'])
        return finestock.OrderBook(code, total_buy, total_sell, buys, sells)

    def _parse_price(self, code, data):
        today = datetime.datetime.now().strftime('%Y%m%d')
        return finestock.Price.from_realtime_trade(
            today, code, data['price'], data['open'], data['high'], data['low'], data.get('cvolume'),
            time=data['chetime'], hightime=data['hightime'], lowtime=data['lowtime'],
            volume_amt=data.get('value'), acc_volume=data.get('volume'))

    def _parse_index(self, code, data):
        # IJ_에는 거래일자가 없어 수신 시점의 한국 날짜를 쓴다. cvolume=건별 체결량, volume=누적 거래량.
        return self._build_realtime_index(
            self._kst_today(), code or data.get('upcode'), data.get('time'), data['jisu'], data['openjisu'],
            data['highjisu'], data['lowjisu'], data.get('cvolume'), volume_amt=data.get('value'),
            acc_volume=data.get('volume'), hightime=data.get('hightime'), lowtime=data.get('lowtime'))

    def __parse_trade_flag(self, trade_code):
        if trade_code == "SONAT000":
            return finestock.TRADE_FLAG.ORDER
        elif trade_code == "SONAT001":
            return finestock.TRADE_FLAG.MODIFY
        elif trade_code == "SONAT002":
            return finestock.TRADE_FLAG.CANCEL
        elif trade_code == "SONAS100":
            return finestock.TRADE_FLAG.COMPLETE

    def __parse_order_flag(self, order_code):
        if order_code in ["01", "03"]:  #01: 현금매도, 03: 신용매도
            return finestock.ORDER_FLAG.SELL
        elif order_code in ["02", "04"]:  #02: 현금매수, 04: 신용매수
            return finestock.ORDER_FLAG.BUY

    @staticmethod
    def _number(value):
        """통보의 가격·수량은 문자열("1263", "1263.00")이나 빈 값으로 온다. 정수로 바꾸고 빈 값은 0이다."""
        text = str("" if value is None else value).strip()
        return int(float(text)) if text else 0

    def _parse_order_status_order(self, code, data):
        trade_flag = self.__parse_trade_flag(data['trcode'])
        order_flag = self.__parse_order_flag(data['ordgb'])
        price, qty = self._number(data['ordprice']), self._number(data['ordqty'])
        return finestock.Trade(data["shtcode"], data['hname'], trade_flag, order_flag, price, qty, price, qty,
                               str(data['orgordno']), data['proctm'])

    def _parse_order_status_trade(self, code, data):
        today = datetime.datetime.now().strftime('%Y%m%d')
        trade_code = data['ordxctptncode']
        trade_flag = ""
        if trade_code == "01":
            trade_flag = finestock.TRADE_FLAG.ORDER
        elif trade_code in ["02", "12"]:
            trade_flag = finestock.TRADE_FLAG.MODIFY
        elif trade_code in ["03", "13"]:
            trade_flag = finestock.TRADE_FLAG.CANCEL
        elif trade_code == "11":
            trade_flag = finestock.TRADE_FLAG.COMPLETE

        trade_price, trade_qty = self._number(data['execprc']), self._number(data['execqty'])
        if trade_flag == finestock.TRADE_FLAG.COMPLETE and not (trade_price > 0 and trade_qty > 0):
            raise ValueError("LS fill notice has no price or quantity")  # 0원 체결로 넘기지 않고 NOTICE_ERROR로 알린다
        order_flag = self.__parse_order_flag(data['ordptncode'])
        return finestock.Trade(data['shtnIsuno'], data['Isunm'], trade_flag, order_flag,
                               self._number(data['ordprc']), self._number(data['ordqty']),
                               trade_price, trade_qty, str(data['ordno']), data['exectime'])

    def _publish_ls_notice(self, channel, data, received_at, trade=None):
        from dataclasses import replace
        from finestock import OrderState

        if getattr(self, "order_notice_queue", None) is None:
            return
        state = {
            "SC2": OrderState.MODIFIED,
            "SC3": OrderState.CANCELED,
            "SC4": OrderState.REJECTED,
        }.get(channel)
        if channel == "SC0" and trade.trade_flag == finestock.TRADE_FLAG.CANCEL:
            state = OrderState.CANCEL_ACCEPTED
        elif channel == "SC0" and trade.trade_flag == finestock.TRADE_FLAG.MODIFY:
            state = OrderState.ACCEPTED
        elif channel == "SC1":
            state = {"02": OrderState.ACCEPTED, "03": OrderState.CANCEL_ACCEPTED,
                     "13": OrderState.CANCELED, "14": OrderState.REJECTED}.get(data.get("ordxctptncode"))
        if trade is None:
            flag = {"SC2": finestock.TRADE_FLAG.MODIFY, "SC3": finestock.TRADE_FLAG.CANCEL,
                    "SC4": finestock.TRADE_FLAG.REJECT}[channel]
            trade = finestock.Trade(
                data.get("shtnIsuno", ""), data.get("Isunm", ""), flag,
                self.__parse_order_flag(data.get("ordptncode")), 0, 0, 0, 0, "",
                data.get("proctm") or data.get("exectime") or "",
            )
        remain = str(data.get("unercqty", "")).strip()
        symbol = trade.code or data.get("Isuno") or ""
        if len(symbol) == 7 and symbol[0] == "A":
            symbol = symbol[1:]
        trade = replace(
            trade, code=symbol, order_num=str(data.get("ordno") or ""), orig_order_num=str(data.get("orgordno") or ""),
            qty=int(trade.qty or 0), trade_qty=int(trade.trade_qty or 0),
            remaining_qty=int(remain) if remain.isdecimal() else None,
            fill_id=str(data.get("execno") or "").strip() or None,
        )
        account = str(data.get("accno") or "").strip() if channel != "SC0" else ""
        self._publish_order_notice(trade, state=state, received_at=received_at, account_num=account or None)
