"""LS 시세·호가·지수·투자자 조회. LS 클래스가 상속해 쓴다."""
import datetime
import json
import re

from loguru import logger

import finestock


class LSMarket:
    # 거래소구분코드(exchgubun): K=KRX, N=NXT, U=통합
    EXCHGUBUN = {
        finestock.QuoteExchange.KRX: "K",
        finestock.QuoteExchange.NXT: "N",
        finestock.QuoteExchange.UNIFIED: "U",
    }

    def get_price(self, code, exchange=None, regular_close=False):
        """현재가(t1102). exchange 생략 시 통합(U).

        regular_close=True면 KRX로 조회하고 price/close를 응답의 KRX정규종가(krx_mcls_price)로
        바꾼다. 정규장 종가가 아직 없으면(장중 등) None이다. open/high/low/volume은 t1102의
        KRX(K) 값 그대로이며 연장 시간 거래 포함 여부는 확인되지 않았다.
        """
        exchange = self._resolve_exchange(exchange, regular_close)
        header = self.headers.copy()
        header["tr_cd"] = "t1102"
        body = {"t1102InBlock": {"shcode": code, "exchgubun": self.EXCHGUBUN[exchange]}}
        response = self._request("POST", f"{self.DOMAIN}/{self.PRICE}",
                                 headers=header, data=json.dumps(body), log_tag="LS.get_price")
        res = self._json(response)
        data = self._query_block(res, "t1102OutBlock", "get_price")
        price = data["price"]
        if regular_close:
            price = data.get("krx_mcls_price")
            if not price or float(price) == 0:
                logger.error(f"[LS.get_price] KRX 정규종가가 아직 없습니다: {code}")
                return None
        return finestock.Price.from_values(
            datetime.date.today().strftime('%Y%m%d'), code, price, data["open"],
            data["high"], data["low"], price, data["volume"], data["value"],
            hightime=data.get("hightime"), lowtime=data.get("lowtime"), exchange=exchange)

    def get_ohlcv(self, code, frdate="", todate="", cts_date="", tr_cont_key="", exchange=None,
                  regular_close=False, *, adjusted=None):
        """일봉((통합)주식챠트 t8451). exchange 생략 시 통합(U). LS는 일봉의 정규장 마감 기준
        조회를 제공하지 않아 regular_close=True면 NotImplementedError다.
        exchange=KRX(K)로 조회해도 정규장 기준이 아니라 20:00까지의 거래를 반영한다. 일봉 종가가
        정규장 종가(KIS J 일봉·krx_mcls_price)가 아니라 NXT·통합과 같은 20:00 마감 값이다
        (2026-10-14~16 삼성전자 K 종가 234,500/207,500/217,000, 정규장 종가 232,000/210,000/215,500).
        t8410도 같은 값이라 대안이 없다."""
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_ohlcv")
        self._reject_adjusted(adjusted, "get_ohlcv")
        url = f"{self.DOMAIN}/{self.CHART}"
        header = self.headers.copy()
        header["tr_cd"] = "t8451"
        if cts_date != "":
            header["tr_cont"] = "Y"
            header["tr_cont_key"] = tr_cont_key
        qrycnt = 500
        if frdate == todate:
            qrycnt = 1

        body = {
            "t8451InBlock": {
                "shcode": code,
                "gubun": "2",  #주기구분(2:일3:주4:월5:년)
                "qrycnt": qrycnt,  #요청건수(최대-압축:2000비압축:500)
                "sdate": frdate,
                "edate": todate,
                "cts_date": cts_date,
                "comp_yn": "N",
                "sujung": "Y",
                "exchgubun": self.EXCHGUBUN[exchange]
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        rows = self._query_block(res, "t8451OutBlock1", "get_ohlcv")
        ohlcvs = []
        for price in rows:
            ohlcvs.append(finestock.Price.from_values(price['date'], code, price['close'], price['open'], price['high'],
                                          price['low'], price['close'], price['jdiff_vol'], price['value'],
                                          exchange=exchange))

        if response.headers['tr_cont'] == "Y" and frdate != todate:
            _tr_cont_key = response.headers['tr_cont_key']
            cts_date = res['t8451OutBlock']['cts_date']
            if cts_date != "":
                pre_ohlcvs = self.get_ohlcv(code, frdate, todate, cts_date, str(_tr_cont_key),
                                            exchange=exchange)
                return pre_ohlcvs + ohlcvs
        return ohlcvs

    _MULTI_PRICE_BATCH_SIZE = 50  # t8407 1회 최대 50종목
    _MULTI_PRICE_INTERVAL = 0.25  # t8407 유량 5 TPS

    def get_prices(self, codes, exchange=None, regular_close=False):
        """멀티 현재가(t8407). 1회 최대 50종목씩 분할 호출해 당일 OHLCV 스냅샷을 반환한다.

        t8407은 거래소구분(exchgubun)과 정규장 종가 전용 필드를 제공하지 않아
        exchange 지정 및 regular_close=True는 NotImplementedError다.
        응답에 기준일자 필드가 없으므로 workday는 호출 시점의 오늘 날짜(YYYYMMDD)를 기록한다.
        """
        self._reject_regular_close(regular_close, "get_prices")
        if exchange is not None:
            if not isinstance(exchange, finestock.QuoteExchange):
                raise ValueError("exchange must be a QuoteExchange value")
            raise NotImplementedError(
                f"{self.api_type}.get_prices does not support selecting the exchange; "
                "t8407 has no exchgubun parameter")
        if not isinstance(codes, (str, bytes)):
            codes = list(codes)
            # t8407은 종목코드를 구분자 없이 6자리씩 이어 보낸다. 길이가 다르면 뒤 종목까지 전부 밀린다.
            wrong = [code for code in codes if isinstance(code, str) and code.strip() and len(code.strip()) != 6]
            if wrong:
                raise ValueError(f"LS stock codes must have six characters (ETN: 500067, not Q500067): {wrong[:5]}")
        return self._collect_prices_in_chunks(
            codes,
            self._MULTI_PRICE_BATCH_SIZE,
            self._fetch_multi_price_chunk,
            interval=self._MULTI_PRICE_INTERVAL,
        )

    def _fetch_multi_price_chunk(self, codes):
        url = f"{self.DOMAIN}/{self.PRICE}"
        header = self.headers.copy()
        header["tr_cd"] = "t8407"
        body = {
            "t8407InBlock": {
                "nrec": len(codes),
                "shcode": "".join(codes),
            }
        }
        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS.get_prices")
        res = self._json(response)
        if res.get("rsp_cd") != "00000":
            raise self._query_failure(res, "get_prices")
        str_today = datetime.date.today().strftime('%Y%m%d')
        return [
            finestock.Price.from_values(
                str_today, row["shcode"], row["price"], row["open"], row["high"],
                row["low"], row["price"], row["volume"], row["value"],
            )
            for row in self._price_rows(res.get("t8407OutBlock1"), "shcode")
        ]

    def get_multiple_ohlcv(self, codes):
        """get_prices의 하위 호환 별칭(t8407)."""
        return self.get_prices(codes)

    MIN_FIRST_BAR_TIME = "080100"  # 분봉 시각은 봉 종료 시각 표기 — 하루의 첫 봉(NXT 08:00~08:01)

    def get_ohlcv_min(self, code, todate="", exchgubun=None, cts_date="", cts_time="", tr_cont_key="",
                      exchange=None, regular_close=False, *, adjusted=None):
        exchange = self._resolve_exchange(exchange, regular_close, exchgubun)
        self._reject_regular_close(regular_close, "get_ohlcv_min")
        self._reject_adjusted(adjusted, "get_ohlcv_min")
        bars = self._ohlcv_min_raw(code, todate, exchange, cts_date, cts_time, tr_cont_key)
        # t8452는 봉 종료 시각으로 표기한다(첫 봉 08:01, 마지막 20:00).
        return self._normalize_minute_bars(bars, exchange, end_labeled=True)

    def _ohlcv_min_raw(self, code, todate, exchange, cts_date="", cts_time="", tr_cont_key=""):
        """t8452 원본 시각(종료 시각 표기) 그대로. 이어받기 재귀는 여기서만 돈다."""
        exchgubun = self.EXCHGUBUN[exchange]
        url = f"{self.DOMAIN}/{self.CHART}"
        header = self.headers.copy()
        header["tr_cd"] = "t8452"
        if cts_date != "":
            header["tr_cont"] = "Y"
            header["tr_cont_key"] = tr_cont_key
        qrycnt = 500

        body = {
            "t8452InBlock": {
                "shcode": code,
                "ncnt": 1, #단위(n분)
                "gubun": "2",  #주기구분(2:일3:주4:월5:년)
                "qrycnt": qrycnt,  #요청건수(최대-압축:2000비압축:500)
                "nday": "1",
                "sdate": todate,
                "stime": "",
                "edate": todate,
                "etime": "",
                "cts_date": cts_date,
                "cts_time": cts_time,
                "comp_yn": "N",
                "exchgubun": exchgubun
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        rows = self._query_block(res, "t8452OutBlock1", "get_ohlcv_min")
        ohlcvs = []
        for price in rows:
            ohlcvs.append(finestock.Price.from_values(price['date'], code, price['close'], price['open'], price['high'],
                                          price['low'], price['close'], price['jdiff_vol'], price['value'],
                                          price['time'], exchange=exchange))

        # t8452는 최근 구간만 주고 연속조회 키(tr_cont/cts_*)를 비워 보낸다(2026-10-26 통합은 691건 중
        # 11:22~20:00 500건, KRX는 621건 중 12:51~20:00 391건만 옴. 끊는 개수도 일정하지 않다).
        # 그래서 tr_cont가 Y이거나 첫 봉이 하루의 가장 이른 봉(08:01, NXT 개장 후 1분)보다 늦으면,
        # 키가 비어 있어도 받은 첫 봉의 날짜·시각을 cts_date/cts_time으로 넘겨 앞부분을 이어받는다.
        out = res.get('t8452OutBlock') or {}
        if cts_date and ohlcvs and (ohlcvs[0].workday, ohlcvs[0].time) >= (cts_date, cts_time):
            return ohlcvs  # 이어받기인데 커서보다 앞선 봉이 없다 = 더 받을 게 없다(무한 재귀 방지)
        if ohlcvs and (response.headers.get('tr_cont') == "Y" or ohlcvs[0].time > self.MIN_FIRST_BAR_TIME):
            cursor_date = out.get('cts_date') or ohlcvs[0].workday
            cursor_time = out.get('cts_time') or ohlcvs[0].time
            pre_ohlcvs = self._ohlcv_min_raw(code, todate, exchange, cursor_date, cursor_time,
                                             str(response.headers.get('tr_cont_key', "")))
            # 이어받은 구간은 커서 봉을 한 번 더 포함하므로, 커서보다 앞선 봉만 붙인다.
            # 새로 붙을 봉이 없으면(서버가 같은 구간을 되풀이) 재귀를 끝낸다.
            earlier = [p for p in pre_ohlcvs if (p.workday, p.time) < (ohlcvs[0].workday, ohlcvs[0].time)]
            return earlier + ohlcvs
        return ohlcvs

    def get_index(self, code, frdate="", todate="", cts_date="", tr_cont_key=""):
        # 업종차트(일주월) t8429 (1 TPS). 장중 당일(todate) 조회 시 마지막 행의 close는 실시간 현재가다.
        resolved_code = self._resolve_index_code(code)
        url = f"{self.DOMAIN}/{self.INDEX}"
        header = self.headers.copy()
        header["tr_cd"] = "t8429"
        if cts_date != "":
            header["tr_cont"] = "Y"
            header["tr_cont_key"] = tr_cont_key
        qrycnt = 500
        if frdate and frdate == todate:
            qrycnt = 1
        body = {
            "t8429InBlock": {
                "shcode": resolved_code,
                "gubun": "2",  # 주기구분(2:일3:주4:월)
                "qrycnt": qrycnt,  # 요청건수(최대-압축:2000비압축:500)
                "sdate": frdate,
                "edate": todate,
                "cts_date": cts_date,
                "comp_yn": "N",
            }
        }
        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS.get_index")
        res = self._json(response)

        if res.get("rsp_cd") == "00000" and "t8429OutBlock1" in res:
            ohlcvs = []
            for price in res["t8429OutBlock1"]:
                ohlcvs.append(finestock.Price.from_values(
                    price["date"], str(code).strip(), price["close"], price["open"], price["high"],
                    price["low"], price["close"], price["jdiff_vol"], price["value"]))
            if response.headers.get("tr_cont") == "Y" and frdate != todate:
                _tr_cont_key = response.headers.get("tr_cont_key", "")
                next_cts = res.get("t8429OutBlock", {}).get("cts_date", "")
                if next_cts:
                    # 연속일자는 과거로만 간다. 그렇지 않으면 같은 페이지를 끝없이 다시 받는다.
                    if cts_date and str(next_cts) >= str(cts_date):
                        raise finestock.FinestockIncompleteHistoryError(
                            "LS get_index: continuation date did not advance")
                    pre_ohlcvs = self.get_index(code, frdate, todate, next_cts, str(_tr_cont_key))
                    return pre_ohlcvs + ohlcvs

            return ohlcvs
        raise self._query_failure(res, "get_index")

    def _investor_days(self, path, tr_cd, in_block, date_keys, start, end, value_keys):
        """투자자 TR(t1702, t1665)의 기간 전체를 {날짜: value_keys 값들}로 받는다.

        두 TR은 최근 일수(t1702 750일, t1665 251일)까지만 주고 잘렸다는 표시가 없다(2026-12-23 운영).
        그래서 받은 가장 오래된 날의 앞을 빈 응답이 올 때까지 이어 받는다.
        """
        header = self.headers.copy()
        header.update(tr_cd=tr_cd, tr_cont="N", tr_cont_key="")
        days, page = {}, 0
        while start <= end:
            block = dict(in_block, **{date_keys[0]: start.strftime("%Y%m%d"), date_keys[1]: end.strftime("%Y%m%d")})
            with self._history_page(page):
                response = self._request("POST", f"{self.DOMAIN}/{path}", headers=dict(header),
                                         data=json.dumps({f"{tr_cd}InBlock": block}), log_tag=f"LS.{tr_cd}")
                res = self._json(response)
                if response.status_code != 200 or res.get("rsp_cd") != "00000":
                    raise self._query_failure(res, f"investor {tr_cd}")
                items = res.get(f"{tr_cd}OutBlock1")
                if not isinstance(items, list):
                    raise finestock.FinestockAPIError(f"LS investor {tr_cd} response has no list")
                # 없는 종목은 날짜가 비고 값이 0인 행 하나로 온다.
                items = [item for item in items if str(item.get("date") or "").strip()]
                for item in items:
                    workday = self._parse_date(str(item["date"]).strip(), "LS investor date")
                    if not start <= workday <= end:
                        raise finestock.FinestockAPIError(f"LS investor {tr_cd} row is out of range: {workday}")
                    days[workday] = [int(self._pnl_number(item, key, label=f"LS investor {tr_cd}"))
                                     for key in value_keys]
            if not items:
                break
            end = min(days) - datetime.timedelta(days=1)
            page += 1
        return days

    def get_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """종목별 투자자 순매수 일별 목록 (t1702, KRX 기준). 날짜 오름차순 정렬.

        금액은 백만원을 원으로 환산하고 수량은 주다. 외국인은 등록·미등록 합계다.
        frdate를 생략하면 최근 약 30거래일이다. 금액과 수량을 따로 조회한다.
        """
        code = str(code).strip()
        start, end = self._investor_range(frdate, todate)
        results = []
        with self._history_page(0):
            for volvalgb, unit in (("0", 1000000), ("1", 1)):  # 0 금액(백만원), 1 수량(주)
                days = self._investor_days(self.INVESTOR, "t1702", {
                    "shcode": code, "volvalgb": volvalgb, "msmdgb": "0", "gubun": "0", "exchgubun": "K",  # 순매수, 일간
                }, ("fromdt", "todt"), start, end, ("tjj0016", "tjj0018", "tjj0008"))
                results.append({day: [value * unit for value in values] for day, values in days.items()})
        return self._merge_investor_days(code, *results)

    def get_index_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """시장·업종별 투자자 순매수 일별 목록 (t1665, KRX 기준).

        code는 지수 이름(KOSPI/KOSDAQ/KOSPI200) 또는 LS 3자리 업종코드다. 금액은 억원을 원으로, 수량은 천주를
        주로 환산한다. 외국인은 등록·미등록 합계다. 날짜 오름차순 정렬.
        """
        orig_code = str(code).strip()
        upcode = self._resolve_index_code(orig_code)
        if upcode == "405":  # 2026-12-23 운영: 정상 응답이지만 항상 0행
            raise NotImplementedError("LS.get_index_investor does not support KOSDAQ150; t1665 returns no rows for it")
        market = "2" if upcode == "101" else {"0": "1", "3": "3"}.get(upcode[:1])
        if market is None or not re.fullmatch(r"[0-9]{3}", upcode):
            raise ValueError("LS index investor requires KOSPI, KOSDAQ, KOSPI200 or a 0xx/3xx sector code")
        today = datetime.date.today().strftime("%Y%m%d")
        start, end = self._pnl_range(frdate or todate or today, todate or today)

        days = self._investor_days(self.INDEX_INVESTOR, "t1665", {
            "market": market, "upcode": upcode, "gubun2": "1", "gubun3": "1", "exchgubun": "K",  # 기간별 수치, 일 단위
        }, ("from_date", "to_date"), start, end, ("sa_17", "sa_18", "sa_08", "sv_17", "sv_18", "sv_08"))
        return [finestock.InvestorFlow(day.strftime("%Y%m%d"), orig_code,
                                       *(value * 100000000 for value in days[day][:3]),
                                       *(value * 1000 for value in days[day][3:])) for day in sorted(days)]

    def get_index_min(self, code, todate="", cts_date=" ", cts_time=" ", tr_cont_key=""):
        """지수 1분봉(업종차트 N분, t8409). todate 하루치를 시간 오름차순으로 돌려준다. 생략하면 오늘(한국 날짜)이다.

        code: KOSPI/KOSDAQ/KOSPI200/KOSDAQ150 또는 LS 3자리 업종코드. t8409는 봉 종료 시각으로 표기해(첫 봉 09:01)
        주식 분봉처럼 시작 시각으로 바꾼다. 2026-12-22~23 코스피·코스닥을 키움 분봉과 대조해 확인했다.
        volume과 volume_amt는 서버가 준 값 그대로이며, 공식 가이드에 단위가 없다(확인 필요).
        """
        todate = todate or self._kst_today()
        bars = self._index_min_raw(self._resolve_index_code(code), code, todate, cts_date, cts_time, tr_cont_key)
        # 데이터가 아직 없는 날(개장 전 등)을 조회하면 서버가 이전 거래일을 대신 준다. 요청한 날짜만 남긴다.
        return self._normalize_minute_bars([bar for bar in bars if bar.workday == todate],
                                           finestock.QuoteExchange.KRX, end_labeled=True)

    def _index_min_raw(self, upcode, code, todate, cts_date, cts_time, tr_cont_key):
        header = self.headers.copy()
        header["tr_cd"] = "t8409"
        if cts_date.strip():
            header["tr_cont"] = "Y"
            header["tr_cont_key"] = tr_cont_key
        body = {"t8409InBlock": {
            "shcode": upcode, "ncnt": 1, "qrycnt": 500,  # 비압축 조회의 최대 건수
            "nday": "0", "sdate": todate, "stime": " ", "edate": todate, "etime": " ",
            "cts_date": cts_date, "cts_time": cts_time, "comp_yn": "N",
        }}
        response = self._request("POST", f"{self.DOMAIN}/{self.INDEX}", headers=header, data=json.dumps(body),
                                 log_tag="LS.get_index_min")
        res = self._json(response)
        rows = self._query_block(res, "t8409OutBlock1", "get_index_min")
        bars = [finestock.Price.from_values(row["date"], code, row["close"], row["open"], row["high"], row["low"],
                                            row["close"], row["jdiff_vol"], row["value"], row["time"])
                for row in rows]
        if not bars:
            logger.warning(f"[LS.get_index_min] {code} {todate}: 데이터가 없습니다({res.get('rsp_msg')})")
            return bars
        out = res.get("t8409OutBlock") or {}
        next_date, next_time = str(out.get("cts_date") or "").strip(), str(out.get("cts_time") or "").strip()
        if response.headers.get("tr_cont") != "Y" or not next_date or bars[0].workday < todate:
            return bars
        # 연속 위치는 과거로만 간다. 그렇지 않으면 같은 페이지를 끝없이 다시 받는다.
        if cts_date.strip() and (next_date, next_time) >= (cts_date, cts_time):
            raise finestock.FinestockIncompleteHistoryError("LS get_index_min: continuation position did not advance")
        with self._history_page(1):
            earlier = self._index_min_raw(upcode, code, todate, next_date, next_time,
                                          str(response.headers.get("tr_cont_key") or ""))
        first = (bars[0].workday, bars[0].time)
        return [bar for bar in earlier if (bar.workday, bar.time) < first] + bars

    def get_news_list(self):
        url = f"{self.DOMAIN}/{self.CONDITION}"
        header = self.headers.copy()
        header["tr_cd"] = "t1809"
        header["tr_cont"] = "N"

        body = {
            "t1809InBlock": {
                "gubun": "1",  #0
                "jmGb": "1",  #0
                "jmcode": "1",
                "cts": "1",
            }
        }
        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)
        return self._query_block(res, "t1809OutBlock1", "get_news_list", ok=None)

    def get_condition_list(self, htsid):
        url = f"{self.DOMAIN}/{self.CONDITION}"
        header = self.headers.copy()
        header["tr_cd"] = "t1866"
        header["tr_cont"] = "N"

        body = {
            "t1866InBlock": {
                "user_id": htsid,  #0
                "gb": "0",  #0:그룹+조건리스트 조회, 1:그룹리스트조회, 2:그룹명에 속한 조건리스트조회
                "group_name":"",
                "cont": "",
                "cont_key": "",
            }
        }
        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)


        return self._query_block(res, "t1866OutBlock1", "get_condition_list", ok=None)

    def get_condition_price(self, query_index, tr_cont_key=""):
        url = f"{self.DOMAIN}/{self.CONDITION}"
        header = self.headers.copy()
        header["tr_cd"] = "t1859"
        if tr_cont_key != "":
            header["tr_cont"] = "Y"
            header["tr_cont_key"] = tr_cont_key

        body = {
            "t1859InBlock": {
                "query_index": query_index,
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        return self._query_block(res, "t1859OutBlock1", "get_condition_price")

    def get_orderbook(self, code):
        url = f"{self.DOMAIN}/{self.ORDERBOOK}"
        header = self.headers.copy()
        header["tr_cd"] = "t1101"

        body = {
            "t1101InBlock": {
                "shcode": code,
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        data = self._query_block(res, "t1101OutBlock", "get_orderbook")
        sells = []
        for i in range(1, 11):
            sells.append(finestock.Hoga(int(data[f'offerho{i}']), int(data[f'offerrem{i}'])))

        buys = []
        for i in range(1, 11):
            buys.append(finestock.Hoga(int(data[f'bidho{i}']), int(data[f'bidrem{i}'])))

        code = data['shcode']
        total_buy = data['bid']
        total_sell = data['offer']
        order = finestock.OrderBook(code, total_buy, total_sell, buys, sells)

        return order

