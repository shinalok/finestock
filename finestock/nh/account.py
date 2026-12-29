"""NH 잔고·보유종목·주문내역·실현손익 조회. Nh 클래스가 상속해 쓴다."""
from decimal import Decimal, InvalidOperation

import finestock


class NhAccount:
    # ------------------------------------------------------------------
    # 계좌
    # ------------------------------------------------------------------
    def get_balance(self, cts="", cts_flag=""):
        input_0 = {
            "act_no": self._act_no(),
            "bnc_bse_cd": "1",  # 1:주식관련 총 평가(체결기준) 5:주식잔고평가(현재가기준)
            "ltg_aot_dit_cd": "1",  # 1:상장종목 9:전체
            "aet_bse": "1",  # 1:순자산 2:총자산
            "qut_dit_cd": "UNT",  # UNT/KRX/NXT
            "aly_qut_cd": "1",  # 1:정규장 2:전체장
        }
        # 연속조회는 body가 아니라 요청 헤더의 cts(연속거래키)/cts_flag(Y)로 이어받는다.
        extra_headers = {"cts": cts, "cts_flag": "Y"} if cts_flag == "Y" else None
        res = self._post(self.BALANCE, input_0, extra_headers)
        # 이 TR은 "성공"에 해당하는 rsp_cd가 하나로 고정돼 있지 않다 — 실제로 확인된 것만도
        # '00218'(연속조회 데이터 더 있음, rsp_msg: "계속 조회시 다음(연속조회) 버튼을 누르시기
        # 바랍니다.")과 '00166'(마지막 페이지, rsp_msg: "조회가 완료되었습니다.") 둘 다 정상
        # 응답이었다. rsp_cd를 화이트리스트로 고정하는 대신 Output_0가 실제로 왔는지(게이트웨이
        # 오류는 'IGW...' 코드로 오고 Output_0가 없다)로 성공 여부를 판단한다.
        if 'Output_0' not in res:
            raise self._query_failure(res, "get_balance")

        data = res.get('Output_0', {})
        holds = []
        for h in res.get('Output_1', []):
            # 잔량수량은 체결이 반영된 계좌 보유 수량이다. 전량 매도 후 0도 유효하다.
            try:
                qty = Decimal(str(h.get('rsdl_qty')))
            except InvalidOperation:
                qty = None
            if qty is None or not qty.is_finite() or qty < 0 or qty != qty.to_integral_value():
                raise finestock.FinestockAPIError(
                    f"NH get_balance: missing or invalid rsdl_qty for {h.get('iem_cd')}",
                    status_code=self.last_status_code,
                )
            eal_amt = int(float(h.get('eal_amt') or 0))
            eal_pls_amt = int(float(h.get('eal_pls_amt') or 0))
            holds.append(finestock.Hold(h['iem_cd'], h['iem_nm'], int(float(h['phs_pr'])),
                                        int(qty), eal_amt - eal_pls_amt,
                                        eal_amt))

        # Output_1은 페이지당 최대 10건 — 응답 헤더에 다음 페이지가 있다는 cts_flag=Y와
        # 연속거래키(cts)가 내려오면 이어서 조회해 보유종목을 전부 모은다. 순자산금액/
        # 총평가손익 등 계좌 합계 필드는 "보유한 잔고를 모두 조회한 이후"의 마지막 페이지
        # 응답에만 정상 값이 채워지므로(공식 문서 기재) 그 페이지의 Output_0을 쓴다.
        resp_headers = getattr(self._last_response, 'headers', {}) or {}
        next_cts = resp_headers.get('cts')
        next_cts_flag = resp_headers.get('cts_flag')
        if next_cts_flag == "Y" and next_cts:
            next_account = self.get_balance(next_cts, "Y")
            return finestock.Account(self.account_num, self.account_num_sub, next_account.deposit,
                                     next_account.next_deposit, next_account.pay_deposit,
                                     holds + next_account.hold, next_account.withdrawable,
                                     cash_orderable=next_account.cash_orderable,
                                     holdings_complete=next_account.holdings_complete,
                                     deposit_reported=next_account.deposit_reported)

        withdrawable = data.get('drn_pbl_amt')  # 출금가능금액
        cash_orderable = data.get('orr_pbl_amt4')  # 100% 주문가능금액. orr_pbl_amt2·3은 증거금률 30%·40% 기준이다
        return finestock.Account(self.account_num, self.account_num_sub, int(data.get('dca', 0)),
                                 int(data.get('nxt_dd_dca', 0)), int(data.get('nxt2_dd_dca', 0)), holds,
                                 int(float(withdrawable)) if withdrawable not in (None, '') else None,
                                 cash_orderable=int(float(cash_orderable)) if cash_orderable not in (None, '') else None,
                                 holdings_complete=False if next_cts_flag == "Y" else None,
                                 deposit_reported=data.get("dca") not in (None, ""))

    _ASSET_MAX_PAGES = 100

    def get_total_asset(self):
        """투자계좌자산현황조회(assetStatus)의 총자산과 순자산. 시가평가, 통합시세, 정규장 기준이다.

        실계좌에서 총자산은 주식 평가금액 + D+2 예수금 + 원화환산 외화예수금, 순자산은 총자산 - 융자금액이었다(2026-12-29).
        합계는 마지막 페이지에만 오고 앞 페이지에는 0으로 온다. 그래서 끝까지 이어받고, 이어받지 못하면 예외를 낸다.
        """
        input_0 = {
            "act_no": self._act_no(),
            "eal_aly_cd": "2",  # 1:장부가평가 2:시가평가
            "aet_bse": "1",  # 1:순자산 2:총자산. 두 값 모두 어느 쪽이든 같게 온다(2026-12-29 실측)
            "qut_dit_cd": "UNT",  # UNT/KRX/NXT
            "aly_qut_cd": "1",  # 1:정규장 2:전체장
        }
        extra, seen = None, set()
        for page in range(self._ASSET_MAX_PAGES):
            response, res = self._post_response(self.ASSET_STATUS, input_0, extra)
            if response.status_code != 200 or not isinstance(res.get("Output_0"), dict):
                raise self._query_failure(res, f"get_total_asset page {page + 1}")
            if response.headers.get("cts_flag") != "Y":
                break
            key = response.headers.get("cts")
            if not key or key in seen:
                raise finestock.FinestockAPIError(
                    "NH get_total_asset: server announced more pages but gave no new continuation key")
            seen.add(key)
            extra = {"cts": key, "cts_flag": "Y"}
        else:
            raise finestock.FinestockAPIError(f"NH get_total_asset: more than {self._ASSET_MAX_PAGES} pages")
        row = res["Output_0"]
        total, net = self._asset_amount(row, "tot_aet_amt"), self._asset_amount(row, "nas_amt")
        parts = ("tot_eal_amt", "nxt2_dd_dca", "krw_tsl_fc_dca")
        if not total and any(self._asset_amount(row, key) for key in parts if row.get(key) not in (None, "")):
            raise finestock.FinestockAPIError("NH get_total_asset: total is 0 although the account has assets")
        return finestock.TotalAsset(total, net, "ALL", "assetStatus.tot_aet_amt")

    def get_holds(self):
        balance = self.get_balance()
        return balance.hold if balance else []

    def _history_record(self, row, day):
        req = self._history_required
        name = str(row.get("sby_dit_cd_nm") or "")
        side = finestock.ORDER_FLAG.BUY if "매수" in name else finestock.ORDER_FLAG.SELL if "매도" in name else None
        try:
            filled_qty = int(req(row, "tot_cns_qty"))
            org_no = int(str(row.get("org_itg_orr_no") or 0).strip() or "0")
            order_qty = int(req(row, "orr_qty"))
            remain_qty = int(req(row, "ny_cns_qty"))
            canceled_qty = int(req(row, "can_qty"))
            fully_canceled = (not org_no and remain_qty == 0 and filled_qty >= 0 and canceled_qty > 0
                              and filled_qty + canceled_qty == order_qty)
            return finestock.OrderRecord(
                order_date=day.strftime("%Y%m%d"), order_num=str(int(req(row, "itg_orr_no"))),
                code=req(row, "iem_cd"), name=str(row.get("iem_nm") or "").strip(), order_flag=side,
                order_price=int(float(req(row, "orr_pr"))), order_qty=order_qty,
                filled_qty=filled_qty, filled_amt=int(float(req(row, "cns_amt"))),
                remain_qty=remain_qty, canceled=canceled_qty > 0,
                rejected_qty=0, order_time="",  # 행에 주문시각이 없다
                orig_order_num=str(org_no) if org_no else "",
                avg_price=float(req(row, "cns_avg_uit_pr")) if filled_qty else None, branch_no="",
                canceled_qty=canceled_qty, cancel_confirmed=True if fully_canceled else None)
        except ValueError as e:
            raise finestock.FinestockIncompleteHistoryError(f"NH order history response has a malformed number: {e}") from None

    def _history_day(self, day, filled):
        """주식일별주문체결조회로 하루치를 연속조회(cts/cts_flag 헤더)로 끝까지 받아 Output_0 행 목록으로 돌려준다."""
        input_0 = {
            "orr_dt": day.strftime("%Y%m%d"),
            "act_no": self._act_no(),
            "orr_mkt_cd": "00",  # 전체
            "ost_cns_dit": {None: "0", True: "1", False: "2"}[filled],  # 0 전체 / 1 체결 / 2 미체결
        }
        rows, seen, extra = [], set(), None
        for page in range(self._HISTORY_MAX_PAGES):
            with self._history_page(page):
                response, res = self._post_response(self.ORDER_HISTORY, input_0, extra)
                headers = response.headers
                if response.status_code != 200:
                    raise self._query_failure(res, f"get_order_history page {page + 1}")
                if "Output_0" not in res:
                    msg = str(res.get("rsp_msg") or "")
                    code = str(res.get("rsp_cd") or "")
                    empty = (not page and code and not code.startswith("IGW")
                             and any(marker in msg for marker in self._HISTORY_EMPTY_MARKERS))
                    if empty and headers.get("cts_flag") != "Y":
                        return []
                    if empty:
                        raise finestock.FinestockIncompleteHistoryError("Empty NH history announces another page")
                    raise self._query_failure(res, f"get_order_history page {page + 1}")
            block = res["Output_0"]
            rows.extend(block if isinstance(block, list) else [block])
            cts = str(headers.get("cts") or "").strip()
            if headers.get("cts_flag") != "Y":
                return rows
            if not cts or cts in seen:
                raise finestock.FinestockIncompleteHistoryError(
                    "NH get_order_history: server announced more pages but gave no new continuation key")
            seen.add(cts)
            extra = {"cts": cts, "cts_flag": "Y"}
        raise finestock.FinestockIncompleteHistoryError(
            f"NH get_order_history: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    def get_order_history(self, frdate, todate, code="", order_flag=None, filled=None, order_num=""):
        """주식일별주문체결조회(dailyOrderExecution)로 frdate~todate의 주문과 누적 체결을 받는다.

        TR이 주문일 하루만 받으므로 주말을 뺀 날짜마다 한 번씩(연속조회 포함) 호출한다. 기간은 31일까지다.
        filled만 서버 조건(ost_cns_dit)이고, 종목·매매구분·주문번호는 받은 뒤 거른다.
        연속조회가 이어지지 않거나 필수 필드가 비면 빈 값으로 채우지 않고 FinestockAPIError, 조회 실패도 예외다.

        주의: order_num은 **통합주문번호(itg_orr_no)** 다. do_order가 돌려주는 시장주문번호(mkt_orr_no)와
        연결하는 시장주문번호는 조회 응답에 없다. 주문의 동일성을 확인하려면 별도로 확보한 통합주문번호가 필요하다.
        그 밖의 차이: order_time은 행에 없어 빈 문자열, order_flag는
        매매구분명(sby_dit_cd_nm)의 "매수"/"매도"로 해석(못 읽으면 None), canceled는 취소수량(can_qty)>0,
        rejected_qty는 항상 0. 필드 대응은 문서 기준이며 실계정 응답으로는 확인하지 못했다.
        """
        return self._collect_order_history(
            frdate, todate, lambda day: self._history_day(day, filled), self._history_record,
            code=code, order_flag=order_flag, order_num=order_num)

    # --- 기간별 실현손익 ------------------------------------------------------
    def get_realized_pnl(self, frdate, todate, code=""):
        """종목별실현손익현황조회(common tradingPnl)로 frdate~todate의 국내주식 종목별 실현손익을 원화로 받는다.

        이 TR은 기간 전체를 종목별로 합산해 주므로 매매일자가 없다 — RealizedPnl.date는 ""다. 기간 안에 매도가
        없던 종목(매도수량 0)은 실현손익이 아니라 제외한다. code는 받은 뒤 거른다(모의는 서버 조건이 듣지 않는다).
        pnl은 실현손익(rzt_pls_amt)으로 **수수료와 세금을 모두 뺀 값**이다. fee는 둘을 합친 제비용(sdr_xps1)이고
        따로 나눠 주지 않아 tax는 None이다. NH는 수수료율을 가정해 계산하므로 실제와 다를 수 있다고 안내한다.
        buy_price는 기간 중 매수단가(byn_uit_pr)가 아니라 판 주식의 취득단가다: (매도금액 - 매매손익) / 매도수량.
        연속조회(cts/cts_flag)는 끝까지 따라가고, 이어받을 수 없거나 필수 필드가 비면 FinestockAPIError다.

        예전 주소(krstock tradingPnl)는 2026-12-20에 없어졌고 그 pnl은 세금을 빼기 전 값이었다. 2026-12-24
        실계좌와 모의 응답의 모든 행에서 rzt_pls_amt = sby_pls_amt - sdr_xps1임을 확인했다.
        """
        start, end = self._pnl_range(frdate, todate)
        input_0 = {"act_no": self._act_no(), "iqr_sta_dt": start.strftime("%Y%m%d"), "iqr_end_dt": end.strftime("%Y%m%d"),
                   "bnc_tp_cd": "0",  # 온주·소수점 전체
                   "dmt_ose_dit_cd": "1", "fc_sec_trd_nat_cd": "000",  # 국내
                   "iqr_dit": "2"}  # 원화 기준
        rows, seen, extra = [], set(), None
        for page in range(self._HISTORY_MAX_PAGES):
            res = self._post(self.TRADING_PNL, input_0, extra)
            what = "get_realized_pnl" if not page else f"get_realized_pnl page {page + 1}"
            if "Output_0" not in res:
                msg, rsp = str(res.get("rsp_msg") or ""), str(res.get("rsp_cd") or "")
                if not page and rsp and not rsp.startswith("IGW") and any(m in msg for m in self._HISTORY_EMPTY_MARKERS):
                    return []
                if "Output_1" in res and page:  # 뒷 페이지에 종목 행이 없으면 거기서 끝난 것으로 본다
                    break
                raise self._query_failure(res, what)
            block = res["Output_0"]
            rows.extend(block if isinstance(block, list) else [block])
            headers = getattr(self._last_response, "headers", {}) or {}
            cts = str(headers.get("cts") or "").strip()
            if headers.get("cts_flag") != "Y":
                break
            if not cts or cts in seen:
                raise finestock.FinestockAPIError(
                    "NH get_realized_pnl: server announced more pages but gave no new continuation key")
            seen.add(cts)
            extra = {"cts": cts, "cts_flag": "Y"}
        else:
            raise finestock.FinestockAPIError(
                f"NH get_realized_pnl: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

        records = []
        for row in rows:
            num = lambda key, required=True: self._pnl_number(row, key, required=required, label="NH realized pnl")
            if num("sll_dcp_cns_qty") <= 0:
                continue
            item_code = str(row.get("iem_cd") or "").strip()
            if not item_code:
                raise finestock.FinestockAPIError("NH realized pnl response is missing iem_cd")
            if code and item_code != code:
                continue
            fee = num("sdr_xps1", False)
            sell_qty, sell_amt, trade_pnl = num("sll_dcp_cns_qty"), num("sll_dcp_cns_amt"), num("sby_pls_amt", False)
            records.append(finestock.RealizedPnl(
                date="", code=item_code, name=str(row.get("iem_nm") or "").strip(), pnl=round(num("rzt_pls_amt")),
                sell_qty=round(sell_qty),
                buy_price=None if trade_pnl is None else (sell_amt - trade_pnl) / sell_qty,
                sell_price=num("sll_uit_pr", False), sell_amt=round(sell_amt), pnl_rate=num("rzt_pls_pft_rt", False),
                fee=None if fee is None else round(fee), tax=None))
        return records

    # --- 결제 기준 매매내역 ----------------------------------------------------
    _TRADE_HISTORY_CHUNK_DAYS = 31  # 한 페이지가 20행이라 1년이 100페이지를 넘을 수 있다
    _TRADE_HISTORY_EMPTY_CODE = "13578"  # 조회할 내역이 없습니다(실전, 2026-12-29)

    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """종합거래내역(common totalTransaction, HTS 8203)으로 결제일이 frdate~todate인 국내주식 매매를 받는다.

        2026-12-29 실계좌로 확인한 것: trd_dt는 결제일이다(주문체결조회와 3일치의 수량·금액이 일치). 실거래일자(ral_trd_dt)도
        같은 결제일이라 체결일로 쓰지 않고, trade_date는 NH 일봉의 거래일로 계산한다. 모의(NhV)는 일봉이 없어 None이다.
        수수료·세금은 종목·매매구분 묶음마다 한 행에만 있거나 0이다. 거래번호와 통화코드는 오지 않는다. 신용거래가
        섞여 있고 trade_type(적요)으로 구분한다. 하루씩 조회한 것과 한 번에 조회한 것의 내용과 순서가 같았다.
        1년(173페이지)을 끝까지 받아 달마다 하루씩 주문체결조회와 맞춰 종목·매매구분별 수량이 모두 같았다.
        확인하지 못한 것: 코스닥 매수와 NXT의 적요, 행이 묶이는 기준, 수수료가 확정 금액인지.
        응답의 상대고객성명과 받는계좌표시내용은 개인정보라 읽지 않는다.
        """
        return self._collect_trade_history(frdate, todate, code, order_flag)

    def _trade_history_rows(self, frdate, todate, first):
        input_0 = {"iqr_tp_cd": "1",  # 거래일자순
                   "iqr_rge_cd": "1", "act_no": self._act_no(), "iqr_sta_dt": frdate, "iqr_end_dt": todate,
                   "iem_llf_cd": "01", "act_trd_dtl_cd": "03"}  # 주식/ELW, 매매

        def send(page, extra):
            response, res = self._post_response(self.TRADE_HISTORY, input_0, extra or None)
            block, rsp = res.get("Output_0"), str(res.get("rsp_cd") or "")
            block = [block] if isinstance(block, dict) and block else block or []
            empty = rsp == self._TRADE_HISTORY_EMPTY_CODE or any(
                text in str(res.get("rsp_msg") or "") for text in ("완료", "마지막 자료"))
            if response.status_code != 200 or rsp.startswith("IGW") or (not block and not empty):
                raise self._query_failure(res, "get_trade_history")
            flag = str(response.headers.get("cts_flag") or "").strip()
            # 공식 안내: cts_flag 없이 응답코드로만 다음 페이지를 알리는 API도 있다
            more = flag == "Y" or (not flag and rsp in ("00165", "00218", "XA109"))
            return response, block, more

        rows = self._trade_history_pages(send, "cts_flag", "cts", first)
        if any(row.get("ral_trd_dt") and row["ral_trd_dt"] != row.get("trd_dt") for row in rows):
            self._trade_history_warning("실거래일자가 거래일자와 다른 행이 있습니다. 체결일인지 확인되지 않아 쓰지 않습니다")
        return rows

    def _trade_history_record(self, row):
        return self._make_trade_history(
            row, settle="trd_dt", code="iem_cd", name="iem_nm", side="sps_cd_krl_anm", trade_type="sps_cd_krl_anm",
            qty="trd_qty", price="trd_uit_pr", amount="trd_amt", fee="trd_orn_fee", tax="tax_sum", currency="cur_cd",
            deposit="trd_af_dca", balance="trd_af_bnc_qty", interest="int_amt", overdue="rvb_odu_fee")
