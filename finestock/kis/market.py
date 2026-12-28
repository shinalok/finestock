"""KIS 시세·호가·지수·투자자 조회. Kis 클래스가 상속해 쓴다."""
import dataclasses
from datetime import datetime, timedelta, timezone

from loguru import logger

import finestock
from finestock.comm.index_minute import merge_closing_bars


class KisMarket:
    KIS_MARKET_CODES = {
        finestock.QuoteExchange.KRX: "J",
        finestock.QuoteExchange.NXT: "NX",
        finestock.QuoteExchange.UNIFIED: "UN",
    }

    def get_price(self, code, exchange=None, regular_close=False):
        """현재가. exchange 생략 시 통합(UN). KIS의 현재가·시가·고가·저가는 20:00까지의 거래소
        기준이라 KRX(J)로 조회해도 마감 후 stck_prpr가 정규장 종가와 다르다(2026-10-16 삼성전자:
        J 217,000 vs 정규장 215,500). 같은 날의 정규장 종가를 주는 필드는 확인하지 못해
        regular_close=True는 NotImplementedError다. 다음 거래일부터는 stck_sdpr(기준가)가 전일
        정규장 종가다(2026-10-19 확인)."""
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_price")
        header = self.headers.copy()
        header["tr_id"] = "FHKST01010100"
        param = {"FID_COND_MRKT_DIV_CODE": self.KIS_MARKET_CODES[exchange], "FID_INPUT_ISCD": code}
        res = self._throttled_request("GET", f"{self.DOMAIN}/{self.PRICE}",
                                      headers=header, params=param, log_tag="Kis.get_price")
        if res.get("rt_cd") != "0":
            raise self._query_failure(res, "get_price")
        data = res["output"]
        today = datetime.now().strftime('%Y%m%d')
        return finestock.Price.from_values(
            today, code, data["stck_prpr"], data["stck_oprc"], data["stck_hgpr"],
            data["stck_lwpr"], data["stck_prpr"], data["acml_vol"],
            data["acml_tr_pbmn"], exchange=exchange)

    _MULTI_PRICE_BATCH_SIZE = 30  # FHKST11300006 1회 최대 30종목

    def get_prices(self, codes, exchange=None, regular_close=False):
        """멀티 현재가(FHKST11300006 관심종목 시세조회). 1회 최대 30종목씩 분할 호출한다.

        exchange 생략 시 통합(UN). KRX(J)/NXT(NX)/통합(UN)을 지원하며, 정규장 종가 전용
        필드는 없으므로 regular_close=True는 NotImplementedError다.
        응답에 기준일자 필드가 없어 workday는 호출 시점의 오늘 날짜(YYYYMMDD)를 기록한다.
        """
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_prices")
        market_code = self.KIS_MARKET_CODES[exchange]
        return self._collect_prices_in_chunks(
            codes,
            self._MULTI_PRICE_BATCH_SIZE,
            lambda chunk: self._fetch_multi_price_chunk(chunk, exchange, market_code),
            interval=0.0,  # _throttled_request가 _MIN_REQUEST_INTERVAL을 관리한다
        )

    def _fetch_multi_price_chunk(self, codes, exchange, market_code):
        header = self.headers.copy()
        header["tr_id"] = "FHKST11300006"
        param = {}
        for idx, code in enumerate(codes, start=1):
            param[f"FID_COND_MRKT_DIV_CODE_{idx}"] = market_code
            param[f"FID_INPUT_ISCD_{idx}"] = code
        res = self._throttled_request(
            "GET", f"{self.DOMAIN}/{self.MULTI_PRICE}",
            headers=header, params=param, log_tag="Kis.get_prices",
        )
        if str(res.get("rt_cd")) != "0":
            raise self._query_failure(res, "get_prices")
        today = datetime.now().strftime("%Y%m%d")
        return [
            finestock.Price.from_values(
                today,
                str(row["inter_shrn_iscd"]).strip(),
                row["inter2_prpr"],
                row["inter2_oprc"],
                row["inter2_hgpr"],
                row["inter2_lwpr"],
                row["inter2_prpr"],
                row["acml_vol"],
                row["acml_tr_pbmn"],
                exchange=exchange,
            )
            for row in self._price_rows(res.get("output"), "inter_shrn_iscd")
        ]

    def get_ohlcv(self, code, frdate=None, todate=None, exchange=None, regular_close=False, *, adjusted=None):
        """일봉(FHKST03010100). exchange 생략 시 통합(UN). regular_close=True면 KRX(J)로 조회한다.
        KRX(J) 일봉은 정규장 기준으로 반환되고(2026-10-16 삼성전자 종가 215,500 = 다음 거래일
        기준가 stck_sdpr), NXT·통합(NX/UN)은 20:00까지의 기준이다(같은 날 UN 종가 217,000).
        당일 행은 장중에는 확정 값이 아니다.
        adjusted=False면 원주가(fid_org_adj_prc=1), True·None(기본)이면 수정주가(0)다."""
        exchange = self._resolve_exchange(exchange, regular_close)
        # 기본값을 datetime.now()로 즉시 평가해 함수 시그니처에 박아두면 모듈을
        # import한 시점의 날짜로 영구히 고정되어버린다(파이썬 기본 인자는 함수
        # 정의 시 단 한 번만 평가됨). 그래서 None을 받아 호출마다 평가한다.
        frdate = frdate or datetime.now().strftime('%Y%m%d')
        todate = todate or datetime.now().strftime('%Y%m%d')
        header = self.headers.copy()
        header["tr_id"] = "FHKST03010100"
        param = {
            "fid_cond_mrkt_div_code": self.KIS_MARKET_CODES[exchange],
            "fid_input_iscd": code,
            "fid_period_div_code": "D", #D:일봉, W:주봉, M:월봉, Y:년봉,
            "fid_org_adj_prc": "1" if adjusted is False else "0" #0:수정주가, 1: 원주가
        }
        rows = self._daily_rows(self.CHART, header, param, frdate, todate, 100, "get_ohlcv")
        return [finestock.Price.from_values(
            row["stck_bsop_date"], code, row["stck_clpr"], row["stck_oprc"], row["stck_hgpr"], row["stck_lwpr"],
            row["stck_clpr"], row["acml_vol"], row["acml_tr_pbmn"], exchange=exchange) for row in rows]

    _DAILY_MAX_PAGES = 200

    def _daily_rows(self, path, header, param, frdate, todate, page_rows, method):
        """기간별 일봉 TR을 frdate까지 이어 받아 날짜 오름차순 행 목록으로 돌려준다.

        서버는 한 번에 최근 page_rows행만 주고 잘렸다는 표시를 하지 않는다(2026-12-24 실서버: 주식 100행, 지수 50행).
        그래서 가득 찬 응답이면 가장 오래된 날의 전날을 종료일로 다시 조회한다. 수정주가는 종료일과 관계없이 같은
        기준이라 이어 붙여도 된다(액면분할 종목 086520으로 확인).
        """
        rows, end = {}, todate
        for page in range(self._DAILY_MAX_PAGES):
            with self._history_page(page):
                res = self._throttled_request(
                    "GET", f"{self.DOMAIN}/{path}", headers=header, log_tag=f"Kis.{method}",
                    params=dict(param, fid_input_date_1=frdate, fid_input_date_2=end))
                # rt_cd != "0"인 원인은 다양하다(레이트리밋 EGW00201, 잘못된 종목코드, 토큰 만료 등).
                # 빈 리스트로 바꾸면 "데이터가 없다"와 "조회가 실패했다"를 구분할 수 없으므로 예외로 알린다.
                if res.get("rt_cd") != "0":
                    raise self._query_failure(res, method)
            block = res["output2"]
            rows.update((row["stck_bsop_date"], row) for row in block)
            oldest = min((row["stck_bsop_date"] for row in block), default=frdate)
            if len(block) < page_rows or oldest <= frdate:
                return [rows[day] for day in sorted(rows)]
            if oldest > end:
                raise finestock.FinestockIncompleteHistoryError(f"KIS {method}: server ignored the end date {end}")
            end = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
        raise finestock.FinestockIncompleteHistoryError(
            f"KIS {method}: more than {self._DAILY_MAX_PAGES} pages; refusing to truncate")

    _HOLIDAY_AUTH_CODES = (finestock.ErrorCode.AUTH_FAILED, finestock.ErrorCode.TOKEN_INVALID,
                           finestock.ErrorCode.TOKEN_EXPIRED)

    @staticmethod
    def _holiday_flag(value):
        if value not in ("Y", "N"):
            raise finestock.FinestockAPIError("Invalid KIS holiday calendar flag")
        return value == "Y"

    def get_holidays(self, first, last):
        """국내휴장일조회(CTCA0903R, 실전 전용)로 first~last(양 끝 포함)의 날짜별 개장일/영업일/거래일/
        결제일 여부를 날짜 오름차순으로 반환한다. 한 번에 약 24일씩 오므로 마지막 bass_dt 다음 날을
        BASS_DT로 다시 호출해 이어받는다(요청자 실측으로 확인된 방식). 개장 여부는 is_open만 신뢰한다
        (일요일에 is_trading_day=True, is_open=False가 관찰됨).

        KIS는 약 6개월 앞까지만 달력을 주므로 last가 그보다 멀면 제공되는 날짜까지만 반환한다.
        첫 페이지가 비면 "휴장 없음"과 구분하기 위해 예외다. 실패 응답은 원본 본문을 싣지 않은
        FinestockAPIError(인증 오류는 FinestockAuthError)다. 모의투자(KisV)는 미지원이다."""
        first = self._parse_date(first, "first")
        last = self._parse_date(last, "last")
        if first > last:
            raise ValueError("first must not be after last")
        rows = {}
        cursor = first
        while cursor <= last:
            header = self.headers.copy()
            header["tr_id"] = "CTCA0903R"
            header["custtype"] = "P"
            param = {"BASS_DT": cursor.strftime("%Y%m%d"), "CTX_AREA_NK": "", "CTX_AREA_FK": ""}
            res = self._throttled_request("GET", f"{self.DOMAIN}/{self.HOLIDAY}",
                                          headers=header, params=param, log_tag="Kis.get_holidays")
            if not isinstance(res, dict) or res.get("rt_cd") != "0":
                error = finestock.ErrorResponse.from_response(
                    self.api_type, res, http_status=self.last_status_code)
                logger.error(f"[Kis.get_holidays] 휴장일 조회 실패: {error.code.value} "
                             f"[{error.broker_code}]")
                exc_type = (finestock.FinestockAuthError if error.code in self._HOLIDAY_AUTH_CODES
                            else finestock.FinestockAPIError)
                raise exc_type(f"KIS holiday calendar request failed ({error.code.value})",
                               status_code=self.last_status_code, error=error)
            output = res.get("output")
            if not isinstance(output, list) or not output:
                if rows:
                    break  # 달력 제공 범위(약 6개월 앞)를 넘은 것
                raise finestock.FinestockAPIError("KIS holiday calendar returned no rows")
            page_last = None
            for item in output:
                try:
                    day = datetime.strptime(item["bass_dt"], "%Y%m%d").date()
                    info = finestock.HolidayInfo(
                        day, str(item["wday_dvsn_cd"]), self._holiday_flag(item["bzdy_yn"]),
                        self._holiday_flag(item["tr_day_yn"]), self._holiday_flag(item["opnd_yn"]),
                        self._holiday_flag(item["sttl_day_yn"]))
                except (KeyError, TypeError, ValueError) as exc:
                    raise finestock.FinestockAPIError("Invalid KIS holiday calendar row") from exc
                page_last = day if page_last is None else max(page_last, day)
                if first <= day <= last:
                    rows[day] = info
            if page_last < cursor:
                raise finestock.FinestockAPIError("KIS holiday calendar pagination did not advance")
            cursor = page_last + timedelta(days=1)
        return [rows[day] for day in sorted(rows)]

    def get_ohlcv_min(self, code, todate="", exchgubun=None, cts_date="", cts_time="", tr_cont_key="",
                      exchange=None, regular_close=False, *, pw_data_incu_yn="N", fake_tick_incu_yn="",
                      adjusted=None):
        """하루치 분봉을 연속조회하여 중복 제거 후 시간 오름차순으로 반환한다.

        시각 생략 시 235959부터 조회하며 cts_time 지정 시 해당 시각까지 조회한다.
        오늘은 현재까지 제공되는 봉만 반환한다. 중간 실패/반복 응답은 예외다.
        volume_amt는 API의 누적 거래대금이다.
        """
        exchange = self._resolve_exchange(exchange, regular_close, exchgubun)
        self._reject_regular_close(regular_close, "get_ohlcv_min")
        self._reject_adjusted(adjusted, "get_ohlcv_min")
        market_code = self.KIS_MARKET_CODES[exchange]
        query_date = cts_date or todate or datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
        cursor = cts_time or "235959"
        collected = {}
        # 하루 최대 1440개 분봉과 종료 확인 요청.
        for _ in range(1441):
            page = self._get_ohlcv_min_page(
                code, query_date, market_code, cts_time=cursor, tr_cont_key=tr_cont_key,
                pw_data_incu_yn=pw_data_incu_yn, fake_tick_incu_yn=fake_tick_incu_yn,
                _raise_on_failure=bool(collected), exchange=exchange)
            if not page:
                break
            try:
                for price in page:
                    if (len(price.workday) != 8 or not price.workday.isascii()
                            or not price.workday.isdigit() or not isinstance(price.time, str)
                            or len(price.time) != 6 or not price.time.isascii() or not price.time.isdigit()):
                        raise ValueError("Invalid candle date/time")
                    datetime.strptime(price.workday + price.time, "%Y%m%d%H%M%S")
            except (TypeError, ValueError) as exc:
                raise finestock.FinestockAPIError("Invalid KIS minute chart timestamp") from exc
            matching = [p for p in page if p.workday == query_date and p.time <= cursor]
            for price in matching:
                collected.setdefault(price.time, price)
            if any(p.workday < query_date for p in page):
                break
            if not matching:
                # 하루의 첫 봉(예: 08:00)보다 앞선 시각을 요청하면 서버가 빈 응답이 아니라 첫 봉
                # 1개를 되풀이한다(2026-10-26 실측). 이미 받은 가장 이른 봉뿐이면 하루 시작에
                # 도달한 것이고, 그 밖의 반복 응답은 부분 데이터를 막기 위해 예외로 둔다.
                same_day_times = {p.time for p in page if p.workday == query_date}
                if collected and same_day_times and same_day_times <= {min(collected)}:
                    break
                raise finestock.FinestockAPIError("KIS minute chart pagination did not advance")
            earliest = min(p.time for p in matching)
            if earliest == "000000":
                break
            cursor = (datetime.strptime(earliest, "%H%M%S") - timedelta(seconds=1)).strftime("%H%M%S")
        else:
            raise finestock.FinestockAPIError("KIS minute chart pagination exceeded one day")
        if not collected and exchange == finestock.QuoteExchange.UNIFIED and not (cts_date or cts_time):
            # NXT에서 거래되지 않는 종목(ETF 등)은 통합(UN) 분봉만 비어 온다. 일봉·현재가는 통합으로도 온다
            # (2026-12-24 실서버 233740). 이런 종목의 통합 시세는 KRX 시세와 같으므로 KRX로 다시 조회한다.
            bars = self.get_ohlcv_min(code, query_date, exchange=finestock.QuoteExchange.KRX,
                                      pw_data_incu_yn=pw_data_incu_yn, fake_tick_incu_yn=fake_tick_incu_yn)
            if bars:
                logger.warning(f"[Kis.get_ohlcv_min] {code} {query_date}: 통합 분봉이 비어 KRX 분봉으로 대신합니다")
            return [dataclasses.replace(bar, exchange=exchange) for bar in bars]
        return self._normalize_minute_bars([collected[key] for key in sorted(collected)], exchange)

    def _get_ohlcv_min_page(self, code, todate="", exchgubun="K", cts_date="", cts_time="", tr_cont_key="",
                      *, pw_data_incu_yn="N", fake_tick_incu_yn="", _raise_on_failure=False,
                      exchange=None):
        """주식일별분봉조회(FHKST03010230), 한 요청의 최대 120건을 반환한다.

        todate는 YYYYMMDD(기본 한국 날짜), cts_time은 조회 기준 HHMMSS
        (기본 235959). cts_date가 있으면 todate 대신 사용한다.
        exchgubun은 K/J(KRX), NX(NXT), UN(통합). LS식 tr_cont_key는
        지원하지 않는다. 자동 연속조회 없이 서버의 반환 순서를 유지한다.
        volume은 cntg_vol, volume_amt는 분봉별 금액이 아닌 acml_tr_pbmn이다.
        KisV는 같은 구현을 상속하지만 모의 서버 지원 여부는 검증하지 않았다.
        """
        if tr_cont_key:
            raise ValueError("KIS minute charts use cts_date/cts_time, not tr_cont_key")
        markets = {"K": "J", "J": "J", "NX": "NX", "UN": "UN"}
        if exchgubun not in markets:
            raise ValueError("exchgubun must be K, J, NX or UN")
        if pw_data_incu_yn not in ("Y", "N") or fake_tick_incu_yn not in ("", "Y", "N"):
            raise ValueError("Invalid past-data or fake-tick inclusion flag")
        query_date = cts_date or todate or datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d")
        query_time = cts_time or "235959"
        for value, fmt, length in ((query_date, "%Y%m%d", 8), (query_time, "%H%M%S", 6)):
            if not isinstance(value, str) or len(value) != length or not value.isascii() or not value.isdigit():
                raise ValueError("KIS minute chart date/time must be YYYYMMDD/HHMMSS")
            datetime.strptime(value, fmt)

        header = self.headers.copy()
        header.update({"tr_id": "FHKST03010230", "custtype": "P"})
        params = {
            "FID_COND_MRKT_DIV_CODE": markets[exchgubun],
            "FID_INPUT_ISCD": code,
            "FID_INPUT_HOUR_1": query_time,
            "FID_INPUT_DATE_1": query_date,
            "FID_PW_DATA_INCU_YN": pw_data_incu_yn,
            "FID_FAKE_TICK_INCU_YN": fake_tick_incu_yn,
        }
        res = self._throttled_request(
            "GET", f"{self.DOMAIN}/{self.CHART_MIN}", headers=header,
            params=params, log_tag="Kis.get_ohlcv_min")
        if res.get("rt_cd") != "0":
            if _raise_on_failure:  # 앞 페이지를 받은 뒤의 실패: 잘린 결과를 돌려주지 않는다
                logger.error("[Kis.get_ohlcv_min] 분봉 조회 실패: {}", self._redact(res))
                raise finestock.FinestockAPIError("KIS minute chart pagination failed; incomplete data discarded")
            raise self._query_failure(res, "get_ohlcv_min")
        try:
            rows = res["output2"]
            if not isinstance(rows, list):
                raise TypeError("output2 must be a list")
            return [
                finestock.Price.from_values(
                    row["stck_bsop_date"], code, row["stck_prpr"], row["stck_oprc"],
                    row["stck_hgpr"], row["stck_lwpr"], row["stck_prpr"],
                    row["cntg_vol"], row["acml_tr_pbmn"], time=row["stck_cntg_hour"],
                    exchange=exchange)
                for row in rows
            ]
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise finestock.FinestockAPIError("Invalid KIS minute chart response") from exc

    def get_index(self, code, frdate=None, todate=None):
        # get_ohlcv와 동일한 이유로 None을 받아 호출마다 오늘 날짜를 평가한다.
        # 장중 당일(todate) 조회 시 마지막 행의 close는 당일 실시간 현재가다.
        # 직전 행의 close를 참조하면 전일 종가 및 등락률을 산출할 수 있다.
        frdate = frdate or datetime.now().strftime('%Y%m%d')
        todate = todate or datetime.now().strftime('%Y%m%d')
        resolved_code = self._resolve_index_code(code)
        header = self.headers.copy()
        header["tr_id"] = "FHKUP03500100"
        param = {
            "fid_cond_mrkt_div_code": "U",
            "fid_input_iscd": resolved_code,
            "fid_period_div_code": "D", #D:일봉, W:주봉, M:월봉, Y:년봉,
            "fid_org_adj_prc": "0" #0:수정주가, 1: 원주가
        }
        rows = self._daily_rows(self.INDEX, header, param, frdate, todate, 50, "get_index")
        return [finestock.Price.from_values(
            row["stck_bsop_date"], str(code).strip(), row["bstp_nmix_prpr"], row["bstp_nmix_oprc"],
            row["bstp_nmix_hgpr"], row["bstp_nmix_lwpr"], row["bstp_nmix_prpr"], row["acml_vol"],
            row["acml_tr_pbmn"]) for row in rows]

    def _investor_windows(self, path, header, param, date_keys, frdate, output_keys, method):
        """투자자 일별 TR의 행을 frdate까지 모두 받아 이어 붙인다.

        서버는 기준일부터 종목별 30일, 지수 300일까지만 주고 다음 페이지가 있다는 표시(tr_cont)도 하지 않는다
        (2026-12-23 운영). 그래서 기준일을 받은 가장 오래된 날의 전날로 옮겨 시작일에 닿을 때까지 다시 조회한다.
        """
        def rows_of(res):
            output = res.get(output_keys[0]) if output_keys[0] in res else res.get(output_keys[1])
            if not isinstance(output, list):
                raise finestock.FinestockAPIError(
                    f"KIS {method} response '{output_keys[0]}' is not a list: {type(output)}")
            return output

        def oldest_day(rows):
            days = (str(row.get("stck_bsop_date") or "").strip() for row in rows if isinstance(row, dict))
            return min((day for day in days if day and day != "00000000"), default=None)

        def reached(res):
            day = oldest_day(rows_of(res))
            return not frdate or day is None or day <= frdate

        param, result, previous = dict(param), [], None
        for window in range(self._MAX_PAGES):
            with self._history_page(window):
                pages = self._fetch_pages(f"{self.DOMAIN}/{path}", header, param, f"Kis.{method}", stop_fn=reached)
                if pages[0].get("rt_cd") != "0":
                    raise self._query_failure(pages[0], method)
                rows = [row for page in pages for row in rows_of(page)]
            result.extend(rows)
            day = oldest_day(rows)
            if not frdate or day is None or day <= frdate:
                return result
            if previous is not None and day >= previous:
                raise finestock.FinestockIncompleteHistoryError(f"KIS {method}: older data did not advance")
            previous = day
            before = (self._parse_date(day, "KIS investor date") - timedelta(days=1)).strftime("%Y%m%d")
            param.update(dict.fromkeys(date_keys, before))
        raise finestock.FinestockIncompleteHistoryError(
            f"KIS {method}: more than {self._MAX_PAGES} requests; refusing to truncate")

    def get_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """종목별 투자자 순매수 일별 목록 (FHPTJ04160001).

        frdate~todate 범위의 데이터를 날짜 오름차순으로 반환한다.
        KIS 원본의 백만원 단위를 원(KRW)으로 환산(* 1,000,000)하며, 수량은 주(int) 단위다.
        순매수 = 매수 - 매도(양수 순매수, 음수 순매도).
        응답 필드 누락이나 형식 불일치는 FinestockAPIError를 낸다.
        30거래일을 넘는 기간은 시작일까지 나눠 조회하며, 중간 실패 시 잘린 결과를 돌려주지 않고 예외를 낸다.
        frdate를 생략하면 todate까지 최근 30거래일이다.
        """
        todate = todate or datetime.now().strftime("%Y%m%d")
        frdate = frdate or ""
        header = self.headers.copy()
        header["tr_id"] = "FHPTJ04160001"
        header["custtype"] = "P"
        param = {
            "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": str(code).strip(),
            "FID_INPUT_DATE_1": todate,
            "FID_ORG_ADJ_PRC": "",
            "FID_ETC_CLS_CODE": "",
        }

        all_output = self._investor_windows(self.INVESTOR, header, param, ("FID_INPUT_DATE_1",), frdate,
                                            ("output2", "output"), "get_investor")

        rows = []
        for item in all_output:
            if not isinstance(item, dict):
                continue
            date_raw = str(item.get("stck_bsop_date") or "").strip()
            if not date_raw or date_raw == "00000000":
                continue
            if frdate and date_raw < frdate:
                continue
            if todate and date_raw > todate:
                continue

            try:
                prsn_amt = int(item["prsn_ntby_tr_pbmn"]) * 1000000
                frgn_amt = int(item["frgn_ntby_tr_pbmn"]) * 1000000
                orgn_amt = int(item["orgn_ntby_tr_pbmn"]) * 1000000
            except (KeyError, ValueError, TypeError) as exc:
                raise finestock.FinestockAPIError(f"KIS get_investor invalid row: {item}") from exc

            def _opt_amt(k):
                v = item.get(k)
                if v is None or v == "":
                    return None
                try:
                    return int(v) * 1000000
                except (ValueError, TypeError):
                    return None

            def _opt_qty(k):
                v = item.get(k)
                if v is None or v == "":
                    return None
                try:
                    return int(v)
                except (ValueError, TypeError):
                    return None

            rows.append(finestock.InvestorFlow(
                workday=date_raw,
                code=str(code).strip(),
                foreign_net_amt=frgn_amt,
                institution_net_amt=orgn_amt,
                individual_net_amt=prsn_amt,
                foreign_net_qty=_opt_qty("frgn_ntby_qty"),
                institution_net_qty=_opt_qty("orgn_ntby_qty"),
                individual_net_qty=_opt_qty("prsn_ntby_qty"),
                foreign_buy_amt=_opt_amt("frgn_shnu_tr_pbmn"),
                foreign_sell_amt=_opt_amt("frgn_seln_tr_pbmn"),
                institution_buy_amt=_opt_amt("orgn_shnu_tr_pbmn"),
                institution_sell_amt=_opt_amt("orgn_seln_tr_pbmn"),
                individual_buy_amt=_opt_amt("prsn_shnu_tr_pbmn"),
                individual_sell_amt=_opt_amt("prsn_seln_tr_pbmn"),
                foreign_buy_qty=_opt_qty("frgn_shnu_vol"),
                foreign_sell_qty=_opt_qty("frgn_seln_vol"),
                institution_buy_qty=_opt_qty("orgn_shnu_vol"),
                institution_sell_qty=_opt_qty("orgn_seln_vol"),
                individual_buy_qty=_opt_qty("prsn_shnu_vol"),
                individual_sell_qty=_opt_qty("prsn_seln_vol"),
            ))

        return sorted(rows, key=lambda r: r.workday)

    def get_index_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """시장·업종별 투자자 순매수 일별 목록 (FHPTJ04040000).

        code는 코스피('0001'/'KOSPI'), 코스닥('1001'/'2001'/'KOSDAQ') 등 KIS 업종코드 또는 지수 이름이다.
        투자자 조회에서 '2001'은 기존 코스닥 별칭이다. 코스피 200은 'KOSPI200'으로 지정한다.
        KIS 원본의 백만원 단위를 원(KRW)으로 환산(* 1,000,000)하며, 수량은 원본이 천주 단위라 주로 환산(* 1,000)한다.
        날짜 오름차순으로 반환하며, 한 번에 받는 300거래일을 넘는 기간은 시작일까지 나눠 조회한다.
        """
        orig_code = str(code).strip()
        resolved_code = "1001" if orig_code == "2001" else self._INDEX_CODES.get(orig_code.upper(), orig_code)
        todate = todate or datetime.now().strftime("%Y%m%d")
        frdate = frdate or ""

        header = self.headers.copy()
        header["tr_id"] = "FHPTJ04040000"
        header["custtype"] = "P"
        iscd_1 = "KSQ" if resolved_code in ("1001", "3003") or "KSQ" in orig_code.upper() else "KSP"
        iscd_2 = resolved_code

        param = {
            "FID_COND_MRKT_DIV_CODE": "U",
            "FID_INPUT_ISCD": resolved_code,
            "FID_INPUT_DATE_1": todate,
            "FID_INPUT_ISCD_1": iscd_1,
            "FID_INPUT_DATE_2": todate,
            "FID_INPUT_ISCD_2": iscd_2,
        }

        all_output = self._investor_windows(self.INDEX_INVESTOR, header, param, ("FID_INPUT_DATE_1", "FID_INPUT_DATE_2"),
                                            frdate, ("output", "output2"), "get_index_investor")

        rows = []
        for item in all_output:
            if not isinstance(item, dict):
                continue
            date_raw = str(item.get("stck_bsop_date") or "").strip()
            if not date_raw or date_raw == "00000000":
                continue
            if frdate and date_raw < frdate:
                continue
            if todate and date_raw > todate:
                continue

            try:
                prsn_amt = int(item["prsn_ntby_tr_pbmn"]) * 1000000
                frgn_amt = int(item["frgn_ntby_tr_pbmn"]) * 1000000
                orgn_amt = int(item["orgn_ntby_tr_pbmn"]) * 1000000
            except (KeyError, ValueError, TypeError) as exc:
                raise finestock.FinestockAPIError(f"KIS get_index_investor invalid row: {item}") from exc

            def _opt_amt(k):
                v = item.get(k)
                if v is None or v == "":
                    return None
                try:
                    return int(v) * 1000000
                except (ValueError, TypeError):
                    return None

            def _opt_qty(k):
                v = item.get(k)
                if v is None or v == "":
                    return None
                try:
                    return int(v) * 1000  # 지수 투자자 수량은 천주 단위다(종목별 조회는 1주 단위)
                except (ValueError, TypeError):
                    return None

            rows.append(finestock.InvestorFlow(
                workday=date_raw,
                code=orig_code,
                foreign_net_amt=frgn_amt,
                institution_net_amt=orgn_amt,
                individual_net_amt=prsn_amt,
                foreign_net_qty=_opt_qty("frgn_ntby_qty"),
                institution_net_qty=_opt_qty("orgn_ntby_qty"),
                individual_net_qty=_opt_qty("prsn_ntby_qty"),
                foreign_buy_amt=_opt_amt("frgn_shnu_tr_pbmn"),
                foreign_sell_amt=_opt_amt("frgn_seln_tr_pbmn"),
                institution_buy_amt=_opt_amt("orgn_shnu_tr_pbmn"),
                institution_sell_amt=_opt_amt("orgn_seln_tr_pbmn"),
                individual_buy_amt=_opt_amt("prsn_shnu_tr_pbmn"),
                individual_sell_amt=_opt_amt("prsn_seln_tr_pbmn"),
                foreign_buy_qty=_opt_qty("frgn_shnu_vol"),
                foreign_sell_qty=_opt_qty("frgn_seln_vol"),
                institution_buy_qty=_opt_qty("orgn_shnu_vol"),
                institution_sell_qty=_opt_qty("orgn_seln_vol"),
                individual_buy_qty=_opt_qty("prsn_shnu_vol"),
                individual_sell_qty=_opt_qty("prsn_seln_vol"),
            ))

        return sorted(rows, key=lambda r: r.workday)

    _INDEX_MIN_FULL_PAGE = 100  # 2026-12-24 실서버: 102행(마감 표시 2행 포함)

    def _join_index_rows(self, key, rows):
        """받은 행 앞에, 이 객체가 앞서 받아 둔 같은 날의 행을 이어 붙여 돌려주고 기억한다.

        잘릴 수 있는 것은 응답에서 가장 오래된 날뿐이다. 앞서 받은 마지막 봉이 새 응답에도 있을 때만(겹칠 때만) 잇는다.
        겹치지 않으면 그사이 봉이 빠졌다는 뜻이라 새 응답만 쓴다. 겹치는 구간은 새 값을 쓴다(진행 중이던 봉 때문에).
        """
        if not rows:
            return rows
        oldest = min(row["stck_bsop_date"] for row in rows)
        times = [row["stck_cntg_hour"] for row in rows
                 if row["stck_bsop_date"] == oldest and row["stck_cntg_hour"] < "240000"]  # 888888·999999는 마감 데이터
        kept = [row for row in self._index_min_rows.get(key, ())
                if row["stck_bsop_date"] == oldest and row["stck_cntg_hour"] < "240000"]
        joined = list(rows)
        if times and kept and max(row["stck_cntg_hour"] for row in kept) >= min(times):
            joined += [row for row in kept if row["stck_cntg_hour"] < min(times)]
        self._index_min_rows[key] = joined
        return joined

    def get_index_min(self, code, todate="", cts_date=" ", cts_time="", tr_cont_key="",
                      *, interval=60, include_past=True, exclude_after_hours=False, allow_partial=False):
        """업종 분봉(FHKUP03500200)을 한 번 조회하여 Price 목록으로 반환한다.

        code는 KOSPI 같은 지수 이름 또는 KIS 업종코드(예: '0001'), interval은 초 단위(60: 1분,
        600: 10분, 3600: 1시간). include_past=False면 당일만 요청한다.
        todate(YYYYMMDD)는 응답에서 해당 날짜만 선택하는 필터다. API는
        날짜 지정 조회를 지원하지 않아 응답 범위 밖의 과거 날짜는 조회할 수 없다.
        서버는 끝에서부터 102행(마감 데이터 포함)만 주고 이어받기도 되지 않는다. 그래서 todate를 지정했는데 그날의
        앞부분이 빠졌으면 이 객체가 앞서 받아 둔 봉을 이어 붙인다. 10:40 전에 처음 부르고 그 뒤 100분 안에 한 번씩
        부르면 당일 1분봉 전체를 얻는다. 이어지지 않으면 FinestockIncompleteHistoryError를 낸다(서버가 지나간 1분봉을
        다시 주지 않는다. 다른 지수 TR도 같다 — doc/api/kis/호출제한.md). 하루치는 interval=300(5분) 이상이면 들어오고,
        1분봉 하루치는 LS·DB·키움에서 받는다. 일부만 필요하면 allow_partial=True를 준다(경고만 남긴다).
        todate를 생략하면 "최근 봉"을 달라는 뜻으로 보고 받은 만큼 돌려준다.
        마감 데이터는 15:30 봉에 합치고 시간 오름차순으로 돌려준다(comm/index_minute.py).
        공통 인터페이스의 cts_date/cts_time/tr_cont_key 연속조회는 지원하지 않는다.
        volume은 cntg_vol, volume_amt는 API의 누적 거래대금 원값이다.
        """
        if cts_date.strip() or cts_time or tr_cont_key:
            raise ValueError("KIS 지수 분봉은 날짜/시간 커서 연속조회를 지원하지 않습니다.")
        if isinstance(interval, bool) or not str(interval).isdigit() or int(interval) <= 0:
            raise ValueError("interval은 초 단위의 양의 정수여야 합니다.")
        if todate:
            if len(todate) != 8 or not todate.isdigit():
                raise ValueError("todate는 YYYYMMDD 형식이어야 합니다.")
            datetime.strptime(todate, "%Y%m%d")
        header = self.headers.copy()
        header["tr_id"] = "FHKUP03500200"
        param = {
            "FID_COND_MRKT_DIV_CODE": "U",
            "FID_ETC_CLS_CODE": "1" if exclude_after_hours else "0",
            "FID_INPUT_ISCD": self._resolve_index_code(code),
            "FID_INPUT_HOUR_1": str(interval),
            "FID_PW_DATA_INCU_YN": "Y" if include_past else "N",
        }
        res = self._throttled_request(
            "GET", f"{self.DOMAIN}/{self.INDEX_MIN}", headers=header,
            params=param, log_tag="Kis.get_index_min")
        if res.get("rt_cd") != "0":
            raise self._query_failure(res, "get_index_min")
        rows = res.get("output2") or []
        full_page = len(rows) >= self._INDEX_MIN_FULL_PAGE
        remembered = self._join_index_rows((param["FID_INPUT_ISCD"], int(interval), bool(exclude_after_hours)), rows)
        if todate:
            rows = remembered
        bars = merge_closing_bars([
            finestock.Price.from_values(
                row["stck_bsop_date"], code, row["bstp_nmix_prpr"],
                row["bstp_nmix_oprc"], row["bstp_nmix_hgpr"], row["bstp_nmix_lwpr"],
                row["bstp_nmix_prpr"], row["cntg_vol"], row["acml_tr_pbmn"],
                time=row["stck_cntg_hour"])
            for row in rows
            if not todate or row["stck_bsop_date"] == todate
        ], cumulative_amount=True, source="Kis.get_index_min")
        if todate and full_page:
            # 응답이 가득 찼을 때, 더 이전 날의 행까지 왔거나 09:00 봉이 있으면 그날은 온전하다.
            oldest = min(row["stck_bsop_date"] for row in rows)
            if oldest > todate or (oldest == todate and bars[0].time > "090000"):
                have = f"only from {bars[0].time}" if bars else f"nothing (oldest day is {oldest})"
                message = (f"KIS get_index_min({code}, {todate}): the server returns only the latest rows, "
                           f"{have}. Use interval=300 or more, call at least every 100 minutes from the open with the "
                           "same object, or use another broker for 1-minute bars")
                if not allow_partial:
                    raise finestock.FinestockIncompleteHistoryError(message)
                logger.warning(f"[Kis.get_index_min] {message}")
        return bars

    def get_orderbook(self, code):
        header = self.headers.copy()
        header["tr_id"] = "FHKST01010200"
        param = {
            "FID_COND_MRKT_DIV_CODE": "J",
            "FID_INPUT_ISCD": code
        }
        res = self._throttled_request("GET", f"{self.DOMAIN}/{self.ORDERBOOK}", headers=header, params=param, log_tag="Kis.get_orderbook")

        if res.get('rt_cd') != "0":
            raise self._query_failure(res, "get_orderbook")

        output1 = res['output1']
        sells = []
        for i in range(1, 11):
            sells.append(finestock.Hoga(int(output1[f'askp{i}']), int(output1[f'askp_rsqn{i}'])))

        buys = []
        for i in range(1, 11):
            buys.append(finestock.Hoga(int(output1[f'bidp{i}']), int(output1[f'bidp_rsqn{i}'])))

        output2 = res['output2']
        code = output2['stck_shrn_iscd']
        total_buy = int(output1['total_bidp_rsqn'])
        total_sell = int(output1['total_askp_rsqn'])
        order = finestock.OrderBook(code, total_buy, total_sell, buys, sells)
        return order
