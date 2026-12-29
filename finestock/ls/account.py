"""LS 잔고·보유종목·주문내역·실현손익 조회. LS 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock


class LSAccount:
    def get_total_asset(self):
        """예탁자산총액(CSPAQ12200 DpsastTotamt)과 추정순자산(t0424 sunamt). 해외주식·선물옵션은 들어 있지 않다.

        두 조회의 계산 기준이 달라 조금 다를 수 있다(2026-12-29 모의: 보유 종목이 있을 때 0.01% 미만). 보유 종목이 한 페이지를
        넘으면 sunamt가 계좌 전체 값인지 확인하지 못해 경고를 남기고 net을 None으로 둔다.
        """
        def query(tr_cd, block, body):
            header = self.headers.copy()
            header["tr_cd"] = tr_cd
            response = self._request("POST", f"{self.DOMAIN}/{self.ACCOUNT}", headers=header,
                                     data=json.dumps({block: body}), log_tag="LS.get_total_asset")
            return response, self._json(response)

        _, res = query("CSPAQ12200", "CSPAQ12200InBlock1", {"BalCreTp": "0"})
        total = self._asset_amount(self._query_block(res, "CSPAQ12200OutBlock2", "get_total_asset", ok="00136"),
                                   "DpsastTotamt")
        response, res = query("t0424", "t0424InBlock",
                              {"prcgb": "", "chegb": "", "dangb": "", "charge": "", "cts_expcode": ""})
        summary = self._query_block(res, "t0424OutBlock", "get_total_asset")
        net = self._asset_amount(summary, "sunamt")
        if response.headers.get("tr_cont") == "Y" or str(summary.get("cts_expcode") or "").strip():
            logger.warning(f"[{self.api_type}.get_total_asset] 보유 종목이 한 페이지를 넘어 추정순자산이 계좌 전체 값인지 "
                           "알 수 없습니다. net을 None으로 둡니다")
            net = None
        return finestock.TotalAsset(total, net, "DOMESTIC_STOCK", "CSPAQ12200.DpsastTotamt")

    def get_balance(self):
        url = f"{self.DOMAIN}/{self.ACCOUNT}"
        header = self.headers.copy()
        header["tr_cd"] = "CSPAQ12200"

        body = {
            "CSPAQ12200InBlock1": {
                "BalCreTp": "0",
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        data1 = self._query_block(res, "CSPAQ12200OutBlock1", "get_balance", ok="00136")
        account = data1['AcntNo']
        account_num = account[:-2]
        account_num_sub = account[-2:]
        data2 = self._query_block(res, "CSPAQ12200OutBlock2", "get_balance", ok="00136")
        holds, complete = self._get_hold_page()
        withdrawable = data2.get("MnyoutAbleAmt")  # 출금가능금액
        # 미수불가주문가능금액. 현금주문가능금액(MnyOrdAbleAmt)은 이보다 크게 올 수 있다(2026-12-25 실계좌 약 0.2%)
        cash_orderable = self._read_cash_orderable(data2, "RcvblUablOrdAbleAmt")
        return finestock.Account(account_num, account_num_sub, int(data2["Dps"]), int(data2["D1Dps"]),
                                 int(data2["D2Dps"]), holds,
                                 int(withdrawable) if withdrawable is not None else None,
                                 cash_orderable=cash_orderable,
                                 holdings_complete=complete, account_num_reported=True)

    def get_holds(self):
        return self._get_hold_page()[0]

    def _get_hold_page(self):
        url = f"{self.DOMAIN}/{self.ACCOUNT}"
        header = self.headers.copy()
        header["tr_cd"] = "t0424"

        body = {
            "t0424InBlock": {
                "prcgb": "",
                "chegb": "",
                "dangb": "",
                "charge": "",
                "cts_expcode": ""
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        data = self._query_block(res, "t0424OutBlock1", "get_holds")
        holds = []
        for hold in data:
            holds.append(
                finestock.Hold(hold['expcode'], hold['hname'], int(hold['pamt']), int(hold['janqty']), int(hold['mamt']), int(hold['appamt'])))
        continuation = response.headers.get("tr_cont")
        summary = res.get("t0424OutBlock") or {}
        key = str(summary.get("cts_expcode") or "").strip()
        complete = None
        if continuation == "Y" or key:
            complete = False
        elif continuation == "N" or (continuation == "0" and "cts_expcode" in summary):
            complete = True
        return holds, complete

    def get_orderable(self, code, price, order_type="limit"):
        """매수가능조회(CSPBQ00200)로 code를 price에 살 때의 주문가능금액·수량을 돌려준다.

        TR: CSPBQ00200 (현물계좌증거금률별주문가능수량조회).
        orderable_amt/orderable_qty는 현금 기준 주문가능금액·수량이고 cash는 현금주문가능금액(MnyOrdAbleAmt)이다.
        order_type은 'limit'(기본) 또는 'market'을 지원하며, limit인데 price<=0이면 ValueError.
        """
        if order_type not in (None, "limit", "market"):
            raise ValueError(f"order_type must be None, 'limit' or 'market': {order_type!r}")
        if (order_type == "limit" or order_type is None) and price <= 0:
            raise ValueError("limit order requires price > 0")

        url = f"{self.DOMAIN}/{self.ACCOUNT}"
        header = self.headers.copy()
        header["tr_cd"] = "CSPBQ00200"

        req_price = 0 if order_type == "market" else price
        body = {
            "CSPBQ00200InBlock1": {
                "BnsTpCode": "2",  # 2: 매수
                # 실전은 A가 붙은 코드만 받는다(없으면 02692). 모의는 둘 다 받는다(2026-12-24 확인).
                "IsuNo": f"A{code}" if len(str(code)) == 6 else code,
                "OrdPrc": req_price,
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS.get_orderable")
        res = self._json(response)

        out1 = res.get("CSPBQ00200OutBlock1")
        out2 = res.get("CSPBQ00200OutBlock2")
        if not out1 and not out2:
            raise self._query_failure(res, "get_orderable")

        merged = {}
        if isinstance(out2, dict):
            merged.update(out2)
        elif isinstance(out2, list) and out2 and isinstance(out2[0], dict):
            merged.update(out2[0])
        if isinstance(out1, dict):
            merged.update(out1)

        def number(key, required=True):
            value = merged.get(key)
            if value is None or str(value).strip() == "":
                if required:
                    raise finestock.FinestockAPIError(f"LS orderable response is missing {key}")
                return None
            try:
                return int(float(value))
            except ValueError:
                raise finestock.FinestockAPIError(f"LS orderable response has non-numeric {key}: {value!r}")

        cash = number("MnyOrdAbleAmt", required=True)
        orderable_qty = number("OrdAbleQty", required=True)
        orderable_amt = number("OrdAbleAmt", required=False)
        if orderable_amt is None:
            orderable_amt = cash

        max_amt = number("TotOrdAbleAmt", required=False) or number("SubstOrdAbleAmt", required=False)
        max_qty = number("TotOrdAbleQty", required=False)

        return finestock.Orderable(
            code=code,
            price=price,
            cash=cash,
            orderable_amt=orderable_amt,
            orderable_qty=orderable_qty,
            max_amt=max_amt,
            max_qty=max_qty,
        )

    def get_order_status(self, code):
        url = f"{self.DOMAIN}/{self.ACCOUNT}"
        header = self.headers.copy()
        header["tr_cd"] = "t0425"
        body = {
            "t0425InBlock": {
                "expcode": code,
                "chegb": "0",
                "medosu": "0",
                "sortgb": "2",
                "cts_ordno": " "
            }
        }

        response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS")
        res = self._json(response)

        if response.status_code == 200 and res.get("rsp_cd") == "00000":
            data2 = res.get("t0425OutBlock1")
            # LS virtual returns only its success message for an empty lookup.
            if (self.api_type == "LSV" and "t0425OutBlock" not in res and "t0425OutBlock1" not in res
                    and res.get("rsp_msg") == "조회가 완료되었습니다."
                    and not response.headers.get("tr_cont")
                    and not str(response.headers.get("tr_cont_key") or "").strip()):
                return []
            if not isinstance(data2, list):
                raise finestock.FinestockAPIError("LS get_order_status response has no t0425OutBlock1 list")
            orders = []
            for order in data2:
                trade_code = order['status']
                trade_flag = 0
                if trade_code == "접수":
                    trade_flag = finestock.TRADE_FLAG.ORDER
                elif trade_code == "정정확인":
                    trade_flag = finestock.TRADE_FLAG.MODIFY
                elif trade_code == "취소확인":
                    trade_flag = finestock.TRADE_FLAG.CANCEL
                elif trade_code == "완료":
                    trade_flag = finestock.TRADE_FLAG.COMPLETE

                order_code = order['medosu']
                order_flag = 0
                if order_code == "매수":
                    order_flag = finestock.ORDER_FLAG.BUY
                elif order_code == "매도":
                    order_flag = finestock.ORDER_FLAG.SELL
                orders.append(
                    finestock.Trade(order['expcode'], "", trade_flag, order_flag, order['price'], order['qty'],
                                    order['cheprice'], order['cheqty'], str(order['ordno']), order['ordtime']))
            return orders
        raise self._query_failure(res, "get_order_status")

    def _history_record(self, row):
        req = self._history_required
        side = {"1": finestock.ORDER_FLAG.SELL, "2": finestock.ORDER_FLAG.BUY}.get(req(row, "BnsTpCode"))
        try:
            filled_qty = int(float(req(row, "ExecQty")))
            exec_price = float(req(row, "ExecPrc"))
            org_no = int(float(row.get("OrgOrdNo") or 0))
            confirmed = "".join(str(row.get("OrdTrxPtnNm") or "").split()) in ("취소확인", "취소완료")  # 모의 / 실전
            canceled_qty = int(row["MrcQty"]) if row.get("MrcQty") not in (None, "") else None
            total_qty = int(row["AllExecQty"]) if row.get("AllExecQty") not in (None, "") else None
            if confirmed and org_no and not filled_qty and total_qty:
                # 실전은 취소 주문 행의 AllExecQty(전체체결수량)에 취소된 수량을 싣고 MrcQty는 0으로 둔다
                # (2026-12-24 실계좌). 체결로 읽으면 취소한 주문이 체결된 것으로 보인다.
                canceled_qty, total_qty = canceled_qty or total_qty, 0
            return finestock.OrderRecord(
                order_date=req(row, "OrdDt"), order_num=str(int(float(req(row, "OrdNo")))),
                code=req(row, "IsuNo")[1:] if req(row, "IsuNo").startswith("A") else req(row, "IsuNo"), name=str(row.get("IsuNm") or "").strip(),
                order_flag=side, order_price=int(float(req(row, "OrdPrc"))), order_qty=int(float(req(row, "OrdQty"))),
                filled_qty=filled_qty, filled_amt=round(filled_qty * exec_price),
                remain_qty=int(float(req(row, "MrcAbleQty"))),
                canceled="취소" in req(row, "MrcTpNm"),
                rejected_qty=0, order_time=req(row, "OrdTime")[:6],
                orig_order_num=str(org_no) if org_no else "",
                avg_price=exec_price if filled_qty else None,
                branch_no=str(row.get("MgmtBrnNo") or "").strip(),
                cancel_confirmed=confirmed, canceled_qty=canceled_qty, cumulative_filled_qty=total_qty)
        except (ValueError, OverflowError) as e:
            raise finestock.FinestockIncompleteHistoryError(f"LS order history response has a malformed number: {e}") from None

    _HISTORY_RETRY_WAITS = (2, 4, 8, 16)  # 초. 호출 초과 응답 뒤 같은 조회를 다시 보내기 전 대기

    def _history_request(self, url, header, body):
        """주문내역·거래내역 조회. 호출 초과(IGW00201)로 거부되면 쉬었다가 다시 보낸다. 조회라 다시 보내도 안전하다.

        공식 한도(초당 1건)를 지켜도 여러 날을 이어 조회하면 실전에서 5~18번째에 거부됐다(2026-12-24).
        """
        return self._request("POST", url, headers=dict(header), data=body, log_tag="LS",
                             retry_waits=self._HISTORY_RETRY_WAITS)

    @staticmethod
    def _next_page_key(response, block):
        """이어받을 페이지가 있으면 그 연속키, 없으면 "".

        LS는 다음 페이지가 있을 때 성공 코드를 다르게 준다(모의 00704 "조회가 계속 됩니다", 2026-12-24). 실전 코드는
        확인하지 못했으므로 코드 목록 대신 행이 있고, 연속 표시(tr_cont=Y)와 연속키가 함께 왔는지로 판단한다.
        """
        if response.status_code != 200 or not isinstance(block, list) or not block or response.headers.get("tr_cont") != "Y":
            return ""
        return str(response.headers.get("tr_cont_key") or "").strip()

    def _history_day(self, day, code, order_flag, filled):
        """CSPAQ13700으로 하루치 주문체결 내역을 연속조회(tr_cont)로 끝까지 받아 OutBlock3 행 목록으로 돌려준다."""
        url = f"{self.DOMAIN}/{self.ACCOUNT}"
        body = json.dumps({"CSPAQ13700InBlock1": {
            "OrdMktCode": "00",  # 전체
            "BnsTpCode": {None: "0", finestock.ORDER_FLAG.SELL: "1", finestock.ORDER_FLAG.BUY: "2"}[order_flag],
            "IsuNo": f"A{code}" if code else "",
            "ExecYn": {None: "0", True: "1", False: "3"}[filled],  # 0 전체 / 1 체결 / 3 미체결
            "OrdDt": day.strftime("%Y%m%d"),
            "SrtOrdNo2": 0,
            "BkseqTpCode": "1",  # 정순
            "OrdPtnCode": "00",  # 전체
        }})
        header = self.headers.copy()
        header["tr_cd"] = "CSPAQ13700"
        rows, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            with self._history_page(page):
                response = self._history_request(url, header, body)
                res = self._json(response)
                rsp_code = res.get("rsp_cd")
                virtual_empty = self.api_type == "LSV" and rsp_code == "00707"
                # 00136 "조회가 완료되었습니다": 모의 주문내역과 실전·모의 잔고 조회에서 확인했다. 행이 있어야 성공이다.
                completed = rsp_code == "00136"
                if response.status_code != 200 or (rsp_code not in ("00000", "00200")
                                                   and not virtual_empty and not completed
                                                   and not self._next_page_key(response, res.get("CSPAQ13700OutBlock3"))):
                    raise self._query_failure(res, f"get_order_history page {page + 1}")
            block = res.get("CSPAQ13700OutBlock3")
            account = str((res.get("CSPAQ13700OutBlock1") or {}).get("AcntNo") or "").strip()
            if self.account_num and account and account not in self._order_account_numbers():
                raise finestock.FinestockAPIError("LS order history is for a different account")
            if rsp_code == "00200" or virtual_empty:
                if (page or response.headers.get("tr_cont") == "Y" or block not in (None, [])
                        or virtual_empty and (block != [] or response.headers.get("tr_cont") != "N"
                                              or str(response.headers.get("tr_cont_key") or "").strip())):
                    raise finestock.FinestockIncompleteHistoryError("Conflicting LS empty-history response")
                return []
            if "CSPAQ13700OutBlock3" not in res and response.headers.get("tr_cont") != "Y" and not page:
                block = []
            if not isinstance(block, list) or (completed and not block):
                raise finestock.FinestockIncompleteHistoryError("Invalid LS order history block")
            rows.extend(block)
            if response.headers.get("tr_cont") != "Y":
                return rows
            key = str(response.headers.get("tr_cont_key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockIncompleteHistoryError(
                    "LS get_order_history: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["tr_cont"], header["tr_cont_key"] = "Y", key
        raise finestock.FinestockIncompleteHistoryError(
            f"LS get_order_history: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    def get_order_history(self, frdate, todate, code="", order_flag=None, filled=None, order_num=""):
        """현물계좌 주문체결내역 조회(CSPAQ13700)로 frdate~todate의 주문과 체결을 받는다.

        CSPAQ13700은 주문일 하루만 받으므로 주말을 뺀 날짜마다 한 번씩(연속조회 포함) 호출한다. 초당 1건
        제한 때문에 날짜당 1초 남짓 걸리고, 기간은 _HISTORY_MAX_DAYS(31일)까지만 받는다(넘으면 ValueError).
        order_num은 서버 조건이 없어 받은 뒤 거른다. 연속조회가 이어지지 않거나 응답 필수 필드가 비면
        빈 값으로 채우지 않고 FinestockAPIError, 조회 실패도 예외다(인증 오류는 FinestockAuthError).

        필드 대응은 LS 공식 문서 기준이다: remain_qty=정정취소가능수량,
        canceled=정정취소구분명에 "취소" 포함(취소 요청 행), filled_amt=체결수량×체결가(체결가는 평균가로
        본다). 수수료·세금은 포함하지 않는다. LS 모의의 첫 페이지에서 00707과 명시적인 빈 목록이
        오면 빈 조회로 처리하고, 00136은 비어 있지 않은 주문 행 목록을 요구한다(모의 실응답 확인).
        """
        return self._collect_order_history(
            frdate, todate, lambda day: self._history_day(day, code, order_flag, filled),
            lambda row, day: self._history_record(row), code=code, order_flag=order_flag, order_num=order_num)

    # --- 기간별 실현손익 ------------------------------------------------------
    _PNL_MAX_DAYS = 366  # CDPCQ04700 조회 기간 한도는 LS 스펙에 없고 DB증권 같은 TR 가이드가 12개월이다

    def _realized_pnl_record(self, row):
        num = lambda key, required=True: self._pnl_number(row, key, required=required, label="LS realized pnl")
        code = str(row.get("IsuNo") or "").strip()
        if len(code) == 7 and code[0] in "AJQ":
            code = code[1:]
        day = str(row.get("TrdDt") or "").strip()
        if not code or len(day) != 8 or not day.isdigit():
            raise finestock.FinestockAPIError("LS realized pnl response is missing IsuNo or has a malformed TrdDt")
        fee = num("CmsnAmt", False)
        tax = num("TaxSumAmt", False)
        if tax is None:
            tax = num("EvrTax", False)
        base = num("BnsBasePrc", False)
        return finestock.RealizedPnl(
            date=day, code=code, name=str(row.get("IsuNm") or "").strip(), pnl=round(num("BnsplAmt")),
            sell_qty=round(num("TrdQty")), buy_price=base or None, sell_price=num("TrdUprc", False),
            sell_amt=round(num("TrdAmt")), fee=None if fee is None else round(fee),
            tax=None if tax is None else round(tax))

    def get_realized_pnl(self, frdate, todate, code=""):
        """계좌 거래내역(CDPCQ04700)을 매매(QryTp=3)로 조회해 frdate~todate의 매도 거래별 실현손익을 받는다.

        LS에는 실현손익 전용 TR이 없다(t0150/t0151은 체결·수수료만, FOCCQ33600은 계좌 단위 수익률). 그래서 거래내역의
        매매손익금액(BnsplAmt)을 쓴다. 행은 거래(체결) 단위라 같은 날 같은 종목의 여러 행을 합치지 않는다.
        매도 행은 구분코드명(TpCodeNm)에 "매도"가 들어 있는 행이고, 취소구분(CancTpNm)이 "1"이거나 "취소"를 포함하면
        제외한다. buy_price는 매매기준가(BnsBasePrc), fee는 수수료(CmsnAmt), tax는 세금합계(TaxSumAmt, 없으면 EvrTax)다.
        초당 1건 제한으로 페이지마다 1초 남짓 걸린다. 기간은 366일까지만 받는다(넘으면 ValueError).
        연속조회는 tr_cont/tr_cont_key로 끝까지 따라가며 이어받을 수 없거나 필수 필드가 비면 FinestockAPIError다.

        당일 매매는 늦게 반영된다(2026-12-24 실계좌: 18:30에도 0건, 반영 시각은 모른다). 기간에 오늘이 있는데 오늘 행이
        없으면 경고를 남긴다. LS에는 종목별 당일 손익을 주는 TR이 없다.
        조회 이력이 없으면 rsp_cd 00200(조회내역이 없습니다)이 오며 빈 목록으로 돌려준다(실계정 확인). 다만 확인한 계좌에
        매매 이력이 없어 행 매핑은 실응답으로 검증하지 못했다. 실계정으로 확인해야 할 것: BnsplAmt가 수수료·세금을 뺀 값인지
        (pnl은 BnsplAmt 그대로다), TpCodeNm의 실제 문자열, 취소 행을 건너뛰어도 합계가 맞는지, 연속조회에 SrtNo도
        필요한지(여기서는 0 고정). 모의(LSV)에서 이 TR이 열려 있는지도 모른다.
        """
        start, end = self._pnl_range(frdate, todate)
        if (end - start).days >= self._PNL_MAX_DAYS:
            raise ValueError(f"range exceeds {self._PNL_MAX_DAYS} days; query it in smaller parts")
        url = f"{self.DOMAIN}/{self.ACCOUNT}"
        body = json.dumps({"CDPCQ04700InBlock1": {
            "RecCnt": 1,
            "QryTp": "3",  # 매매
            "QrySrtDt": start.strftime("%Y%m%d"),
            "QryEndDt": end.strftime("%Y%m%d"),
            "SrtNo": 0,
            "PdptnCode": "01",
            "IsuLgclssCode": "01",  # 주식
            "IsuNo": f"A{code}" if code else "",
        }})
        header = self.headers.copy()
        header["tr_cd"] = "CDPCQ04700"
        records, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            response = self._history_request(url, header, body)
            res = self._json(response)
            # 조회내역이 없습니다: 실전 00200, 모의 00707(둘 다 실서버 확인) — 오류가 아니라 빈 결과
            if not page and (res.get("rsp_cd") == "00200" or (self.api_type == "LSV" and res.get("rsp_cd") == "00707")):
                return self._pnl_with_today_warning([], start, end)
            if (res.get("rsp_cd") not in ("00000", "00136")
                    and not self._next_page_key(response, res.get("CDPCQ04700OutBlock3"))):
                raise self._query_failure(res, "get_realized_pnl" if not page else f"get_realized_pnl page {page + 1}")
            rows = res.get("CDPCQ04700OutBlock3") or []
            if not isinstance(rows, list):
                raise finestock.FinestockAPIError("LS realized pnl response has no CDPCQ04700OutBlock3 list")
            for row in rows:
                canc = str(row.get("CancTpNm") or "").strip()
                if canc == "1" or "취소" in canc or "매도" not in str(row.get("TpCodeNm") or ""):
                    continue
                records.append(self._realized_pnl_record(row))
            if response.headers.get("tr_cont") != "Y":
                return self._pnl_with_today_warning([r for r in records if not code or r.code == code], start, end)
            key = str(response.headers.get("tr_cont_key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockAPIError(
                    "LS get_realized_pnl: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["tr_cont"], header["tr_cont_key"] = "Y", key
        raise finestock.FinestockAPIError(
            f"LS get_realized_pnl: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    # --- 결제 기준 매매내역 ----------------------------------------------------
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """계좌 거래내역(CDPCQ04700, 매매)으로 결제일이 frdate~todate인 국내주식 매매를 받는다.

        2026-12-29 실계좌와 모의로 확인한 것: TrdDt는 결제일이다(12/24 주문이 12/29에 나오고 수량이 일치). 체결일은 오지 않아
        LS 일봉의 거래일로 계산한다. **실전은 결제 당일 장 마감 뒤에도 금액·수수료·세금이 모두 0**이었다. 이런 행은 0이 아니라
        None으로 돌려주므로 나중에 다시 조회한다(언제 채워지는지는 모른다). 취소된 거래는 뺀다.
        """
        return self._collect_trade_history(frdate, todate, code, order_flag)

    def _trade_history_rows(self, frdate, todate, first):
        body = json.dumps({"CDPCQ04700InBlock1": {
            "RecCnt": 1, "QryTp": "3",  # 매매
            "QrySrtDt": frdate, "QryEndDt": todate, "SrtNo": 0, "PdptnCode": "01", "IsuLgclssCode": "01",  # 주식
            "IsuNo": ""}})

        def send(page, extra):
            response = self._history_request(f"{self.DOMAIN}/{self.ACCOUNT}",
                                             {**self.headers, "tr_cd": "CDPCQ04700", **extra}, body)
            res = self._json(response)
            block, rsp = res.get("CDPCQ04700OutBlock3"), res.get("rsp_cd")
            more = response.headers.get("tr_cont") == "Y"
            # 조회내역이 없습니다: 실전 00200, 모의 00707
            if (response.status_code == 200 and not page and not more and not block
                    and (rsp == "00200" or (self.api_type == "LSV" and rsp == "00707"))):
                return response, [], False
            if response.status_code != 200 or (rsp not in ("00000", "00136") and not self._next_page_key(response, block)):
                raise self._query_failure(res, "get_trade_history")
            return response, block, more

        return self._without_cancelled(self._trade_history_pages(send, "tr_cont", "tr_cont_key", first), "CancTpNm")

    def _trade_history_record(self, row):
        return self._make_trade_history(
            row, settle="TrdDt", code="IsuNo", name="IsuNm", side="TpCodeNm", trade_type="SmryNm", qty="TrdQty",
            price="TrdUprc", amount="TrdAmt", fee="CmsnAmt", tax="TaxSumAmt", currency="CrcyCode",
            deposit="DpsCrbalAmt", balance="SecCrbalQty", interest="IntrstUtlfee", overdue="OvdSum", trade_no="TrdNo")
