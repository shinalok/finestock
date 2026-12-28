"""Kiwoom 시세·호가·지수·투자자 조회. Kiwoom 클래스가 상속해 쓴다."""
import datetime
import json
import re

from loguru import logger

import finestock
from finestock.comm.index_minute import merge_closing_bars


class KiwoomMarket:
              
    # 거래소별 종목코드 접미사: KRX는 없음, NXT는 _NX, 통합(SOR)은 _AL
    SYMBOL_SUFFIXES = {
        finestock.QuoteExchange.KRX: "",
        finestock.QuoteExchange.NXT: "_NX",
        finestock.QuoteExchange.UNIFIED: "_AL",
    }

    def get_price(self, code, exchange=None, regular_close=False):
        """현재가. exchange 생략 시 통합(_AL). 키움은 정규장 마감 기준 조회를 제공하지 않아
        regular_close=True면 NotImplementedError다."""
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_price")
        suffix = self.SYMBOL_SUFFIXES[exchange]
        url = f"{self.DOMAIN}/{self.STOCK_INFO}"
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10001",
            "cont-yn": "N",
            "next-key": "",
        }
        response = self._request("POST", url, headers=header,
                                 data=json.dumps({"stk_cd": f"{code}{suffix}"}),
                                 log_tag="Kiwoom.get_price")
        res = self._query_json(response, "get_price")
        data = res.get("output", res)
        parse_price = lambda key: abs(self._parse_float(data.get(key, 0)))
        try:
            price = self._price(data.get("cur_prc"))
        except ValueError as e:
            raise finestock.FinestockAPIError(f"Kiwoom get_price({code}) has no valid cur_prc: {e}") from None
        return finestock.Price.from_values(
            datetime.datetime.now().strftime("%Y%m%d"), code, price,
            parse_price("open_pric"), parse_price("high_pric"),
            parse_price("low_pric"), price, self._parse_int(data.get("trde_qty", 0)),
            self._parse_int(data.get("trde_prica", 0)), exchange=exchange)

    def get_prices(self, codes, exchange=None, regular_close=False):
        """멀티 현재가(ka10095 지정종목 정보요청). 1회 최대 30종목씩 분할 호출한다.

        exchange 생략 시 통합(_AL). KRX/NXT/UNIFIED를 종목코드 접미사("", "_NX", "_AL")로
        구분하며, 키움은 정규장 마감 기준 조회를 제공하지 않아 regular_close=True면 NotImplementedError다.
        """
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_prices")
        suffix = self.SYMBOL_SUFFIXES[exchange]
        return self._collect_prices_in_chunks(
            codes,
            self._MULTI_PRICE_BATCH_SIZE,
            lambda chunk: self._fetch_multi_price_chunk(chunk, exchange, suffix),
            interval=self._MULTI_PRICE_INTERVAL,
        )

    def _fetch_multi_price_chunk(self, codes, exchange, suffix):
        url = f"{self.DOMAIN}/{self.STOCK_INFO}"
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10095",
            "cont-yn": "N",
            "next-key": "",
        }
        stk_cd = "|".join(f"{code}{suffix}" for code in codes)
        response = self._request("POST", url, headers=header,
                                 data=json.dumps({"stk_cd": stk_cd}),
                                 log_tag="Kiwoom.get_prices")
        res = self._query_json(response, "get_prices")
        rows = res.get("atn_stk_infr")
        if rows is None:
            rows = res.get("output")
        default_today = datetime.datetime.now().strftime("%Y%m%d")
        prices = []
        for row in self._price_rows(rows, "stk_cd"):
            parse_price = lambda key, r=row: abs(self._parse_float(r.get(key, 0)))
            try:
                price = self._price(row.get("cur_prc"))
            except ValueError as e:  # 결과에서 빼면 공통 처리가 시세를 받지 못한 종목으로 경고한다
                logger.warning(f"[Kiwoom.get_prices] {row.get('stk_cd')} cur_prc: {e}")
                continue
            workday = str(row.get("dt") or "").strip() or default_today
            time_val = str(row.get("cntr_tm") or "").strip() or None
            prices.append(finestock.Price.from_values(
                workday,
                self._strip_exchange_suffix(row.get("stk_cd", "")),
                price,
                parse_price("open_pric"),
                parse_price("high_pric"),
                parse_price("low_pric"),
                price,
                self._parse_int(row.get("trde_qty", 0)),
                self._parse_int(row.get("trde_prica", 0)),
                time=time_val,
                exchange=exchange,
            ))
        return prices

    def get_ohlcv(self, code, frdate="", todate="", cts_date="", tr_cont_key="", exchange=None,
                  regular_close=False, *, adjusted=None):
        # TR: ka10081 (Stock Daily Chart)
        # params: {stk_cd, base_dt, upd_stkpc_tp}
        # adjusted=False면 원주가, True·None(기본)이면 수정주가. 다른 증권사 일봉(KIS/LS/NH/DB)의
        # 기본 기준에 맞춘 것이다. 키움은 todate(base_dt) 이전에 있었던 권리락만 반영한다.
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_ohlcv")
        params = {
            "stk_cd": f"{code}{self.SYMBOL_SUFFIXES[exchange]}",
            "base_dt": todate if todate else datetime.datetime.now().strftime("%Y%m%d"),
            "upd_stkpc_tp": "0" if adjusted is False else "1" # 0:raw, 1:adjusted
        }
        prices = sorted(self._get_chart_sync("ka10081", params, frdate=frdate),
                        key=lambda item: item.workday)  # 서버는 최신 일자부터 내려준다 -> 오름차순
        return [finestock.Price.from_values(
            item.workday, code, item.price, item.open, item.high, item.low, item.close,
            item.volume, item.volume_amt, time=item.time, hightime=item.hightime,
            lowtime=item.lowtime, exchange=exchange) for item in prices]

    _DAILY_CHART_TRS = ("ka10081", "ka20006")
    _CHART_MAX_PAGES = 100

    def _get_chart_sync(self, tr_code, params, next_key="", frdate=""):
        """차트 TR을 조회한다. 일봉은 한 번에 600행까지만 오므로 frdate에 닿을 때까지 이어 받는다.

        frdate가 없으면 첫 페이지만 받는다. 이어받을 수 없으면 앞부분이 빠진 목록 대신
        FinestockIncompleteHistoryError를 낸다. 서버가 최신 일자부터 주므로 결과도 그 순서다.
        """
        url = f"{self.DOMAIN}/{self.STOCK_CHART}"
        rows, seen_days, seen_keys = [], set(), set()
        for page in range(self._CHART_MAX_PAGES):
            header = {
                "Content-Type": "application/json;charset=UTF-8",
                "authorization": f"{self.token_type} {self.access_token}",
                "api-id": tr_code,
                "cont-yn": "Y" if next_key else "N",
                "next-key": next_key
            }
            with self._history_page(page):
                response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
                res = self._query_json(response, "chart")
                block = self._parse_ohlcv(res.get("output", res), tr_code)
            if tr_code not in self._DAILY_CHART_TRS:
                return [bar for bar in block if not frdate or bar.workday >= frdate]
            rows.extend(bar for bar in block if bar.workday not in seen_days)
            seen_days.update(bar.workday for bar in block)
            more = str(response.headers.get("cont-yn") or "").strip().upper() == "Y"
            if not frdate or not more or not block or min(seen_days) <= frdate:
                return [bar for bar in rows if not frdate or bar.workday >= frdate]
            next_key = str(response.headers.get("next-key") or "").strip()
            if not next_key or next_key in seen_keys:
                raise finestock.FinestockIncompleteHistoryError(
                    f"Kiwoom {tr_code}: server announced more pages but gave no new continuation key")
            seen_keys.add(next_key)
        raise finestock.FinestockIncompleteHistoryError(
            f"Kiwoom {tr_code}: more than {self._CHART_MAX_PAGES} pages; refusing to truncate")

    def get_ohlcv_min(self, code, todate="", exchgubun=None, cts_date="", cts_time="", tr_cont_key="",
                      exchange=None, regular_close=False, *, adjusted=None):
        # TR: ka10080 (Stock Minute Chart)
        # params: {stk_cd, base_dt, tic_scope, upd_stkpc_tp}
        # adjusted=True면 수정주가, 그 외(None 포함)는 원주가. 분봉은 LS도 원주가라 원주가를 유지한다.
        exchange = self._resolve_exchange(exchange, regular_close, exchgubun)
        self._reject_regular_close(regular_close, "get_ohlcv_min")
        todate = todate if todate else datetime.datetime.now().strftime("%Y%m%d")
        params = {
            "stk_cd": f"{code}{self.SYMBOL_SUFFIXES[exchange]}",
            "base_dt": todate,
            "tic_scope": "1", # 1 minute
            "upd_stkpc_tp": "1" if adjusted else "0" # 0:raw, 1:adjusted
        }
        # Note: Minute chart filtering by daily frdate might need implicit logic (e.g. only date part)
        # Since fine_stock.Price.workday for minute data might be "YYYYMMDD", string comparison works if frdate is "YYYYMMDD"
        prices = self._get_chart_sync("ka10080", params, next_key=tr_cont_key,
                                      frdate=cts_date if cts_date.strip() else "")
        # 서버는 todate 하루 뒤에 직전 영업일 일부(900건 한도)까지 붙여 준다 -> todate 하루만 남긴다.
        # 시간외 종가는 15:35 한 봉으로 오므로 오름차순·15:30 봉에 통합한다.
        return self._normalize_minute_bars([finestock.Price.from_values(
            item.workday, code, item.price, item.open, item.high, item.low, item.close,
            item.volume, item.volume_amt, time=item.time, hightime=item.hightime,
            lowtime=item.lowtime, exchange=exchange) for item in prices if item.workday == todate], exchange)

    def get_index(self, code, frdate="", todate="", cts_date="", tr_cont_key=""):
        # TR: ka20006 (Index Daily Chart)
        # params: {inds_cd, base_dt}
        # 장중 당일(todate) 조회 시 마지막 행의 close는 실시간 현재가다.
        resolved_code = self._resolve_index_code(code)
        params = {
            "inds_cd": resolved_code,
            "base_dt": todate if todate else datetime.datetime.now().strftime("%Y%m%d"),
        }
        prices = self._get_chart_sync("ka20006", params, next_key=tr_cont_key, frdate=frdate)
        return sorted(prices, key=lambda item: item.workday)  # 서버는 최신 일자부터 내려준다 -> 오름차순

    def get_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """종목별 투자자 순매수 일별 목록 (ka10059, KRX 기준). 날짜 오름차순 정렬.

        금액은 백만원을 원으로 환산하고 수량은 주다. 외국인은 등록·미등록(내외국인) 합계다.
        frdate를 생략하면 최근 약 30거래일이다. 금액과 수량을 따로, 100일씩 이어서 조회한다.
        """
        code = str(code).strip()
        start, end = self._investor_range(frdate, todate)
        amounts = self._investor_days(code, start, end, "1", 1000000, False)
        quantities = self._investor_days(code, start, end, "2", 1, True)
        return self._merge_investor_days(code, amounts, quantities)

    def _investor_days(self, code, start, end, amt_qty_tp, unit, started):
        """ka10059를 start까지 이어 받아 {날짜: [외국인, 기관, 개인]}으로 돌려준다. amt_qty_tp는 1 금액, 2 수량이다."""
        body = json.dumps({"dt": end.strftime("%Y%m%d"), "stk_cd": code, "amt_qty_tp": amt_qty_tp,
                           "trde_tp": "0", "unit_tp": "1"})  # 순매수, 1주 단위

        def fetch(key):
            response = self._request("POST", f"{self.DOMAIN}/{self.INVESTOR}", headers={
                "Content-Type": "application/json;charset=UTF-8",
                "authorization": f"{self.token_type} {self.access_token}",
                "api-id": "ka10059",
                "cont-yn": "Y" if key else "N",
                "next-key": key or "",
            }, data=body, log_tag="Kiwoom.get_investor")
            res = self._query_json(response, "get_investor")
            rows = res.get("stk_invsr_orgn")
            more = str(response.headers.get("cont-yn") or "").strip().upper() == "Y"
            # 최근 날짜부터 온다. 시작일에 닿으면 더 받지 않는다.
            if not more or (rows and str(rows[-1].get("dt") or "") <= start.strftime("%Y%m%d")):
                return rows, None
            return rows, str(response.headers.get("next-key") or "").strip()

        days = {}
        for row in self._master_pages(fetch, "get_investor", self._HISTORY_INTERVAL, started=started):
            workday = self._parse_date(str(row.get("dt") or "").strip(), "Kiwoom investor date")
            if workday in days:
                raise finestock.FinestockIncompleteHistoryError(f"Kiwoom get_investor returned {workday} twice")
            days[workday] = self._investor_values(row, ("frgnr_invsr", "natfor"), "orgn", "ind_invsr", unit)
        return {day: values for day, values in days.items() if start <= day <= end}

    def _investor_values(self, row, foreign_keys, institution_key, individual_key, unit):
        def number(key):
            return int(self._pnl_number(row, key, label="Kiwoom investor")) * unit
        return [sum(number(key) for key in foreign_keys), number(institution_key), number(individual_key)]

    def get_index_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """시장·업종별 투자자 순매수 일별 목록 (ka10051, KRX 기준).

        code는 지수 이름(KOSPI/KOSDAQ) 또는 키움 3자리 업종코드다. ka10051은 하루씩만 조회되므로
        기간은 31일까지다. 금액은 억원을 원으로, 수량은 천주를 주로 환산한다.
        외국인은 등록·미등록(내국인대우외국인) 합계다. 날짜 오름차순 정렬.
        """
        orig_code = str(code).strip()
        inds_cd = self._resolve_index_code(orig_code)
        mrkt_tp = {"0": "0", "1": "1"}.get(inds_cd[:1])
        # 150(코스닥150)은 행이 있지만 투자자 금액이 항상 0이다(2026-12-23 운영). 0을 실제 값으로 돌려주지 않는다.
        if mrkt_tp is None or inds_cd == "150" or not re.fullmatch(r"[0-9]{3}", inds_cd):
            raise NotImplementedError(
                f"{self.api_type}.get_index_investor does not support {orig_code}; ka10051 covers KOSPI and KOSDAQ sectors")
        today = datetime.datetime.now().strftime("%Y%m%d")
        start, end = self._history_range(frdate or todate or today, min(todate or today, today), None)
        if (end - start).days >= self._HISTORY_MAX_DAYS:
            raise ValueError(f"range exceeds {self._HISTORY_MAX_DAYS} days; query it in smaller parts")

        # 휴장일을 물으면 직전 거래일 값이 그대로 오고 응답에는 날짜가 없다. 전 평일의 행과 완전히 같으면 휴장일이다.
        day = start - datetime.timedelta(days=1)
        while day.weekday() >= 5:
            day -= datetime.timedelta(days=1)
        flows, previous, page = [], None, 0
        while day <= end:
            if day.weekday() < 5:
                with self._history_page(page):
                    row = self._index_investor_row(inds_cd, mrkt_tp, day)
                if day >= start and row != previous:
                    with self._history_page(page):
                        quantity = self._index_investor_row(inds_cd, mrkt_tp, day, amt_qty_tp="1")
                    amounts, volumes = (
                        self._investor_values(values, ("frgnr_netprps", "native_trmt_frgnr_netprps"),
                                              "orgn_netprps", "ind_netprps", unit)
                        for values, unit in ((row, 100000000), (quantity, 1000)))
                    if not any(amounts):
                        logger.warning(f"[{self.api_type}.get_index_investor] {orig_code} {day:%Y%m%d}: 투자자 금액이 "
                                       "모두 0입니다. 증권사가 이 업종의 값을 제공하지 않을 수 있습니다")
                    flows.append(finestock.InvestorFlow(day.strftime("%Y%m%d"), orig_code, *amounts, *volumes))
                previous = row
                page += 1
            day += datetime.timedelta(days=1)
        return flows

    def _index_investor_row(self, inds_cd, mrkt_tp, day, amt_qty_tp="0"):
        """ka10051 하루치에서 업종 한 행을 고른다. amt_qty_tp는 0 금액(억원), 1 수량(천주)이다."""
        response = self._request("POST", f"{self.DOMAIN}/{self.INDEX_INVESTOR}", headers={
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10051",
            "cont-yn": "N",
            "next-key": "",
        }, data=json.dumps({
            "mrkt_tp": mrkt_tp,
            "amt_qty_tp": amt_qty_tp,
            "base_dt": day.strftime("%Y%m%d"),
            "stex_tp": "1",  # KRX
        }), log_tag="Kiwoom.get_index_investor")
        res = self._query_json(response, "get_index_investor")
        rows = [row for row in self._price_rows(res.get("inds_netprps"), "inds_cd")
                if str(row["inds_cd"]).strip().split("_")[0] == inds_cd]
        if len(rows) != 1:
            raise finestock.FinestockAPIError(f"Kiwoom ka10051 returned {len(rows)} rows for sector {inds_cd}")
        return rows[0]

    def get_index_min(self, code, todate="", cts_date=" ", cts_time="", tr_cont_key=""):
        # TR: ka20005 (Index Minute Chart)
        # params: {inds_cd, base_dt, tic_scope}
        params = {
            "inds_cd": self._resolve_index_code(code),
            "base_dt": todate if todate else datetime.datetime.now().strftime("%Y%m%d"),
            "tic_scope": "1" # 1 minute
        }
        prices = self._get_chart_sync("ka20005", params, next_key=tr_cont_key, frdate=cts_date if cts_date.strip() else "")
        # 시간 오름차순. 마감 뒤 15:31~15:33 봉으로 나뉘어 오는 마감 데이터는 15:30 봉에 합친다.
        return merge_closing_bars(prices, source="Kiwoom.get_index_min")

    def _parse_ohlcv(self, data, tr_code):
        ohlcvs = []
        
        # Determine list data based on TR code if directly in data dict
        items = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            if tr_code == "ka10081":
                items = data.get('stk_dt_pole_chart_qry', [])
            elif tr_code == "ka10080":
                 items = data.get('stk_min_pole_chart_qry', [])
            elif tr_code == "ka20006":
                 items = data.get('inds_dt_pole_qry', [])
            elif tr_code == "ka20005":
                 items = data.get('inds_min_pole_qry', [])
        
        failed = 0
        for item in items:
            try:
                # Mapping depends on TR code
                if tr_code == "ka10081": # Stock Daily
                    ohlcvs.append(finestock.Price(
                        item['dt'], "", item['cur_prc'], item['open_pric'], item['high_pric'],
                        item['low_pric'], item['cur_prc'], item['trde_qty'], item['trde_prica']
                    ))
                elif tr_code == "ka10080": # Stock Minute
                    # 데이터가 없는 구간은 모든 필드가 빈 문자열인 행 하나로 온다.
                    cntr_tm = str(item.get('cntr_tm', ''))
                    if len(cntr_tm) != 14:
                        continue
                    # cntr_tm은 YYYYMMDDHHMMSS, 가격은 전일대비 부호(+/-)가 붙어 온다.
                    # 분봉 응답에는 거래대금이 없어 volume_amt는 0이다.
                    price = abs(float(item['cur_prc']))
                    ohlcvs.append(finestock.Price(
                        cntr_tm[:8], "", price, abs(float(item['open_pric'])),
                        abs(float(item['high_pric'])), abs(float(item['low_pric'])), price,
                        int(item['trde_qty']), 0, cntr_tm[8:]
                    ))
                elif tr_code == "ka20006": # Index Daily
                    if not item['dt']: continue
                    ohlcvs.append(finestock.Price.from_values(
                        item['dt'], "", 
                        float(item['cur_prc']) / 100, 
                        float(item['open_pric']) / 100, 
                        float(item['high_pric']) / 100,
                        float(item['low_pric']) / 100, 
                        float(item['cur_prc']) / 100, 
                        item['trde_qty'], 
                        item.get('trde_prica', 0)
                    ))
                elif tr_code == "ka20005": # Index Minute
                    cntr_tm = str(item.get('cntr_tm') or '').strip()
                    if not cntr_tm:  # 데이터가 없는 구간의 빈 행
                        continue
                    # 명세에 cntr_tm 형식이 없어 주식 분봉(ka10080)과 같은 YYYYMMDDHHMMSS만 받는다.
                    # 다른 형식이면 거래일을 알 수 없으므로 추정하지 않고 해석 실패로 본다.
                    if not re.fullmatch(r"[0-9]{14}", cntr_tm):
                        raise ValueError("cntr_tm is not YYYYMMDDHHMMSS")
                    # 응답에 거래대금이 없어 volume_amt는 None이다. 지수는 100배 값이며 부호가 붙을 수 있다.
                    price = abs(float(item['cur_prc'])) / 100
                    ohlcvs.append(finestock.Price.from_values(
                        cntr_tm[:8], "", price,
                        abs(float(item['open_pric'])) / 100,
                        abs(float(item['high_pric'])) / 100,
                        abs(float(item['low_pric'])) / 100, price,
                        item['trde_qty'], None, cntr_tm[8:]
                    ))
            except Exception as e:
                logger.warning(f"Parse error for item {item}: {e}")
                failed += 1
                continue
        if failed and not ohlcvs:
            # 행이 왔는데 하나도 해석하지 못했다. 빈 목록이면 "데이터 없음"과 구분되지 않는다.
            raise finestock.FinestockAPIError(f"Kiwoom {tr_code}: none of the {failed} rows could be parsed")
        return ohlcvs

    def get_orderbook(self, code):
        # TR: ka10004 (Stock Quote - Hoga)
        # Endpoint: /api/dostk/mrkcond
        # params: {stk_cd}
        url = f"{self.DOMAIN}/{self.STOCK_ORDERBOOK}"
        
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10004",
            "cont-yn": "N",
            "next-key": ""
        }
        
        params = {
            "stk_cd": code
        }
        
        response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
        self._query_json(response, "get_orderbook")
        
        if response.status_code == 200:
            try:
                res = response.json()
                # Debug logging to see structure if needed
                # logger.debug(f"[Kiwoom] Orderbook Response: {res}")
                
                if res.get('rt_cd', '0') == '0':
                    # Parse OrderBook
                    # Response body contains fields directly? Or in output?
                    # Based on search, it seems fields are in the body (or 'output' if consistent with chart)
                    # Let's check if 'output' exists, otherwise use 'res'.
                    # Reference [1] says response body has the fields. Kiwoom REST often wraps in 'output' or 'list'.
                    # For ka10004, let's assume 'output' block based on previous patterns.
                    data = res.get('output', res)
                    
                    buys = []
                    sells = []
                    
                    # 10 levels
                    for i in range(1, 11):
                        # Sell side: sel_1st_pre_bid ... sel_10th_pre_bid
                        # Buy side: buy_1st_pre_bid ... buy_10th_pre_bid
                        # Quantities: sel_1st_pre_req ...
                        
                        if i == 1:
                            s_price = data.get('sel_fpr_bid', '0')
                            s_qty = data.get('sel_fpr_req', '0')
                            b_price = data.get('buy_fpr_bid', '0')
                            b_qty = data.get('buy_fpr_req', '0')
                        else:
                            s_price = data.get(f'sel_{i}th_pre_bid', '0')
                            s_qty = data.get(f'sel_{i}th_pre_req', '0')
                            b_price = data.get(f'buy_{i}th_pre_bid', '0')
                            b_qty = data.get(f'buy_{i}th_pre_req', '0')

                        # 가격에는 전일대비 부호(+/-)가 붙는다. 비었거나 0이면 그 단계에 호가가 없는 것이다.
                        # 숫자가 아니면 단계를 빼지 않고 아래 except에서 FinestockAPIError로 알린다.
                        s_price, b_price = abs(int(s_price or 0)), abs(int(b_price or 0))
                        if s_price:
                            sells.append(finestock.Hoga(s_price, int(s_qty)))
                        if b_price:
                            buys.append(finestock.Hoga(b_price, int(b_qty)))
                            
                    total_sell = int(data.get('tot_sel_req', '0'))
                    total_buy = int(data.get('tot_buy_req', '0'))
                    
                    return finestock.OrderBook(
                        code=code,
                        total_buy=total_buy,
                        total_sell=total_sell,
                        buy=buys,
                        sell=sells
                    )
                else:
                    logger.error(f"[Kiwoom] Error Code: {res.get('rt_cd')}")
                    logger.error(f"[Kiwoom] Error Msg: {res.get('msg1')} {res.get('msg2')}")
            except Exception as e:
                raise finestock.FinestockAPIError(f"Kiwoom response could not be parsed: {e}") from e
        return None
