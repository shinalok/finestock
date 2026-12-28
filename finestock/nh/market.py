"""NH 시세·호가·지수·투자자 조회. Nh 클래스가 상속해 쓴다."""
from datetime import datetime, timedelta

from loguru import logger

import finestock
from finestock.comm.support import unsupported


class NhMarket:
    # ------------------------------------------------------------------
    # 시세
    # ------------------------------------------------------------------
    # NH market_cd: KRX, NXT, UNT(통합)
    MARKET_CODES = {
        finestock.QuoteExchange.KRX: "KRX",
        finestock.QuoteExchange.NXT: "NXT",
        finestock.QuoteExchange.UNIFIED: "UNT",
    }

    def _resolve_market(self, market_cd, exchange, regular_close, method, supports_regular_close=False):
        """기존 market_cd 문자열(KRX/NXT/UNT, 호환용)과 exchange를 하나의 거래소로 정한다."""
        if market_cd is not None:
            if exchange is not None:
                raise ValueError("market_cd and exchange cannot both be specified")
            exchange = {code: ex for ex, code in self.MARKET_CODES.items()}.get(str(market_cd).upper())
            if exchange is None:
                raise ValueError("market_cd must be KRX, NXT or UNT")
        exchange = self._resolve_exchange(exchange, regular_close)
        if not supports_regular_close:
            self._reject_regular_close(regular_close, method)
        return exchange

    def get_price(self, code, market_cd=None, exchange=None, regular_close=False):
        """현재가. exchange 생략 시 통합(UNT).

        regular_close=True면 KRX로 조회하고 price/close를 응답의 정규장 종가(main_cls_prpr)로
        바꾼다. 정규장 종가가 아직 없으면(장중 등) None이다. open/high/low/volume은 KRX 조회
        값 그대로이며 장 마감 후 연장 시간 거래 포함 여부는 확인되지 않았다.
        main_cls_prpr가 정규장 종가임은 2026-10-20 삼성전자(211,500)를 Yahoo 일봉 종가와
        대조해 확인했고, 장중 값은 확인하지 못했다."""
        exchange = self._resolve_market(market_cd, exchange, regular_close, "get_price",
                                        supports_regular_close=True)
        input_0 = {"market_cd": self.MARKET_CODES[exchange], "iem_cd": code}
        res = self._post(self.PRICE, input_0)
        if res.get('rsp_cd') != self.RSP_OK:
            raise self._query_failure(res, "get_price")

        data = res.get('Output_0', {})
        today = datetime.now().strftime('%Y%m%d')
        price = float(data['stck_prpr'])
        if regular_close:
            price = float(data.get('main_cls_prpr') or 0)
            if price == 0:
                logger.error(f"[Nh.get_price] 정규장 종가가 아직 없습니다: {code}")
                return None
        return finestock.Price(today, code, price, float(data['stck_oprc']), float(data['stck_hgpr']),
                               float(data['stck_lwpr']), price, int(data['acml_vol']), int(data['acml_tr_pbmn']),
                               time=data.get('hoga_bsop_hour'), exchange=exchange)

    _DAILY_PAGE_ROWS = 900
    _DAILY_MAX_PAGES = 50

    def get_ohlcv(self, code, frdate="", todate="", market_cd=None, exchange=None, regular_close=False,
                  *, adjusted=None):
        exchange = self._resolve_market(market_cd, exchange, regular_close, "get_ohlcv")
        self._reject_adjusted(adjusted, "get_ohlcv")
        todate = todate or datetime.now().strftime('%Y%m%d')
        frdate = frdate or todate

        # NH의 기간별시세(period)는 연속조회 키가 없다. edate부터 과거로 array_cnt행을 받고, 가득 찼는데 frdate에
        # 닿지 않았으면 가장 오래된 날의 전날을 edate로 다시 조회한다. 수정주가는 edate와 관계없이 같은 기준이다
        # (2026-12-24 액면분할 종목 086520으로 확인).
        rows, edate = {}, todate
        for page in range(self._DAILY_MAX_PAGES):
            with self._history_page(page):
                res = self._post(self.CHART, {
                    "market_cd": self.MARKET_CODES[exchange],
                    "iem_cd": code,
                    "gubun": "1",  # 1:일 2:주 3:월 4:년
                    "edate": edate,
                    "array_cnt": str(self._DAILY_PAGE_ROWS),
                })
                if res.get('rsp_cd') != self.RSP_OK:
                    raise self._query_failure(res, "get_ohlcv")
            block = res.get('Output_1', [])
            rows.update((row['bsop_date'], row) for row in block)
            oldest = min((row['bsop_date'] for row in block), default=frdate)
            if len(block) < self._DAILY_PAGE_ROWS or oldest <= frdate:
                break
            if oldest > edate:
                raise finestock.FinestockIncompleteHistoryError(f"NH get_ohlcv: server ignored the end date {edate}")
            edate = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
        else:
            raise finestock.FinestockIncompleteHistoryError(
                f"NH get_ohlcv: more than {self._DAILY_MAX_PAGES} pages; refusing to truncate")

        ohlcvs = []
        for bsop_date in sorted(rows):
            if bsop_date < frdate or bsop_date > todate:
                continue
            row = rows[bsop_date]
            price = float(row['stck_prpr'])
            ohlcvs.append(finestock.Price(bsop_date, code, price, float(row['stck_oprc']), float(row['stck_hgpr']),
                                          float(row['stck_lwpr']), price, int(row['vol']), int(row['tr_pbmn']),
                                          exchange=exchange))
        return ohlcvs

    def get_ohlcv_min(self, code, todate="", exchgubun=None, cts_date="", cts_time="", tr_cont_key="",
                      exchange=None, regular_close=False, *, adjusted=None):
        # NH는 분봉 전용 TR이 없고 기간별시세(period)를 gubun=5(분)로 재사용한다.
        # cts_date/cts_time/tr_cont_key는 NH가 분봉 연속조회를 지원하지 않아 사용하지
        # 않는다 — 다른 브로커와의 인터페이스 호환을 위해서만 받아둔다.
        todate = todate or datetime.now().strftime('%Y%m%d')
        exchange = self._resolve_exchange(exchange, regular_close, exchgubun)
        self._reject_regular_close(regular_close, "get_ohlcv_min")
        self._reject_adjusted(adjusted, "get_ohlcv_min")
        market_cd = self.MARKET_CODES[exchange]
        today_cls_code = "1" if todate == datetime.now().strftime('%Y%m%d') else "0"

        input_0 = {
            "market_cd": market_cd,
            "iem_cd": code,
            "gubun": "5",  # 5:분
            "xtick": "1",  # 1분봉
            "edate": todate,
            "array_cnt": "900",
            "today_cls_code": today_cls_code,
        }
        res = self._post(self.CHART, input_0)
        if res.get('rsp_cd') != self.RSP_OK:
            raise self._query_failure(res, "get_ohlcv_min")

        ohlcvs = []
        for row in res.get('Output_1', []):
            if row['bsop_date'] != todate:  # edate 하루 앞에 직전 영업일(900건 한도)까지 붙어 온다
                continue
            price = float(row['stck_prpr'])
            ohlcvs.append(finestock.Price(row['bsop_date'], code, price, float(row['stck_oprc']), float(row['stck_hgpr']),
                                          float(row['stck_lwpr']), price, int(row['vol']), int(row['tr_pbmn']),
                                          row.get('bsop_time'), exchange=exchange))
        # 서버는 최신 봉부터 내려주고 봉 종료 시각으로 표기한다(첫 봉 08:01). 시작 시각 표기·오름차순으로 맞춘다.
        return self._normalize_minute_bars(ohlcvs, exchange, end_labeled=True)

    @unsupported
    def get_index(self, code, frdate="", todate=""):
        raise NotImplementedError("Nh.get_index is not supported; NH PLUG offers no domestic index quote API")

    @unsupported
    def get_index_min(self, code, todate="", cts_date=" ", cts_time="", tr_cont_key=""):
        raise NotImplementedError("Nh.get_index_min is not supported; NH PLUG offers no domestic index quote API")

    _INVESTOR_MAX_ROWS = 999  # 주식현재가 투자자 1회 최대 건수(array_cnt 3자리)

    def get_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """종목별 투자자 순매수 일별 목록 (주식현재가 투자자, KRX 기준). 날짜 오름차순 정렬.

        NH는 수량(주)만 제공하므로 금액은 None이다. 외국인은 등록 외국인이다. frdate를 생략하면 최근 약 30거래일이다.
        오늘부터 거슬러 최대 999거래일까지만 조회되며, 그보다 오래된 시작일은 FinestockIncompleteHistoryError다.
        """
        code = str(code).strip()
        start, end = self._investor_range(frdate, todate)
        today = datetime.now(self._KST).date()
        count = min((today - start).days + 1, self._INVESTOR_MAX_ROWS)
        response, res = self._post_response(self.INVESTOR, {
            "iem_cd": code, "market_cd": "KRX", "array_cnt": str(max(count, 1))})
        no_data = isinstance(res, dict) and res.get("rsp_cd") == "00100"  # 조회할 정보가 없습니다(없는 종목)
        if response.status_code != 200 or not isinstance(res, dict) or (res.get("rsp_cd") != self.RSP_OK and not no_data):
            raise self._query_failure(res, "get_investor")
        rows = [] if no_data else res.get("Output_0")
        if not isinstance(rows, list):
            raise finestock.FinestockAPIError("NH get_investor response has no list")
        days = {}
        for row in rows:
            workday = self._parse_date(str(row.get("bsop_date1") or "").strip(), "NH investor date")
            # frgn_ntby_qty는 집계 기준이 다른 값이라 쓰지 않는다. invest가 등록 외국인 순매수로 LS·DB와 일치한다.
            days[workday] = [int(self._pnl_number(row, key, label="NH investor")) for key in ("invest", "gigwan", "person")]
        if len(rows) >= self._INVESTOR_MAX_ROWS and min(days) > start:
            raise finestock.FinestockIncompleteHistoryError(
                f"NH get_investor only reaches back to {min(days)}; requested {start}")
        days = {day: values for day, values in days.items() if start <= day <= end}
        return self._merge_investor_days(code, dict.fromkeys(days, (None, None, None)), days)

    @unsupported
    def get_index_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        raise NotImplementedError("Nh.get_index_investor is not supported; NH PLUG offers no industry investor API")

    def get_orderbook(self, code, market_cd="UNT", *, exchange=None):
        if exchange is not None:
            market_cd = {finestock.QuoteExchange.KRX: "KRX", finestock.QuoteExchange.NXT: "NXT", finestock.QuoteExchange.UNIFIED: "UNT"}.get(exchange, "UNT")
        # NH는 호가 전용 TR이 없고 주식현재가시세(currentPrice) 응답에 10단계 호가가 포함된다.
        input_0 = {"market_cd": market_cd, "iem_cd": code}
        res = self._post(self.PRICE, input_0)
        if res.get('rsp_cd') != self.RSP_OK:
            raise self._query_failure(res, "get_orderbook")

        data = res.get('Output_0', {})
        sells = [finestock.Hoga(int(data[f'askp{i}']), int(data[f'askp_rsqn{i}'])) for i in range(1, 11)]
        buys = [finestock.Hoga(int(data[f'bidp{i}']), int(data[f'bidp_rsqn{i}'])) for i in range(1, 11)]
        total_buy = int(data['total_bidp_rsqn'])
        total_sell = int(data['total_askp_rsqn'])
        return finestock.OrderBook(code, total_buy, total_sell, buys, sells, exchange=exchange)
