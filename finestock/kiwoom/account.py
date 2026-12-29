"""Kiwoom 잔고·보유종목·주문내역·실현손익 조회. Kiwoom 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock


class KiwoomAccount:
    def get_balance(self):
        url = f"{self.DOMAIN}/api/dostk/acnt"

        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "kt00001",
            "cont-yn": "N",
            "next-key": ""
        }

        params = {
            "qry_tp": "3" # 3: Estimated, 2: General
        }

        response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
        self._query_json(response, "get_balance")
        
        if response.status_code == 200:
            try:
                res = response.json()
                if res.get('rt_cd', '0') == '0' or res.get('return_code') == 0:
                    # Kiwoom REST API for account often puts fields at the root level
                    output = res.get('output', res)
                    # Placeholder mapping based on user example:
                    # entr: deposit (예수금)
                    # d1_entra: D+1 예수금
                    # d2_entra: D+2 예수금
                    # ord_alow_amt: 주문가능금액. 오늘 예수금에서 주식증거금을 뺀 값이라(2026-12-25 실계좌) D+2 결제를 반영하지 않는다
                    # 100stk_ord_alow_amt: 증거금 100% 종목 주문가능금액. 미수 없는 한도라 cash_orderable로 쓴다
                    
                    deposit = int(output.get('entr', '0'))
                    next_deposit = int(output.get('d2_entra', '0')) # D+2 is standard for "next deposit" in Korea
                    pay_deposit = int(output.get('ord_alow_amt', '0')) # Trade allowed amount
                    
                    withdrawable = output.get('pymn_alow_amt')  # 출금가능금액
                    number, _, reported = self._balance_account()
                    return finestock.Account(number, "", deposit, next_deposit, pay_deposit, [],
                                             int(withdrawable) if withdrawable is not None else None,
                                             cash_orderable=self._read_cash_orderable(output, "100stk_ord_alow_amt"),
                                             holdings_complete=False, deposit_reported=output.get("entr") not in (None, ""),
                                             account_num_reported=reported)
                else:
                    logger.error(f"[Kiwoom] Balance Error: {res.get('msg1')} {res.get('msg2')}")
            except Exception as e:
                raise finestock.FinestockAPIError(f"Kiwoom response could not be parsed: {e}") from e
        else:
             logger.error(f"[Kiwoom] HTTP Error: {response.status_code} {response.text}")
        return None

    def get_total_asset(self):
        """추정자산조회(kt00003)의 추정예탁자산. 국내주식 계좌 기준이고 순자산은 주지 않아 net이 None이다.

        보유 종목이 없는 계좌에서 D+2 예수금과 같았다(2026-12-29 실전·모의). 대출이 있을 때 이 값이 대출을 뺀 것인지는
        확인하지 못했다.
        """
        response = self._request("POST", f"{self.DOMAIN}/api/dostk/acnt", headers={
            "Content-Type": "application/json;charset=UTF-8", "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "kt00003", "cont-yn": "N", "next-key": ""}, data=json.dumps({"qry_tp": "0"}),  # 0: 상장폐지 종목 포함
            log_tag="Kiwoom.get_total_asset")
        res = self._query_json(response, "get_total_asset")
        return finestock.TotalAsset(self._asset_amount(res, "prsm_dpst_aset_amt"), None, "DOMESTIC_STOCK",
                                    "kt00003.prsm_dpst_aset_amt")

    def _fetch_account_number(self):
        """계좌번호조회(ka00001). 숫자 10자리이며 뒤 2자리는 키움의 계좌 분류값이다(2026-12-28 실전·모의 확인)."""
        response = self._request("POST", f"{self.DOMAIN}/api/dostk/acnt", headers={
            "Content-Type": "application/json;charset=UTF-8", "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka00001", "cont-yn": "N", "next-key": ""}, data="{}", log_tag="Kiwoom.account_number")
        number = str(self._query_json(response, "account number").get("acctNo") or "").strip()
        return number if number.isascii() and number.isdigit() else None

    def get_holds(self):
        """계좌평가잔고내역요청(kt00018)으로 보유종목을 받는다.

        다른 증권사와 같은 의미로 채운다: Hold.price=매입가(pur_pric), qty=보유수량(rmnd_qty), total=매입금액
        (pur_amt), eval=평가금액(evlt_amt, 현재가×수량으로 수수료·세금을 빼지 않은 값). 평가손익은 eval - total이다.
        (이전 구현은 kt00004로 total=평가금액, eval=평가손익을 넣어 다른 증권사와 의미가 달랐다.)

        조회구분은 합산(qry_tp=1)이지만 신용구분·대출일이 다른 줄로 같은 종목이 여러 번 오면 수량·매입금액·평가금액을
        합치고 매입가는 매입금액/수량(소수점 버림)으로 다시 구한다(한 줄이면 증권사 값 그대로). 보유수량이 0인 줄은 제외한다. 연속조회(cont-yn/next-key)는
        끝까지 따라가며 이어받을 수 없거나 필수 필드가 비면 빈 값으로 채우지 않고 FinestockAPIError, 조회 실패도
        예외다(이전에는 빈 필드를 0으로 채웠다).

        문서 기준이며 실계정 응답으로는 확인하지 못했다. 국내거래소구분은 KRX다.
        """
        url = f"{self.DOMAIN}/api/dostk/acnt"
        body = json.dumps({"qry_tp": "1", "dmst_stex_tp": "KRX"})  # qry_tp 1:합산 2:개별
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "kt00018",
            "cont-yn": "N",
            "next-key": ""
        }
        rows, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            response = self._request("POST", url, headers=dict(header), data=body, log_tag="Kiwoom")
            res = self._query_json(response, "get_holds" if not page else f"get_holds page {page + 1}")
            page_rows = res.get("acnt_evlt_remn_indv_tot") or []
            if not isinstance(page_rows, list):
                raise finestock.FinestockAPIError("Kiwoom holds response has no acnt_evlt_remn_indv_tot list")
            rows.extend(page_rows)
            if response.headers.get("cont-yn") != "Y":
                break
            key = str(response.headers.get("next-key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockAPIError(
                    "Kiwoom get_holds: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["cont-yn"], header["next-key"] = "Y", key
        else:
            raise finestock.FinestockAPIError(
                f"Kiwoom get_holds: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

        merged = {}  # 종목코드 -> [이름, 수량, 매입금액, 평가금액, 매입가, 줄 수]
        for row in rows:
            num = lambda key: self._pnl_number(row, key, label="Kiwoom holds")
            code = str(row.get("stk_cd") or "").strip()
            if len(code) == 7 and code[0] in "AJQ":  # 접두어 1자리(A 주식 / J ELW / Q ETN) + 6자리
                code = code[1:]
            if not code:
                raise finestock.FinestockAPIError("Kiwoom holds response is missing stk_cd")
            qty = round(num("rmnd_qty"))
            if qty <= 0:
                continue
            entry = merged.setdefault(code, [str(row.get("stk_nm") or "").strip(), 0, 0, 0, round(num("pur_pric")), 0])
            entry[1] += qty
            entry[2] += round(num("pur_amt"))
            entry[3] += round(num("evlt_amt"))
            entry[5] += 1
        return [finestock.Hold(code, name, price if lines == 1 else int(pur_amt / qty), qty, pur_amt, evlt_amt)
                for code, (name, qty, pur_amt, evlt_amt, price, lines) in merged.items()]

    def _history_record(self, row, day):
        req = self._history_required
        kind = str(row.get("io_tp_nm") or "")
        side = finestock.ORDER_FLAG.BUY if "매수" in kind else finestock.ORDER_FLAG.SELL if "매도" in kind else None
        code = req(row, "stk_cd")
        if len(code) == 7 and code[0] in "AJQ":  # 접두어 1자리(A 주식 / J ELW / Q ETN) + 6자리
            code = code[1:]
        origin = str(row.get("ori_ord") or "").strip()
        try:
            filled_qty = int(req(row, "cntr_qty"))
            fill_price = int(req(row, "cntr_uv"))
            return finestock.OrderRecord(
                order_date=day.strftime("%Y%m%d"), order_num=req(row, "ord_no"), code=code,
                name=str(row.get("stk_nm") or "").strip(), order_flag=side,
                order_price=int(req(row, "ord_uv")), order_qty=int(req(row, "ord_qty")),
                filled_qty=filled_qty, filled_amt=filled_qty * fill_price, remain_qty=int(req(row, "ord_remnq")),
                canceled="취소" in f"{row.get('mdfy_cncl') or ''}{row.get('acpt_tp') or ''}",
                rejected_qty=0, order_time=req(row, "ord_tm").replace(":", ""),  # HH:mm:ss -> HHMMSS
                orig_order_num=origin if origin.strip("0") else "",
                avg_price=float(fill_price) if filled_qty else None, branch_no="")
        except ValueError as e:
            raise finestock.FinestockIncompleteHistoryError(f"Kiwoom order history response has a malformed number: {e}") from None

    def _history_day(self, day, code, order_flag, filled):
        """kt00007로 하루치를 연속조회(cont-yn/next-key)로 끝까지 받아 acnt_ord_cntr_prps_dtl 행 목록으로 돌려준다."""
        url = f"{self.DOMAIN}/api/dostk/acnt"
        body = json.dumps({
            "ord_dt": day.strftime("%Y%m%d"),
            "qry_tp": {None: "1", True: "4", False: "3"}[filled],  # 1 주문순(전체) / 4 체결내역만 / 3 미체결
            "stk_bond_tp": "1",  # 주식
            "sell_tp": {None: "0", finestock.ORDER_FLAG.SELL: "1", finestock.ORDER_FLAG.BUY: "2"}[order_flag],
            "stk_cd": code or "",
            "fr_ord_no": "",
            "dmst_stex_tp": "%",  # 전체(KRX/NXT/SOR)
        })
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "kt00007",
            "cont-yn": "N",
            "next-key": "",
        }
        rows, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            with self._history_page(page):
                response = self._request("POST", url, headers=dict(header), data=body, log_tag="Kiwoom")
                res = self._query_json(response, f"get_order_history page {page + 1}")
            block = res.get("acnt_ord_cntr_prps_dtl")
            if block is None and (not page and response.headers.get("cont-yn") != "Y"
                                  and str(res.get("return_code")) == "0"):
                block = []
            if not isinstance(block, list):
                raise finestock.FinestockIncompleteHistoryError("Invalid Kiwoom order history block")
            rows.extend(block)
            if response.headers.get("cont-yn") != "Y":
                return rows
            key = str(response.headers.get("next-key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockIncompleteHistoryError(
                    "Kiwoom get_order_history: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["cont-yn"], header["next-key"] = "Y", key
        raise finestock.FinestockIncompleteHistoryError(
            f"Kiwoom get_order_history: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    def get_order_history(self, frdate, todate, code="", order_flag=None, filled=None, order_num=""):
        """계좌별주문체결내역상세(kt00007)로 frdate~todate의 주문과 누적 체결을 받는다.

        TR이 주문일 하루만 받으므로 주말을 뺀 날짜마다 한 번씩(연속조회 포함) 호출한다. 기간은 31일까지다.
        filled/order_flag/code는 서버 조건(qry_tp/sell_tp/stk_cd)으로 보내고 받은 뒤 한 번 더 거른다.
        국내거래소구분은 전체(%)다. 연속조회가 이어지지 않거나 필수 필드가 비면 빈 값으로 채우지 않고
        FinestockAPIError, 조회 실패도 예외다.

        해석 규칙(문서 기준이며 실계정 응답으로는 확인하지 못했다): order_flag는 주문구분명(io_tp_nm)의
        "매수"/"매도"(못 읽으면 None), filled_amt는 체결수량×체결단가(체결단가를 평균가로 본다),
        canceled는 정정취소(mdfy_cncl)·접수구분(acpt_tp)에 "취소"가 있는지, rejected_qty는 항상 0.
        order_num은 do_order와 같은 7자리 주문번호 문자열 그대로다. 모의(KiwoomV)에서 이 TR이 열려 있는지는 모른다.
        """
        return self._collect_order_history(
            frdate, todate, lambda day: self._history_day(day, code, order_flag, filled), self._history_record,
            code=code, order_flag=order_flag, order_num=order_num)

    # --- 기간별 실현손익 ------------------------------------------------------
    def _realized_pnl_record(self, row):
        num = lambda key, required=True: self._pnl_number(row, key, required=required, label="Kiwoom realized pnl")
        code = str(row.get("stk_cd") or "").strip()
        if not code:
            raise finestock.FinestockAPIError("Kiwoom realized pnl response is missing stk_cd")
        if len(code) == 7 and code[0] in "AJQ":  # 접두어 1자리(A 주식 / J ELW / Q ETN) + 6자리
            code = code[1:]
        day = str(row.get("dt") or "").strip()
        if len(day) != 8 or not day.isdigit():
            raise finestock.FinestockAPIError("Kiwoom realized pnl response has a malformed dt")
        fee, tax = num("tdy_trde_cmsn", False), num("tdy_trde_tax", False)
        return finestock.RealizedPnl(
            date=day, code=code, name=str(row.get("stk_nm") or "").strip(), pnl=round(num("tdy_sel_pl")),
            sell_qty=round(num("cntr_qty")), buy_price=num("buy_uv"), sell_price=num("cntr_pric"),
            pnl_rate=num("pl_rt", False), fee=None if fee is None else round(fee),
            tax=None if tax is None else round(tax))

    def get_realized_pnl(self, frdate, todate, code=""):
        """일자별종목별실현손익요청_기간(ka10073)으로 frdate~todate의 매도 실현손익을 받는다.

        행은 매매일자·종목별 매도 체결 단위이고 같은 값의 행이 여러 개일 수 있어(공식 예시도 그렇다) 중복을
        걸러내지 않는다. pnl은 당일매도손익(tdy_sel_pl)으로 수수료·세금을 뺀 값이다
        ((체결가-매입단가)×수량 - 수수료 - 세금). 실계정 응답 4행으로 확인했다(2026-11-19, 오차가 비용의 정확히 -1.0배). 연속조회(cont-yn/next-key)는 끝까지 따라가고, 이어받을 수
        없거나 필수 필드가 비면 FinestockAPIError다. 기간 제한은 문서에 없어 두지 않는다.

        실계정에서 조회·필드 대응을 확인했다. 모의(KiwoomV)에서 이 TR이 열려 있는지는 모른다.
        """
        start, end = self._pnl_range(frdate, todate)
        url = f"{self.DOMAIN}/api/dostk/acnt"
        body = json.dumps({"stk_cd": code or "", "strt_dt": start.strftime("%Y%m%d"), "end_dt": end.strftime("%Y%m%d")})
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "ka10073",
            "cont-yn": "N",
            "next-key": "",
        }
        records, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            response = self._request("POST", url, headers=dict(header), data=body, log_tag="Kiwoom")
            res = self._query_json(response, "get_realized_pnl" if not page else f"get_realized_pnl page {page + 1}")
            rows = res.get("dt_stk_rlzt_pl") or []
            if not isinstance(rows, list):
                raise finestock.FinestockAPIError("Kiwoom realized pnl response has no dt_stk_rlzt_pl list")
            records.extend(self._realized_pnl_record(row) for row in rows)
            if response.headers.get("cont-yn") != "Y":
                return [r for r in records if not code or r.code == code]
            key = str(response.headers.get("next-key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockAPIError(
                    "Kiwoom get_realized_pnl: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["cont-yn"], header["next-key"] = "Y", key
        raise finestock.FinestockAPIError(
            f"Kiwoom get_realized_pnl: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    # --- 결제 기준 매매내역 ----------------------------------------------------
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """위탁종합거래내역(kt00015)으로 결제일이 frdate~todate인 국내주식 매매를 받는다.

        2026-12-29 실계좌 16행으로 확인한 것: trde_dt는 결제일, cntr_dt는 체결일이다(체결일로 조회한 주문내역과 수량이 일치).
        그래서 trade_date는 계산하지 않은 원본이다. 거래번호(trde_no)가 있고 (결제일, 거래번호)는 겹치지 않았다.
        수수료는 여러 행 중 한 행에만 있거나 0이다. tax는 거래및농특세(trde_agri_tax)다. 유가금잔(vlbl_nowrm)이
        거래 후 잔고수량인지 확인하지 못해 after_qty는 None이다. 모의(KiwoomV)는 이 업무를 제공하지 않는다.
        """
        return self._collect_trade_history(frdate, todate, code, order_flag)

    def _trade_history_rows(self, frdate, todate, first):
        body = json.dumps({
            "strt_dt": frdate, "end_dt": todate, "tp": "3",  # 매매
            "stk_cd": "", "crnc_cd": "", "gds_tp": "1",  # 국내주식
            "frgn_stex_code": "", "dmst_stex_tp": "%", "qry_sort_tp": "2"})  # 전체 거래소, 과거순

        def send(page, extra):
            header = {"Content-Type": "application/json;charset=UTF-8",
                      "authorization": f"{self.token_type} {self.access_token}",
                      "api-id": "kt00015", "cont-yn": "N", "next-key": "", **extra}
            response = self._request("POST", f"{self.DOMAIN}/api/dostk/acnt", headers=header, data=body, log_tag="Kiwoom")
            res = self._query_json(response, "get_trade_history")
            block = res.get("trst_ovrl_trde_prps_array")
            if block is None and str(res.get("return_code")) == "0":
                block = []
            return response, block, response.headers.get("cont-yn") == "Y"

        rows = self._trade_history_pages(send, "cont-yn", "next-key", first)
        if any(str(row.get("orig_deal_no") or "").strip("0 ") for row in rows):
            self._trade_history_warning("원거래번호가 있는 행(정정·취소로 보임)이 있습니다. 합계에 겹쳐 들어가는지 확인이 필요합니다")
        return rows

    def _trade_history_record(self, row):
        day = str(row.get("cntr_dt") or "").strip()
        return self._make_trade_history(
            row, settle="trde_dt", code="stk_cd", name="stk_nm", side="io_tp_nm", trade_type="rmrk_nm",
            qty="trde_qty_jwa_cnt", price="trde_unit", amount="trde_amt", fee="cmsn", tax="trde_agri_tax",
            currency="crnc_cd", deposit="entra_remn", interest="int_ls_usfe", overdue="dly_sum", trade_no="trde_no",
            trade_date=day if len(day) == 8 and day.isdigit() and day.strip("0") else None)
