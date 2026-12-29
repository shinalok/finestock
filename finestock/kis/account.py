"""KIS 잔고·보유종목·주문내역·실현손익 조회. Kis 클래스가 상속해 쓴다."""
from dataclasses import replace
from datetime import date, datetime, timedelta

from loguru import logger

import finestock


class KisAccount:
    _BALANCE_TR_ID = "TTTC8434R"  # 주식잔고조회. 모의(KisV)는 VTTC8434R

    def get_balance(self):
        return replace(self._read_balance(), cash_orderable=self._fetch_cash_orderable())

    def _fetch_cash_orderable(self):
        """미수 없는 매수가능금액(nrcvb_buy_amt, 원). 받지 못하면 경고를 남기고 None이다(잔고 조회는 실패시키지 않는다).

        잔고 응답에는 이 값이 없어 매수가능조회로 받는다. 종목코드를 비워도 종목을 넣었을 때와 같은 금액이
        왔다(2026-12-25 실전·모의 실측).
        """
        try:
            return self.get_orderable("", 0, "market").orderable_amt
        except finestock.FinestockError as error:
            logger.warning(f"[{self.api_type}] 주문가능금액을 받지 못해 cash_orderable을 None으로 둡니다"
                           f"({type(error).__name__}: {error})")
            return None

    def get_total_asset(self):
        """투자계좌자산현황조회(CTRP6548R)의 총자산. 해외주식·채권·외화·CMA까지 포함한다.

        순자산(nass_tot_amt)은 대출이 없는데도 0으로 왔다(2026-12-29 실계좌). 총자산이 있는데 0이면 값을 받지
        못한 것으로 보고 경고를 남기고 None으로 둔다.
        """
        header = self.headers.copy()
        header["tr_id"] = "CTRP6548R"
        param = {"CANO": self.account_num, "ACNT_PRDT_CD": self.account_num_sub,
                 "INQR_DVSN_1": "", "BSPR_BF_DT_APLY_YN": ""}
        _, res = self._throttled_response("GET", f"{self.DOMAIN}/{self.ACCOUNT_ASSET}", headers=header, params=param,
                                          log_tag=f"{self.api_type}.get_total_asset")
        if res.get("rt_cd") != "0":
            raise self._query_failure(res, "get_total_asset")
        row = res.get("output2")
        if isinstance(row, list):
            row = row[0] if row else None
        total, net = self._asset_amount(row, "tot_asst_amt"), self._asset_amount(row, "nass_tot_amt")
        if total and not net:
            logger.warning(f"[{self.api_type}.get_total_asset] 총자산이 있는데 순자산(nass_tot_amt)이 0으로 와서 "
                           "net을 None으로 둡니다")
            net = None
        return finestock.TotalAsset(total, net, "ALL", "CTRP6548R.tot_asst_amt")

    def _read_balance(self):
        """주식잔고조회. 보유 종목이 한 페이지를 넘으면 연속조회로 모두 모은다(종목 중복·누락 시 예외)."""
        pages = self._balance_pages("get_balance")
        log_tag = f"{self.api_type}.get_balance"
        holds, codes = [], set()
        for page in pages:
            for stock in page["output1"]:
                if stock['pdno'] in codes:
                    raise finestock.FinestockAPIError(f"KIS {log_tag}: duplicate holding {stock['pdno']} across pages")
                codes.add(stock['pdno'])
                holds.append(
                    finestock.Hold(stock['pdno'], stock['prdt_name'], float(stock['pchs_avg_pric']), int(stock['hldg_qty']),
                                   int(stock['pchs_amt']), int(stock['evlu_amt'])))
        acc = pages[0]["output2"][0]  # 합계는 페이지마다 같다. 첫 페이지 값을 쓴다

        return finestock.Account(self.account_num, self.account_num_sub, int(acc["dnca_tot_amt"]), int(acc["nxdy_excc_amt"]),
                       int(acc["prvs_rcdl_excc_amt"]), holds,
                       int(acc["dnca_tot_amt"]), holdings_complete=True)  # 출금가능금액(예수금총금액)

    def _balance_pages(self, what, stop_fn=None):
        """주식잔고조회의 페이지 응답 목록. stop_fn은 _fetch_pages와 같다."""
        log_tag = f"{self.api_type}.{what}"
        header = self.headers.copy()
        header["tr_id"] = self._BALANCE_TR_ID
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            "AFHR_FLPR_YN": "N",  # 시간외단일가여부(N: 기본값, Y: 시간외단일가)
            "OFL_YN": "",  # 공란
            "INQR_DVSN": "02",  # 조회구분(01: 대출일별, 02: 종목별)
            "UNPR_DVSN": "01",  # 단가구분(01: 기본값)
            "FUND_STTL_ICLD_YN": "N",  # 펀드결제분포함여부
            "FNCG_AMT_AUTO_RDPT_YN": "N",  # 융자금액자동상환여부
            "PRCS_DVSN": "00",  # 처리구분(00: 전일매매포함, 01: 전일매매비포함)
            "CTX_AREA_FK100": "",  # 연속조회검색조건100
            "CTX_AREA_NK100": ""  # 연속조회키100
        }
        pages = self._fetch_pages(f"{self.DOMAIN}/{self.ACCOUNT}", header, param, log_tag, stop_fn)
        if pages[0].get('rt_cd') != "0":
            raise self._query_failure(pages[0], what)
        return pages

    # --- 일별 주문체결 조회 -------------------------------------------------
    @staticmethod
    def _months_ago(day, months):
        month = day.month - months
        year = day.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        last = [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28, 31, 30, 31, 30,
                31, 31, 30, 31, 30, 31][month - 1]
        return day.replace(year=year, month=month, day=min(day.day, last))

    @staticmethod
    def _is_cancel_row(row):
        """취소 주문의 행인지. 모의는 cncl_yn이 Y/N으로 오지만 실전은 모든 행이 빈 값이라(2026-12-24 실계좌)
        매매구분명('매수취소*', '매도취소*')으로 가린다. 둘 다 비면 알 수 없으므로 예외다."""
        flag = str(row.get("cncl_yn") or "").strip().upper()
        if flag:
            return flag == "Y"
        kind = str(row.get("sll_buy_dvsn_cd_name") or "").strip()
        if not kind:
            raise finestock.FinestockIncompleteHistoryError(
                "KIS daily order response is missing both cncl_yn and sll_buy_dvsn_cd_name")
        return "취소" in kind

    def _order_record(self, row):
        req = self._required
        side = {"01": finestock.ORDER_FLAG.SELL, "02": finestock.ORDER_FLAG.BUY}.get(req(row, "sll_buy_dvsn_cd"))
        try:
            filled_qty = int(float(req(row, "tot_ccld_qty")))
            avg = row.get("avg_prvs")
            return finestock.OrderRecord(
                order_date=req(row, "ord_dt"), order_num=req(row, "odno"), code=req(row, "pdno"),
                name=str(row.get("prdt_name") or "").strip(), order_flag=side,
                order_price=int(float(req(row, "ord_unpr"))), order_qty=int(float(req(row, "ord_qty"))),
                filled_qty=filled_qty, filled_amt=int(float(req(row, "tot_ccld_amt"))),
                remain_qty=int(float(req(row, "rmn_qty"))),
                canceled=self._is_cancel_row(row),
                rejected_qty=int(float(row.get("rjct_qty") or 0)), order_time=req(row, "ord_tmd"),
                orig_order_num=orig if (orig := str(row.get("orgn_odno") or "").strip()).strip("0") else "",
                avg_price=float(avg) if filled_qty and avg not in (None, "") else None,
                branch_no=str(row.get("ord_gno_brno") or "").strip())
        except ValueError as e:
            raise finestock.FinestockIncompleteHistoryError(f"KIS daily order response has a malformed number: {e}") from None

    def get_order_history(self, frdate, todate, code="", order_flag=None, filled=None, order_num="", *,
                          excg_id_dvsn_cd="ALL"):
        """주식일별주문체결조회(inquire-daily-ccld)로 frdate~todate의 주문과 누적 체결을 모두 받는다.

        TR: 실전 TTTC0081R(3개월 이내)/CTSC9215R(3개월 이전), 모의 VTTC0081R/VTSC9215R —
        koreainvestment/open-trading-api inquire_daily_ccld 예제 기준. 기간이 3개월 이내인지 이전인지에
        따라 TR이 갈리므로 frdate~todate가 두 쪽에 걸치면 ValueError(나눠서 호출). 3개월 경계는 오늘로부터
        달력 3개월로 가정했고 실계정으로 확인하지 못했다.
        excg_id_dvsn_cd: KRX/NXT/SOR/ALL(기본). NXT 주문도 대조하려고 전체를 기본으로 한다.
        페이지는 응답 헤더 tr_cont와 CTX_AREA_FK100/NK100으로 끝까지 따라가며, 같은 주문번호가 두 번
        나오거나 이어받을 수 없으면 FinestockAPIError다. 응답의 필수 필드가 비면 0으로 채우지 않고
        FinestockAPIError다. 조회가 실패하면 빈 목록이 아니라 예외다(인증 오류는 FinestockAuthError).
        수수료·세금은 이 조회로 확정할 수 없어 포함하지 않는다.
        """
        start, end = self._parse_date(frdate, "frdate"), self._parse_date(todate, "todate")
        if start > end:
            raise ValueError("frdate must not be after todate")
        cutoff = self._months_ago(date.today(), 3)
        if start < cutoff <= end:
            raise ValueError(f"range straddles the 3-month boundary ({cutoff:%Y%m%d}); query the two parts separately")
        if order_flag not in (None, finestock.ORDER_FLAG.BUY, finestock.ORDER_FLAG.SELL):
            raise ValueError("order_flag must be None, ORDER_FLAG.BUY or ORDER_FLAG.SELL")
        older = end < cutoff
        header = self.headers.copy()
        header["tr_id"] = self._daily_ccld_tr_id(older)
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            "INQR_STRT_DT": start.strftime("%Y%m%d"),
            "INQR_END_DT": end.strftime("%Y%m%d"),
            "SLL_BUY_DVSN_CD": {None: "00", finestock.ORDER_FLAG.SELL: "01", finestock.ORDER_FLAG.BUY: "02"}[order_flag],
            "PDNO": code or "",
            "CCLD_DVSN": {None: "00", True: "01", False: "02"}[filled],  # 00 전체 / 01 체결 / 02 미체결
            "INQR_DVSN": "01",  # 정순
            "INQR_DVSN_3": "00",  # 전체
            "INQR_DVSN_1": "",
            "ORD_GNO_BRNO": "",
            "ODNO": order_num or "",
            "EXCG_ID_DVSN_CD": excg_id_dvsn_cd,
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }
        pages = self._fetch_pages(f"{self.DOMAIN}/{self.INQUIRE_DAILY_CCLD}", header, param,
                                  f"{self.api_type}.get_order_history")
        if pages[0].get("rt_cd") != "0":
            raise self._query_failure(pages[0], "daily order query")

        records, keys = [], set()
        for page in pages:
            output1 = page.get("output1")
            if not isinstance(output1, list):
                raise finestock.FinestockIncompleteHistoryError("KIS daily order response has no output1 list")
            for row in output1:
                record = self._order_record(row)
                key = (record.order_date, record.order_num, record.branch_no)
                if key in keys:
                    raise finestock.FinestockIncompleteHistoryError(
                        f"KIS daily order query returned order {record.order_num} twice (page overlap)")
                keys.add(key)
                records.append(record)
        return records

    def _daily_ccld_tr_id(self, older):
        return "CTSC9215R" if older else "TTTC0081R"

    _PERIOD_TRADE_PROFIT_TR_ID = "TTTC8715R"  # 기간별매매손익현황조회. 공식 예제에 모의 TR이 없다

    def _realized_pnl_record(self, row):
        num = lambda key, required=True: self._pnl_number(row, key, required=required, label="KIS realized pnl")
        day = str(row.get("trad_dt") or "").strip()
        if len(day) != 8 or not day.isdigit():
            raise finestock.FinestockAPIError("KIS realized pnl response has a malformed trad_dt")
        code = str(row.get("pdno") or "").strip()
        if not code:
            raise finestock.FinestockAPIError("KIS realized pnl response is missing pdno")
        fee, tax = num("fee", False), num("tl_tax", False)
        return finestock.RealizedPnl(
            date=day, code=code, name=str(row.get("prdt_name") or "").strip(), pnl=round(num("rlzt_pfls")),
            sell_qty=round(num("sll_qty")), buy_price=num("pchs_unpr", False), sell_price=num("sll_pric", False),
            sell_amt=round(num("sll_amt")), pnl_rate=num("pfls_rt", False),
            fee=None if fee is None else round(fee), tax=None if tax is None else round(tax))

    def get_realized_pnl(self, frdate, todate, code=""):
        """기간별매매손익현황조회(inquire-period-trade-profit, TTTC8715R)로 frdate~todate의 매도 실현손익을 받는다.

        TR은 koreainvestment/open-trading-api inquire_period_trade_profit 예제 기준이다. 이 예제에는 모의 TR이
        없어 KisV는 NotImplementedError다. 행은 매매일자(trad_dt)·종목별이고, 매도수량이 0인 행(매수만 있던
        날, 잔고 행)은 실현손익이 아니라 제외한다. 연속조회는 tr_cont와 CTX_AREA_FK100/NK100으로 끝까지 따라가며
        이어받을 수 없거나 필수 필드가 비면 FinestockAPIError, 조회 실패도 예외다.

        실계정 응답으로 확인했다(2026-11-19, 2행, 2026-01-01~조회): pnl(rlzt_pfls)은 (매도가-매입단가)×수량에서
        수수료(fee)·제세금(tl_tax)을 모두 뺀 값이다(오차가 비용의 정확히 -1.0배). 조회가 일시 오류(OPSQ0008 등)로 한 번
        실패했다가 재시도로 성공한 적이 있다. 3개월을 넘는 기간(위 조회는 약 10개월)도 오류 없이 됐다.
        """
        start, end = self._pnl_range(frdate, todate)
        header = self.headers.copy()
        header["tr_id"] = self._PERIOD_TRADE_PROFIT_TR_ID
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            "SORT_DVSN": "01",  # 과거 순
            "INQR_STRT_DT": start.strftime("%Y%m%d"),
            "INQR_END_DT": end.strftime("%Y%m%d"),
            "CBLC_DVSN": "00",  # 잔고구분 전체
            "PDNO": code or "",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": "",
        }
        pages = self._fetch_pages(f"{self.DOMAIN}/{self.INQUIRE_PERIOD_TRADE_PROFIT}", header, param,
                                  f"{self.api_type}.get_realized_pnl")
        if pages[0].get("rt_cd") != "0":
            raise self._query_failure(pages[0], "get_realized_pnl")
        records = []
        for page in pages:
            output1 = page.get("output1")
            if not isinstance(output1, list):
                raise finestock.FinestockAPIError("KIS realized pnl response has no output1 list")
            for row in output1:
                if self._pnl_number(row, "sll_qty", label="KIS realized pnl") > 0:
                    records.append(self._realized_pnl_record(row))
        return records

    def get_holds(self):
        balance = self._read_balance()  # 주문가능금액은 필요 없어 호출을 아낀다
        return balance.hold if balance else []

    _ORDERABLE_TR_ID = "TTTC8908R"  # 매수가능조회. 모의(KisV)는 VTTC8908R — koreainvestment/open-trading-api inquire_psbl_order 예제 기준

    def get_orderable(self, code, price, order_type="limit"):
        """매수가능조회(inquire-psbl-order)로 code를 price에 살 때의 주문가능금액·수량을 돌려준다.

        TR: 실전 TTTC8908R / 모의 VTTC8908R(공식 예제 env_dv 분기). orderable_amt/qty는 미수 없는 매수금액·수량
        (nrcvb_buy_amt/qty)이라 주문 한도로 쓸 값이고, cash는 주문가능현금(ord_psbl_cash)이다. max_amt/max_qty
        (최대매수금액·수량)는 응답에 없으면 None이다. 필수 필드가 비면 0으로 채우지 않고 FinestockAPIError, 조회 실패는
        예외다(인증 오류는 FinestockAuthError). order_type은 "limit"(기본), "market", "after_limit"(애프터 지정가),
        "after_best"(애프터 최유리), "after_first"(애프터 최우선)를 지원하며, limit/after_limit인데 price<=0이면 ValueError.
        단가에 따라 가능수량이 줄어드는 것은 서버가 계산한 값이며 실계정·모의 응답으로는 아직 확인하지 못했다.
        """
        dvsn, unpr = self._order_dvsn(order_type or "limit", price)
        header = self.headers.copy()
        header["tr_id"] = self._ORDERABLE_TR_ID
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            "PDNO": code,
            "ORD_UNPR": unpr,
            "ORD_DVSN": dvsn,
            "CMA_EVLU_AMT_ICLD_YN": "N",  # CMA평가금액 포함 안 함
            "OVRS_ICLD_YN": "N",  # 해외 포함 안 함
        }
        res = self._throttled_request("GET", f"{self.DOMAIN}/{self.INQUIRE_PSBL_ORDER}", headers=header,
                                      params=param, log_tag=f"{self.api_type}.get_orderable")
        if res.get("rt_cd") != "0":
            raise self._query_failure(res, "get_orderable")
        output = res.get("output")
        if isinstance(output, list) and len(output) == 1:
            output = output[0]
        if not isinstance(output, dict):
            raise finestock.FinestockAPIError("KIS orderable response has no output")

        def number(key, required=True):
            value = output.get(key)
            if value is None or str(value).strip() == "":
                if required:
                    raise finestock.FinestockAPIError(f"KIS orderable response is missing {key}")
                return None
            try:
                return int(float(value))
            except ValueError:
                raise finestock.FinestockAPIError(f"KIS orderable response has a malformed {key}") from None

        return finestock.Orderable(
            code=code, price=int(unpr), cash=number("ord_psbl_cash"), orderable_amt=number("nrcvb_buy_amt"),
            orderable_qty=number("nrcvb_buy_qty"), max_amt=number("max_buy_amt", False),
            max_qty=number("max_buy_qty", False))

    def get_order_status(self, code, tr_id="TTTC0084R"):
        """
        정정취소 가능한(=아직 미체결/일부체결로 남아있는) 주문을 조회한다 —
        주식정정취소가능주문조회(TTTC0084R). koreainvestment/open-trading-api
        examples_llm/domestic_stock/inquire_psbl_rvsecncl 기준으로 검증했고,
        정정취소(order-rvsecncl) 호출 전에 이 TR로 먼저 조회하라는 것이 KIS 공식
        가이드다. 원본 예제엔 env_dv(실전/모의) 분기가 아예 없고 tr_id가
        "TTTC0084R" 하나로 고정돼 있다 — 다른 KIS TR처럼 TTTC<->VTTC 접두어가 항상
        쌍으로 존재한다고 넘겨짚지 말 것.

        실제로 모의투자(openapivts) 서버에 TTTC0084R/VTTC0084R 둘 다 호출해보면
        각각 msg_cd=EGW02006("모의투자 TR 이 아닙니다")/OPSQ0002("없는 서비스
        코드 입니다")로 거부된다 — 즉 이 TR 자체가 KIS 모의투자 환경에서는 제공되지
        않는 것으로 보인다(자세한 내용은 kis_v.py의 관련 주석 참고).
        실전(Kis, TTTC0084R)에서 정상 동작하는지는 실전 계좌로 아직 검증하지 못했다.

        code가 주어지면 그 종목(pdno)만 걸러서 반환하고, None/빈 문자열이면 전체
        보유 미체결 주문을 반환한다.

        반환된 Order.krx_fwdg_ord_orgno는 응답의 ord_gno_brno(주문채번지점번호)를
        그대로 담은 값이다 — do_order()가 돌려주는 KRX_FWDG_ORD_ORGNO(한국거래소전송
        주문조직번호)와 같은 값일 것으로 보이지만(두 TR 모두 "이 주문을 낸 조직/지점
        번호"라는 같은 개념을 가리킴), KIS 공식 문서로 완전히 1:1 확인하지는 못했다 —
        do_order_cancel/do_order_modify에 넘기기 전에 한 번 검증해보는 걸 권장한다.

        ※ 연속조회(최대 50건/페이지, CTX_AREA_FK100/NK100)는 아직 구현하지 않았다
        — 미체결 주문이 50건을 넘으면 뒤쪽 페이지는 조회되지 않는다.
        """
        header = self.headers.copy()
        header["tr_id"] = tr_id
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            # 조회구분1/2의 정확한 코드 의미는 공식 문서로 확인 못 했다 — KIS 공식
            # 체크 예제(chk_inquire_psbl_rvsecncl.py)가 실제로 쓰는 값을 그대로 썼다.
            "INQR_DVSN_1": "1",
            "INQR_DVSN_2": "0",
            "CTX_AREA_FK100": "",
            "CTX_AREA_NK100": ""
        }
        res = self._throttled_request("GET", f"{self.DOMAIN}/{self.INQUIRE_PSBL_RVSECNCL}",
                                       headers=header, params=param, log_tag="Kis.get_order_status")

        if res.get('rt_cd') != "0":
            raise self._query_failure(res, "get_order_status")

        orders = []
        for o in res.get('output', []):
            if code and o.get('pdno') != code:
                continue
            sll_buy = o.get('sll_buy_dvsn_cd')  # 00:전체 01:매도 02:매수
            if sll_buy == "01":
                order_flag = finestock.ORDER_FLAG.SELL
            elif sll_buy == "02":
                order_flag = finestock.ORDER_FLAG.BUY
            else:
                order_flag = finestock.ORDER_FLAG.VIEW
            orders.append(finestock.Order(
                o.get('pdno', code), o.get('prdt_name', ''), int(o.get('ord_unpr') or 0),
                int(o.get('ord_qty') or 0), order_flag, o.get('odno', ''), o.get('ord_tmd'),
                krx_fwdg_ord_orgno=o.get('ord_gno_brno')))
        return orders

    # --- 결제 기준 매매내역 ----------------------------------------------------
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """주문체결조회와 기간별매매손익현황조회(TTTC8715R)를 합쳐 결제일이 frdate~todate인 국내주식 매매를 받는다.

        KIS는 국내주식 거래 원장 API를 제공하지 않는다(2026-12-29 공식 포털·예제 확인). 그래서 다른 증권사와 다르다.
        - 한 행은 **체결일·종목·매매구분별 합계**다. price는 평균단가이고 거래번호, 예수금, 잔고수량은 없다.
        - trade_date가 증권사의 값이고 settle_date는 KIS 일봉의 거래일로 2거래일 뒤를 계산한 값이다.
        - 수량은 두 자료가 같아야 하고 다르면 FinestockIncompleteHistoryError다. 비용 자료에 없는 매매는 fee와 tax를
          0이 아니라 None으로 두고 경고한다.
        2026-12-29 실계좌로 확인한 것: 매매일 3일의 수량이 일치했고, 하루는 매수·매도 수수료와 세금이 앱과 같았다.
        확인하지 못한 것: 매수만 한 날이 비용 자료에 나오는지, 0원이 아닌 수수료가 맞게 오는지(본 값은 모두 0원이었다).
        """
        return self._collect_trade_history(frdate, todate, code, order_flag)

    def _trade_history_rows(self, frdate, todate, first):
        """결제일 구간을 체결일 구간으로 바꿔 조회하고 완성된 TradeHistory 목록을 돌려준다."""
        today = datetime.now(self._KST).strftime("%Y%m%d")
        if frdate > today:
            return []
        with self._history_page(0 if first else 1):
            days = self._read_trading_days(frdate, min(todate, today))
        settles = dict(zip(days, days[self._SETTLEMENT_DAYS:]))  # 체결일 -> 결제일. 아직 결제 전인 날은 없다
        settles = {day: settle for day, settle in settles.items() if frdate <= settle <= todate}
        if not settles:
            if not days:
                raise finestock.FinestockIncompleteHistoryError("KIS get_trade_history: no trading days were returned")
            return []
        start, end = min(settles), max(settles)
        with self._history_page(1):
            trades = self._filled_totals(start, end)
            costs = self._period_costs(start, end)

        records, missing = [], 0
        for (day, code), sides in sorted(trades.items()):
            if day not in settles:
                raise finestock.FinestockIncompleteHistoryError("KIS get_trade_history: a trade is not on a trading day")
            cost = costs.pop((day, code), None)
            if cost is None:
                missing += len(sides)
            elif any(cost["qty"][side] != sides.get(side, (0,))[0] for side in cost["qty"]):
                raise finestock.FinestockIncompleteHistoryError(
                    "KIS get_trade_history: filled quantities differ between the order history and the cost data")
            split = self._split_costs(day, code, sides, cost)
            for side, (qty, amount, name) in sides.items():
                fee, tax = split[side]
                records.append(finestock.TradeHistory(
                    settle_date=settles[day], code=code, name=name, order_flag=side,
                    trade_type="/".join(sorted(cost["kinds"])) if cost else "", qty=float(qty), price=amount / qty,
                    amount=float(amount), trade_date=day, settle_date_estimated=True, fee=fee, tax=tax))
        if any(any(cost["qty"].values()) for cost in costs.values()):
            raise finestock.FinestockIncompleteHistoryError(
                "KIS get_trade_history: the cost data has trades that are not in the order history")
        if missing:
            self._trade_history_warning(f"비용 자료에 없는 매매가 {missing}건 있습니다. 수수료와 세금을 None으로 둡니다")
        return records

    @staticmethod
    def _trade_history_record(row):
        return row

    def _filled_totals(self, start, end):
        """{(체결일, 종목): {매매구분: (수량, 금액, 종목명)}}. 주문조회 TR이 갈리는 3개월 경계에서 나눠 부른다."""
        cutoff = self._months_ago(date.today(), 3)
        before = (cutoff - timedelta(days=1)).strftime("%Y%m%d")
        cutoff = cutoff.strftime("%Y%m%d")
        parts = [(start, before), (cutoff, end)] if start < cutoff <= end else [(start, end)]
        totals = {}
        for part in parts:
            for order in self.get_order_history(*part, filled=True):
                if not order.filled_qty:
                    continue
                if order.order_flag is None:
                    raise finestock.FinestockIncompleteHistoryError("KIS get_trade_history: an order has an unknown side")
                sides = totals.setdefault((order.order_date, order.code), {})
                qty, amount, _ = sides.get(order.order_flag, (0, 0, ""))
                sides[order.order_flag] = (qty + order.filled_qty, amount + order.filled_amt, order.name)
        return totals

    def _period_cost_pages(self, start, end, code=""):
        header = {**self.headers, "tr_id": self._PERIOD_TRADE_PROFIT_TR_ID}
        pages = self._fetch_pages(f"{self.DOMAIN}/{self.INQUIRE_PERIOD_TRADE_PROFIT}", header, {
            "CANO": self.account_num, "ACNT_PRDT_CD": self.account_num_sub, "SORT_DVSN": "01",  # 과거 순
            "INQR_STRT_DT": start, "INQR_END_DT": end, "CBLC_DVSN": "00", "PDNO": code,
            "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""}, f"{self.api_type}.get_trade_history")
        if pages[0].get("rt_cd") != "0":
            raise self._query_failure(pages[0], "get_trade_history")
        return pages

    def _cost_number(self, row, key):
        return self._pnl_number(row, key, label="KIS trade cost")

    def _period_costs(self, start, end):
        """{(체결일, 종목): {"qty": {매매구분: 수량}, "fee", "tax", "kinds"}}. 신용처럼 여러 행이면 합친다."""
        costs = {}
        for page in self._period_cost_pages(start, end):
            if not isinstance(page.get("output1"), list):
                raise finestock.FinestockIncompleteHistoryError("KIS trade cost response has no output1 list")
            for row in page["output1"]:
                key = (str(row.get("trad_dt") or "").strip(), str(row.get("pdno") or "").strip())
                if not all(key):
                    raise finestock.FinestockIncompleteHistoryError("KIS trade cost response is missing trad_dt or pdno")
                cost = costs.setdefault(key, {"qty": {finestock.ORDER_FLAG.BUY: 0, finestock.ORDER_FLAG.SELL: 0},
                                              "fee": 0, "tax": 0, "kinds": set()})
                cost["qty"][finestock.ORDER_FLAG.BUY] += self._cost_number(row, "buy_qty")
                cost["qty"][finestock.ORDER_FLAG.SELL] += self._cost_number(row, "sll_qty")
                cost["fee"] += self._cost_number(row, "fee")
                cost["tax"] += self._cost_number(row, "tl_tax")
                cost["kinds"].update(filter(None, [str(row.get("trad_dvsn_name") or "").strip()]))
        return costs

    def _split_costs(self, day, code, sides, cost):
        """{매매구분: (수수료, 세금)}. 하루에 사고판 종목은 그 날짜와 종목만 다시 조회해 매수·매도 합계로 나눈다."""
        if cost is None:
            return {side: (None, None) for side in sides}
        if len(sides) == 1 or not (cost["fee"] or cost["tax"]):
            return {side: (cost["fee"], cost["tax"]) for side in sides}
        with self._history_page(1):
            total = self._period_cost_pages(day, day, code)[-1].get("output2")
        total = total[0] if isinstance(total, list) and total else total
        if not isinstance(total, dict):
            raise finestock.FinestockIncompleteHistoryError("KIS trade cost response has no output2")
        number = lambda key: self._cost_number(total, key)
        split = {finestock.ORDER_FLAG.BUY: (number("buy_fee_smtl"), number("buy_tax_smtl")),
                 finestock.ORDER_FLAG.SELL: (number("sll_fee_smtl"), number("sll_tltx_smtl"))}
        if tuple(map(sum, zip(*split.values()))) != (cost["fee"], cost["tax"]):
            raise finestock.FinestockIncompleteHistoryError("KIS trade cost totals do not match the daily row")
        return split
