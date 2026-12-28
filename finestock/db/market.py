"""DB 시세·호가·지수·투자자 조회. Db 클래스가 상속해 쓴다."""
import dataclasses
from datetime import datetime

import finestock
from finestock.comm.index_minute import merge_closing_bars


class DbMarket:
    def get_price(self, code, market_div_code=None, exchange=None, regular_close=False):
        """현재가. exchange 생략 시 통합(UJ). DB증권은 정규장 마감 기준 조회를 제공하지 않아
        regular_close=True면 NotImplementedError다. market_div_code는 ETN(EN)·ELW(W) 같은
        J/NJ/UJ 이외의 시장분류코드를 직접 쓸 때만 지정한다."""
        original_code = code
        if market_div_code in (None, "J", "NJ", "UJ"):
            if market_div_code is not None:
                if exchange is not None:
                    raise ValueError("market_div_code and exchange cannot both be specified")
                exchange = {"J": finestock.QuoteExchange.KRX, "NJ": finestock.QuoteExchange.NXT,
                            "UJ": finestock.QuoteExchange.UNIFIED}[market_div_code]
            exchange = self._resolve_exchange(exchange, regular_close)
            self._reject_regular_close(regular_close, "get_price")
            market_div_code, code = self._market_and_symbol(code, exchange)
        else:
            if exchange is not None or regular_close:
                raise ValueError("exchange and regular_close cannot be used with this market_div_code")
        res = self._post(self.PRICE,
                          {"InputCondMrktDivCode": market_div_code, "InputIscd1": code},
                          log_tag="Db.get_price")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "get_price")

        data = res.get("Out", {})
        today = datetime.now().strftime("%Y%m%d")
        price = float(data["Prpr"])
        return finestock.Price(today, original_code, price, float(data["Oprc"]), float(data["Hprc"]),
                               float(data["Lprc"]), price, int(data["AcmlVol"]),
                               int(data["AcmlTrPbmn"]), exchange=exchange)

    def get_prices(self, codes, exchange=None, regular_close=False):
        """멀티 현재가(MULTIPRICE). 1회 최대 50종목씩 분할 호출한다.

        exchange 생략 시 통합(UJ, U-접두사). KRX(J)/NXT(NJ)/통합(UJ)을 지원하며,
        정규장 마감 기준 조회는 제공되지 않아 regular_close=True는 NotImplementedError다.
        DB MULTIPRICE 응답에는 거래량/거래대금 필드가 없으므로 volume과 volume_amt는 None이다.
        응답에 기준일자 필드가 없어 workday는 호출 시점의 오늘 날짜(YYYYMMDD)를 기록한다.
        """
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_prices")
        return self._collect_prices_in_chunks(
            codes,
            self._MULTI_PRICE_BATCH_SIZE,
            lambda chunk: self._fetch_multi_price_chunk(chunk, exchange),
            interval=self._MULTI_PRICE_INTERVAL,
        )

    def _fetch_multi_price_chunk(self, codes, exchange):
        # 실서버(2026-12-23) 검증: dataCnt는 문자열("2")이면 IGW40017 오류가 나고 JSON 정수(int)여야 한다.
        in_body = {"dataCnt": len(codes)}
        for idx, code in enumerate(codes, start=1):
            market_div_code, symbol = self._market_and_symbol(code, exchange)
            in_body[f"InputCondMrktDivCode{idx}"] = market_div_code
            in_body[f"InputIscd{idx}"] = symbol
        res = self._post(self.MULTI_PRICE, in_body, log_tag="Db.get_prices")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "get_prices")
        today = datetime.now().strftime("%Y%m%d")
        return [
            finestock.Price.from_values(
                today,
                self._strip_exchange_prefix(row["Iscd"]),
                row["Prpr"],
                row["Oprc"],
                row["Hprc"],
                row["Lprc"],
                row["Prpr"],
                None,
                None,
                exchange=exchange,
            )
            for row in self._price_rows(res.get("Out"), "Iscd")
        ]

    def _get_chart(self, path, code, frdate, todate, market_div_code, div_xtick=None, data_cnt=None):
        in_body = {
            "InputOrgAdjPrc": "1",  # 수정주가 사용
            "InputCondMrktDivCode": market_div_code,
            "InputIscd1": code,
            "InputDate1": frdate,
        }
        if div_xtick is None:
            in_body["InputDate2"] = todate
        else:
            # 분차트조회는 InputDate2가 없고 dataCnt/InputDivXtick으로 개수/주기를 지정한다.
            in_body["dataCnt"] = "" if data_cnt is None else str(data_cnt)
            in_body["InputDivXtick"] = div_xtick

        res = self._post(path, in_body, log_tag=f"Db.{path}")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, f"chart {path}")

        ohlcvs = []
        for row in res.get("Out", []):
            price = float(row["Prpr"])
            # 문서(CHARTDAY/CHARTMIN)는 체결거래량(CntgVol)이라 하지만 실제 일차트 응답은 그날의
            # 거래량을 AcmlVol로 준다(LS 일봉 거래량과 일치 확인). 둘 다 받아 준다.
            volume = row["CntgVol"] if "CntgVol" in row else row["AcmlVol"]
            # 일/분 차트 응답엔 거래대금 필드가 없다 — volume_amt는 0으로 둔다.
            ohlcvs.append(finestock.Price(row["Date"], code, price, float(row["Oprc"]), float(row["Hprc"]),
                                          float(row["Lprc"]), price, int(volume), 0,
                                          time=row.get("Hour") or None))
        return ohlcvs

    def get_ohlcv(self, code, frdate=None, todate=None, exchange=None, regular_close=False, *, adjusted=None):
        """일봉. exchange 생략 시 통합(UJ). 통합 일봉의 종가는 KRX가 아닌 NXT 거래소 종가이며(DB증권
        공식 예제 주석), 정규장 마감 기준 조회는 제공되지 않아 regular_close=True면
        NotImplementedError다."""
        frdate = frdate or datetime.now().strftime("%Y%m%d")
        todate = todate or datetime.now().strftime("%Y%m%d")
        exchange = self._resolve_exchange(exchange, regular_close)
        self._reject_regular_close(regular_close, "get_ohlcv")
        self._reject_adjusted(adjusted, "get_ohlcv")
        market_div_code, chart_code = self._market_and_symbol(code, exchange)
        prices = sorted(self._get_chart(self.CHART, chart_code, frdate, todate, market_div_code=market_div_code),
                        key=lambda item: item.workday)  # 서버는 최신 일자부터 내려준다 -> 오름차순
        return [finestock.Price.from_values(
            item.workday, code, item.price, item.open, item.high, item.low, item.close,
            item.volume, item.volume_amt, time=item.time, hightime=item.hightime,
            lowtime=item.lowtime, exchange=exchange) for item in prices]

    def get_ohlcv_min(self, code, todate="", exchgubun=None, cts_date="", cts_time="", tr_cont_key="",
                      exchange=None, regular_close=False, *, adjusted=None):
        # cts_date/cts_time/tr_cont_key는 다른 브로커와의 인터페이스 호환용으로만
        # 받는다 — DB증권 분차트조회(CHARTMIN)는 연속조회 키 대신 dataCnt(최대 2000)만 쓴다.
        todate = todate or datetime.now().strftime("%Y%m%d")
        exchange = self._resolve_exchange(exchange, regular_close, exchgubun)
        self._reject_regular_close(regular_close, "get_ohlcv_min")
        self._reject_adjusted(adjusted, "get_ohlcv_min")
        market_div_code, chart_code = self._market_and_symbol(code, exchange)
        # 60: 1분봉. dataCnt가 0이면 기본 400건만 와서 당일 오전이 잘린다(2026-10-26 13:01~). 최대 2000건을
        # 요청하면 todate 하루(통합 최대 약 720봉)가 온전히 오고 이전 영업일 일부가 앞에 붙는다.
        prices = self._get_chart(self.CHART_MIN, chart_code, todate, todate, market_div_code=market_div_code,
                               div_xtick="60", data_cnt=self.MIN_DATA_CNT)
        # 서버는 todate 하루 앞에 이전 영업일(2000건 한도)까지 붙여 준다 -> todate 하루만 남긴다.
        # 시간외 종가는 15:40~15:59 분봉으로 오므로 오름차순·15:30 봉에 통합한다.
        return self._normalize_minute_bars([finestock.Price.from_values(
            item.workday, code, item.price, item.open, item.high, item.low, item.close,
            item.volume, item.volume_amt, time=item.time, hightime=item.hightime,
            lowtime=item.lowtime, exchange=exchange) for item in prices if item.workday == todate], exchange)

    def get_index(self, code, frdate=None, todate=None):
        # DB증권은 지수 전용 REST TR이 따로 없고, 현재가/차트조회 TR의
        # InputCondMrktDivCode를 "U"(업종&지수)로 주면 그대로 조회된다.
        # 장중 당일(todate) 조회 시 마지막 행의 close는 당일 실시간 현재가다.
        # 직전 행의 close를 참조하면 전일 종가 및 등락률을 산출할 수 있다.
        frdate = frdate or datetime.now().strftime("%Y%m%d")
        todate = todate or datetime.now().strftime("%Y%m%d")
        resolved_code = self._resolve_index_code(code)
        prices = self._get_chart(self.CHART, resolved_code, frdate, todate, market_div_code="U")
        return sorted(prices, key=lambda item: item.workday)  # 서버는 최신 일자부터 내려준다 -> 오름차순

    def get_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """종목별 투자자 순매수 일별 목록.

        frdate~todate 범위의 데이터를 날짜 오름차순으로 반환한다.
        DB API의 원 단위(천원)를 원(KRW)으로 환산하여 제공한다(* 1,000).
        순매수 = 매수 - 매도(양수 순매수, 음수 순매도).
        """
        frdate = frdate or datetime.now().strftime("%Y%m%d")
        todate = todate or datetime.now().strftime("%Y%m%d")
        res = self._post(self.INVESTOR, {
            "InputCondMrktDivCode": "J",
            "InputIscd1": str(code).strip(),
            "InputDate1": frdate,
            "InputDate2": todate,
        }, log_tag="Db.get_investor")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "get_investor")

        out = res.get("Out") or []
        if isinstance(out, dict):
            out = [out]

        rows = []
        for item in out:
            if not isinstance(item, dict):
                continue
            date_raw = str(item.get("Date") or "").strip()
            if not date_raw or date_raw == "00000000":
                continue
            if frdate and date_raw < frdate:
                continue
            if todate and date_raw > todate:
                continue

            def _parse_num(k):
                v = item.get(k)
                if v is None or str(v).strip() == "":
                    raise finestock.FinestockAPIError(f"Missing required field {k} in DB investor response: {item}")
                try:
                    return int(float(str(v).replace(",", "").strip()))
                except (ValueError, TypeError) as exc:
                    raise finestock.FinestockAPIError(f"Invalid numeric value for {k} in DB investor response: {item}") from exc

            def _opt_vol(k):
                v = item.get(k)
                if v is None or str(v).strip() == "":
                    return None
                try:
                    return int(float(str(v).replace(",", "").strip()))
                except (ValueError, TypeError):
                    return None

            try:
                frgn_buy = _parse_num("FrgnRegShnuTrPbmn") * 1000
                frgn_sell = _parse_num("FrgnRegSelnTrPbmn") * 1000
                orgn_buy = _parse_num("OrgnShnuTrPbmn") * 1000
                orgn_sell = _parse_num("OrgnSelnTrPbmn") * 1000
                prsn_buy = _parse_num("PrsnShnuTrPbmn") * 1000
                prsn_sell = _parse_num("PrsnSelnTrPbmn") * 1000
            except finestock.FinestockAPIError:
                raise
            except Exception as exc:
                raise finestock.FinestockAPIError(f"DB get_investor parse error: {item}") from exc

            frgn_buy_qty = _opt_vol("FrgnRegShnuVol")
            frgn_sell_qty = _opt_vol("FrgnRegSelnVol")
            orgn_buy_qty = _opt_vol("OrgnShnuVol")
            orgn_sell_qty = _opt_vol("OrgnSelnVol")
            prsn_buy_qty = _opt_vol("PrsnShnuVol")
            prsn_sell_qty = _opt_vol("PrsnSelnVol")

            rows.append(finestock.InvestorFlow(
                workday=date_raw,
                code=str(code).strip(),
                foreign_net_amt=frgn_buy - frgn_sell,
                institution_net_amt=orgn_buy - orgn_sell,
                individual_net_amt=prsn_buy - prsn_sell,
                foreign_net_qty=(frgn_buy_qty - frgn_sell_qty) if (frgn_buy_qty is not None and frgn_sell_qty is not None) else None,
                institution_net_qty=(orgn_buy_qty - orgn_sell_qty) if (orgn_buy_qty is not None and orgn_sell_qty is not None) else None,
                individual_net_qty=(prsn_buy_qty - prsn_sell_qty) if (prsn_buy_qty is not None and prsn_sell_qty is not None) else None,
                foreign_buy_amt=frgn_buy,
                foreign_sell_amt=frgn_sell,
                institution_buy_amt=orgn_buy,
                institution_sell_amt=orgn_sell,
                individual_buy_amt=prsn_buy,
                individual_sell_amt=prsn_sell,
                foreign_buy_qty=frgn_buy_qty,
                foreign_sell_qty=frgn_sell_qty,
                institution_buy_qty=orgn_buy_qty,
                institution_sell_qty=orgn_sell_qty,
                individual_buy_qty=prsn_buy_qty,
                individual_sell_qty=prsn_sell_qty,
            ))

        return sorted(rows, key=lambda r: r.workday)

    def get_index_investor(self, code: str, frdate: str = "", todate: str = "") -> list:
        """시장·업종별 투자자 순매수 일별 목록.

        code는 코스피('0001'/'1001'/'kospi'), 코스닥('1001'/'2001'/'kosdaq') 등 브로커간 코드 차이를 흡수한다.
        금액은 백만원을 원(KRW)으로(* 1,000,000), 수량은 천주를 주로(* 1,000) 환산한다.
        순매수 = 매수 - 매도(양수 순매수, 음수 순매도).
        """
        orig_code = str(code).strip()
        resolved_code = self._resolve_index_code(orig_code)
        frdate = frdate or datetime.now().strftime("%Y%m%d")
        todate = todate or datetime.now().strftime("%Y%m%d")
        res = self._post(self.INDEX_INVESTOR, {
            "InputCondMrktDivCode": "J",
            "InputIscd1": resolved_code,
            "InputDate1": frdate,
            "InputDate2": todate,
        }, log_tag="Db.get_index_investor")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "get_index_investor")

        out = res.get("Out") or []
        if isinstance(out, dict):
            out = [out]

        rows = []
        for item in out:
            if not isinstance(item, dict):
                continue
            date_raw = str(item.get("Date") or "").strip()
            if not date_raw or date_raw == "00000000":
                continue
            if frdate and date_raw < frdate:
                continue
            if todate and date_raw > todate:
                continue

            def _parse_num(k):
                v = item.get(k)
                if v is None or str(v).strip() == "":
                    raise finestock.FinestockAPIError(f"Missing required field {k} in DB index investor response: {item}")
                try:
                    return int(float(str(v).replace(",", "").strip()))
                except (ValueError, TypeError) as exc:
                    raise finestock.FinestockAPIError(f"Invalid numeric value for {k} in DB index investor response: {item}") from exc

            def _opt_vol(k):
                v = item.get(k)
                if v is None or str(v).strip() == "":
                    return None
                try:
                    return int(float(str(v).replace(",", "").strip())) * 1000  # 천주 단위(종목별 조회는 1주 단위)
                except (ValueError, TypeError):
                    return None

            try:
                frgn_buy = _parse_num("FrgnRegShnuTrPbmn") * 1000000
                frgn_sell = _parse_num("FrgnRegSelnTrPbmn") * 1000000
                orgn_buy = _parse_num("OrgnShnuTrPbmn") * 1000000
                orgn_sell = _parse_num("OrgnSelnTrPbmn") * 1000000
                prsn_buy = _parse_num("PrsnShnuTrPbmn") * 1000000
                prsn_sell = _parse_num("PrsnSelnTrPbmn") * 1000000
            except finestock.FinestockAPIError:
                raise
            except Exception as exc:
                raise finestock.FinestockAPIError(f"DB get_index_investor parse error: {item}") from exc

            frgn_buy_qty = _opt_vol("FrgnRegShnuVol")
            frgn_sell_qty = _opt_vol("FrgnRegSelnVol")
            orgn_buy_qty = _opt_vol("OrgnShnuVol")
            orgn_sell_qty = _opt_vol("OrgnSelnVol")
            prsn_buy_qty = _opt_vol("PrsnShnuVol")
            prsn_sell_qty = _opt_vol("PrsnSelnVol")

            rows.append(finestock.InvestorFlow(
                workday=date_raw,
                code=orig_code,
                foreign_net_amt=frgn_buy - frgn_sell,
                institution_net_amt=orgn_buy - orgn_sell,
                individual_net_amt=prsn_buy - prsn_sell,
                foreign_net_qty=(frgn_buy_qty - frgn_sell_qty) if (frgn_buy_qty is not None and frgn_sell_qty is not None) else None,
                institution_net_qty=(orgn_buy_qty - orgn_sell_qty) if (orgn_buy_qty is not None and orgn_sell_qty is not None) else None,
                individual_net_qty=(prsn_buy_qty - prsn_sell_qty) if (prsn_buy_qty is not None and prsn_sell_qty is not None) else None,
                foreign_buy_amt=frgn_buy,
                foreign_sell_amt=frgn_sell,
                institution_buy_amt=orgn_buy,
                institution_sell_amt=orgn_sell,
                individual_buy_amt=prsn_buy,
                individual_sell_amt=prsn_sell,
                foreign_buy_qty=frgn_buy_qty,
                foreign_sell_qty=frgn_sell_qty,
                institution_buy_qty=orgn_buy_qty,
                institution_sell_qty=orgn_sell_qty,
                individual_buy_qty=prsn_buy_qty,
                individual_sell_qty=prsn_sell_qty,
            ))

        return sorted(rows, key=lambda r: r.workday)

    def get_index_min(self, code, todate="", cts_date=" ", cts_time="", tr_cont_key=""):
        todate = todate or datetime.now().strftime("%Y%m%d")
        prices = self._get_chart(self.CHART_MIN, self._resolve_index_code(code), todate, todate, market_div_code="U",
                                 div_xtick="60", data_cnt=self.MIN_DATA_CNT)
        # 시간 오름차순. 시각이 888888·999999인 마감 데이터는 15:30 봉에 합친다.
        return merge_closing_bars([dataclasses.replace(price, code=code) for price in prices],
                                  source="Db.get_index_min")

    def get_orderbook(self, code, market_div_code="J", *, exchange=None):
        if exchange is not None:
            market_div_code, code = self._market_and_symbol(code, exchange)
        res = self._post(self.ORDERBOOK,
                          {"InputCondMrktDivCode": market_div_code, "InputIscd1": code},
                          log_tag="Db.get_orderbook")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "get_orderbook")

        data = res.get("Out", {})
        # 호가조회(HOGA) REST TR은 5호가까지만 내려준다(실시간 WS S01은 10호가).
        sells = [finestock.Hoga(int(data[f"Askp{i}"]), int(data[f"AskpRsqn{i}"])) for i in range(1, 6)]
        buys = [finestock.Hoga(int(data[f"Bidp{i}"]), int(data[f"BidpRsqn{i}"])) for i in range(1, 6)]
        # REST 응답엔 총잔량 필드가 없어 5호가 합으로 계산한다.
        total_sell = sum(h.qty for h in sells)
        total_buy = sum(h.qty for h in buys)
        return finestock.OrderBook(code, total_buy, total_sell, buys, sells, exchange=exchange)
