"""Kiwoom 실시간 구독과 수신 프레임 해석. Kiwoom 클래스가 상속해 쓴다."""
import datetime
import asyncio
import json
import re

from loguru import logger

import finestock


class KiwoomRealtime:
    async def _send_subscription(self, tr_type, code, status=True):
        # 해지는 REMOVE다. REG+refresh=0은 해지가 아니라 기존 등록을 지우고 이 항목을 다시 등록한다.
        if status:
            packet = {"trnm": "REG", "grp_no": "1", "refresh": "1",
                      "data": [{"item": [code], "type": [tr_type]}]}
        else:
            packet = {"trnm": "REMOVE", "grp_no": "1", "data": [{"item": [code], "type": [tr_type]}]}
        msg = json.dumps(packet)
        logger.info(f"[Kiwoom WS] Sending Subscription ({tr_type}): {msg}")
        await self.ws.send(msg)

    _NOTICE_CHANNELS = ("00",)
    _CLOSE_AFTER_RUN = False
    _LOGIN_TIMEOUT = 10  # 초

    async def _after_connect(self):
        self._login_result = None
        if self.access_token:
            await self.login()

    _login_result = None  # 이 연결의 로그인 결과. None 대기 중, True 승인, (코드, 문구) 거절

    def _login_state(self):
        return self._login_result

    # 구독 응답에 채널도 종목도 없다(2026-12-28 실전·모의 실측). 채널과 관계없이 보낸 순서로만 짝을 맞출 수 있다.
    def _lane(self, channel):
        return list(self._sent)

    def _tracks(self, channel):
        return True

    def _symbol(self, channel, key):
        return self._extract_exchange_and_code(key)[0]

    _SEND_INTERVAL = 0.21  # 초. 등록·해지는 합쳐서 초당 5건이다(키움 답변 2026-12-01)

    async def _prepare_restore(self):
        """재접속 때는 로그인 승인을 받은 뒤에 구독을 다시 보낸다."""
        ws = self.ws
        await self._wait_until(lambda: self._login_result is not None, asyncio.get_running_loop().time() + self._LOGIN_TIMEOUT, ws)
        if self._login_result is not True:
            raise finestock.FinestockAuthError(f"Kiwoom websocket login failed: {self._login_result or 'no answer'}")

    async def login(self):
        msg = json.dumps({
            "trnm": "LOGIN",
            "token": self.access_token
        })
        logger.info("[Kiwoom WS] Sending Login")
        await self.ws.send(msg)

    async def _handle_message(self, raw):
        res = json.loads(raw)
        trnm = res.get('trnm')
        if trnm == 'LOGIN':
            self._login_result = True if res.get('return_code') == 0 else (str(res.get('return_code')), res.get('return_msg'))
            if res.get('return_code') != 0:
                logger.error(f"[Kiwoom WS] Login Failed: {res.get('return_msg')}")
                if not self._reconnecting:  # 재접속 중이면 복원하는 쪽이 실패로 보고 다시 접속한다
                    self._emit(finestock.StreamEventKind.SUBSCRIBE_ERROR, "websocket login rejected", trnm)
                    self.stop()
            else:
                logger.info("[Kiwoom WS] Login Success")
        elif trnm == 'PING':
            await self.ws.send(raw)  # Echo back
        elif trnm in ('REG', 'REMOVE'):
            # 응답에 채널이 따로 없고 문구에만 있다. 없는 종목코드는 거절하지 않고 승인한다(2026-12-24 모의 실측).
            self._handle_subscription_ack(None, res.get('return_code') in (0, '0', None), res.get('return_code'),
                                          res.get('return_msg'), on=trnm == 'REG')
        elif trnm == 'SYSTEM':
            # 같은 앱키로 다시 접속하면 먼저 맺은 연결에 R10001을 보내고 끊는다(2026-12-28 실전 실측). 모의는 안내 없이 끊는다.
            logger.error(f"[Kiwoom WS] {res.get('code')}: {res.get('message')}")
            if res.get('code') == 'R10001':
                self._session_replaced = True
                self._emit(finestock.StreamEventKind.SESSION_REPLACED, str(res.get('message') or ''))
        elif trnm == 'REAL':
            # {'data': [{'values': {'20': '...', '10': '...'}, 'type': '0B', ...}], 'trnm': 'REAL'}
            for item in res.get('data', []):
                self._handle_real_item(item)

    def _handle_real_item(self, item):
        """한 프레임에 여러 항목이 온다. 하나가 깨져도 나머지는 처리한다."""
        info = item if isinstance(item, dict) else {}
        kind = info.get('type')
        try:
            if kind == '0B':
                self._parse_real_price(item)
            elif kind == '0J':  # Index Realtime
                self._parse_real_index(item)
            elif kind == '0D':  # Orderbook Realtime
                self._parse_real_orderbook(item)
            elif kind == '00':  # Order Status Realtime
                self._parse_real_order_status(item)
        except Exception as e:
            self._emit_frame_error(e, kind, info.get('item'))

    @staticmethod
    def _extract_exchange_and_code(item_code):
        if not item_code:
            return "", finestock.QuoteExchange.KRX
        if item_code.endswith("_NX"):
            return item_code[:-3], finestock.QuoteExchange.NXT
        elif item_code.endswith("_AL"):
            return item_code[:-3], finestock.QuoteExchange.UNIFIED
        return item_code, finestock.QuoteExchange.KRX

    def _parse_real_price(self, item):
        values = item.get('values', {})
        code, exch = self._extract_exchange_and_code(item.get('item', ''))
        
        # Mapping based on standard Kiwoom FIDs (approximate)
        # 10: Current Price (cur_prc)
        # 11: Fluctuation (diff)
        # 12: Fluctuation Rate (diff_rate)
        # 13: Accumulated volume
        # 14: Accumulated trade value
        # 15: Tick volume, with a sign indicating buy or sell
        # 16: Open (oprc)
        # 17: High (hgpr)
        # 18: Low (lwpr)
        # 20: Time (tr_tm)
        
        today = datetime.datetime.now().strftime("%Y%m%d")
        cur_prc = values.get('10')
        time_str = values.get('20', '')
        
        # Prices are often signed (+/-), remove sign for float conversion
        # And check if need /100. REST API needed it. 
        # If 181300 is Samsung, it seems raw won.
        
        price = self._price(cur_prc)
        open_p = abs(self._parse_int(values.get('16', '0')))
        high_p = abs(self._parse_int(values.get('17', '0')))
        low_p = abs(self._parse_int(values.get('18', '0')))
        
        p = finestock.Price.from_realtime_trade(
            today, code, price,
            open_p, high_p, low_p, values.get('15'),
            time=time_str,
            exchange=exch,
            volume_amt=values.get('14'),
            acc_volume=values.get('13'),
        )
        self.add_price(p)

    def _parse_real_index(self, item):
        # 0J: 20 체결시간, 10/16/17/18 현재·시·고·저(부호 포함), 15 건별 거래량(+매수/-매도),
        # 13 누적거래량, 14 누적거래대금(백만원, 원값 그대로). 거래일자가 없어 수신 시점의 한국 날짜를 쓴다.
        values = item.get('values') or {}
        self.add_price(self._build_realtime_index(
            self._kst_today(), item.get('item', ''), values.get('20'), values['10'], values['16'],
            values['17'], values['18'], values.get('15'), volume_amt=values.get('14'),
            acc_volume=values.get('13')))

    def _parse_real_orderbook(self, item):
        values = item.get('values', {})
        code, exch = self._extract_exchange_and_code(item.get('item', ''))
        
        # Kiwoom Realtime Hoga (0D) FIDs
        # Sell Price 1~10: 41~50
        # Buy Price 1~10: 51~60
        # Sell Qty 1~10: 61~70
        # Buy Qty 1~10: 71~80
        # Total Sell Qty: 121
        # Total Buy Qty: 125
        
        buys = []
        sells = []
        
        for i in range(10):
            s_price_fid = str(41 + i)
            b_price_fid = str(51 + i)
            s_qty_fid = str(61 + i)
            b_qty_fid = str(71 + i)
            
            s_price = values.get(s_price_fid, '0')
            b_price = values.get(b_price_fid, '0')
            s_qty = values.get(s_qty_fid, '0')
            b_qty = values.get(b_qty_fid, '0')
            
            if self._parse_int(s_price) != 0:
                sells.append(finestock.Hoga(abs(self._parse_int(s_price)), self._parse_int(s_qty)))
            if self._parse_int(b_price) != 0:
                buys.append(finestock.Hoga(abs(self._parse_int(b_price)), self._parse_int(b_qty)))
        
        total_sell = self._parse_int(values.get('121', '0'))
        total_buy = self._parse_int(values.get('125', '0'))
        
        ob = finestock.OrderBook(
            code=code,
            total_buy=total_buy,
            total_sell=total_sell,
            buy=buys,
            sell=sells,
            exchange=exch
        )
        self.add_orderbook(ob)

    def _parse_real_order_status(self, item):
        values = item.get('values', {})
        
        # 913 주문상태(접수/체결/확인/취소/거부), 905 주문구분(+매수, -매도, 매수취소 등), 907 매도수구분(1:매도 2:매수)
        status_str = str(values.get('913') or '')
        buysell_str = str(values.get('905') or '')
        trade_flag = finestock.TRADE_FLAG.ORDER
        if '체결' in status_str:
            trade_flag = finestock.TRADE_FLAG.COMPLETE
        elif '거부' in status_str:
            trade_flag = finestock.TRADE_FLAG.REJECT
        elif '취소' in status_str or ('확인' in status_str and '취소' in buysell_str):
            trade_flag = finestock.TRADE_FLAG.CANCEL
        elif '정정' in status_str or ('확인' in status_str and '정정' in buysell_str):
            trade_flag = finestock.TRADE_FLAG.MODIFY

        if '매도' in buysell_str:
            order_flag = finestock.ORDER_FLAG.SELL
        elif '매수' in buysell_str:
            order_flag = finestock.ORDER_FLAG.BUY
        else:
            # 모르는 값을 매수로 단정하지 않는다. DB증권과 같이 VIEW가 "알 수 없음"이다.
            order_flag = {'1': finestock.ORDER_FLAG.SELL, '2': finestock.ORDER_FLAG.BUY}.get(
                str(values.get('907') or '').strip(), finestock.ORDER_FLAG.VIEW)
            if order_flag is finestock.ORDER_FLAG.VIEW:
                logger.warning(f"[Kiwoom.run] 주문통보의 매매구분을 알 수 없습니다: 905={buysell_str!r} "
                               f"907={values.get('907')!r}")

        trade = finestock.Trade(
            code=values.get('9001', ''),
            name=values.get('302', ''),
            trade_flag=trade_flag,
            order_flag=order_flag,
            price=self._parse_int(values.get('901', '0')),
            qty=self._parse_int(values.get('900', '0')),
            trade_price=self._parse_int(values.get('910', '0')),
            trade_qty=self._parse_int(values.get('911', '0')),
            order_num=values.get('9203', '').strip(),
            order_time=values.get('908', '')
        )
        self.add_trade(trade)
        self._publish_kiwoom_notice(trade, values, status_str, buysell_str)

    def _publish_kiwoom_notice(self, trade, values, status, action):
        if getattr(self, "order_notice_queue", None) is None:
            return
        from dataclasses import replace

        status = str(status or "").strip()
        state = {
            "접수": finestock.OrderState.ACCEPTED, "취소": finestock.OrderState.CANCELED,
            "거부": finestock.OrderState.REJECTED, "체결": None,
        }.get(status, finestock.OrderState.UNKNOWN)
        action = action if isinstance(action, str) else ""
        if "취소" in action and status in ("접수", "확인"):
            state = finestock.OrderState.CANCEL_ACCEPTED if status == "접수" else finestock.OrderState.CANCELED
        elif "정정" in action and status == "확인":
            state = finestock.OrderState.MODIFIED
        def unsigned(field):
            value = str(values.get(field)).strip()
            return int(value) if value.isdecimal() else None

        symbol = str(trade.code or "").strip()
        if len(symbol) == 7 and symbol.startswith("A"):
            symbol = symbol[1:]
        trade = replace(trade, orig_order_num=str(values.get("904") or "").strip(),
                        code=symbol, remaining_qty=unsigned("902"),
                        trade_price=unsigned("914") or 0, trade_qty=unsigned("915") or 0,
                        fill_id=str(values.get("909") or "").strip() or None)
        self._publish_order_notice(trade, state=state,
                                   account_num=str(values.get("9201") or "").strip() or None,
                                   cumulative_filled_quantity=unsigned("911"),
                                   cumulative_filled_amount=unsigned("903"))

    async def recv_price(self, code, status=True, *, exchange=None):
        await self._subscribe(*self._price_channel(code, exchange), status)

    def _price_channel(self, code, exchange):
        return "0B", f"{code}{self.SYMBOL_SUFFIXES[self._resolve_exchange(exchange)]}"

    async def recv_index(self, code, status=True):
        """업종지수(0J)를 구독하거나 해제한다. code: KOSPI/KOSDAQ/KOSPI200 또는 키움 3자리 업종코드."""
        await self._subscribe(*self._index_channel(code), status)

    def _index_channel(self, code):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a non-empty subscription key")
        tr_key = self._resolve_index_code(code)
        if not re.fullmatch(r"[0-9]{3}", tr_key):
            raise ValueError("Kiwoom index requires KOSPI/KOSDAQ/KOSPI200 or a three-digit sector code")
        return "0J", tr_key

    async def recv_orderbook(self, code, status=True, *, exchange=None):
        exchange = self._resolve_exchange(exchange)
        suffix = self.SYMBOL_SUFFIXES[exchange]
        # Subscription Packet (REG) for Orderbook (0D)
        await self._subscribe("0D", f"{code}{suffix}", status)

    async def recv_order_status(self, code=None, status=True):
        if isinstance(code, bool):  # 기존 recv_order_status(False) 호출 호환
            status = code
        await self._subscribe("00", "", status)
