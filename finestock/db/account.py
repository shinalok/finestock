"""DB 잔고·보유종목·주문내역·실현손익 조회. Db 클래스가 상속해 쓴다."""
import json
from dataclasses import replace
from datetime import datetime, timedelta

from loguru import logger

import finestock


class DbAccount:
    # ------------------------------------------------------------------
    # 계좌/잔고
    # ------------------------------------------------------------------
    _HOLDINGS_MAX_PAGES = 100

    def get_balance(self):
        return replace(self._read_balance(), cash_orderable=self._fetch_cash_orderable())

    def get_total_asset(self):
        """주식잔고조회(CSPAQ03420)의 예탁자산금액(DpsastAmt). 순자산은 주지 않아 net이 None이다.

        예수금과 주식 평가금액의 합보다 클 수 있다. 보유 종목이 없는 실계좌에서 D+2 예수금보다 크고 출금가능금액과 같았다
        (2026-12-29). 그 차이가 어떤 자산인지는 응답에 없다. 합계로 다시 계산하지 않고 증권사 값을 그대로 쓴다.
        """
        res = self._post(self.BALANCE, {"QryTpCode0": "0"}, log_tag="Db.get_total_asset")
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "get_total_asset")
        return finestock.TotalAsset(self._asset_amount(res.get("Out"), "DpsastAmt"), None, "DOMESTIC_STOCK",
                                    "CSPAQ03420.DpsastAmt")

    def _fetch_cash_orderable(self):
        """증거금률 100% 주문가능금액(원). 받지 못하면 경고를 남기고 None이다(잔고 조회는 실패시키지 않는다).

        예수금 응답에는 이 값이 없어 주문가능수량조회(CSPBQ00100)로 받는다. 종목코드가 필수지만 이 금액은
        종목·가격과 관계없이 같았다(2026-12-25 실전·모의 실측). 현금주문가능금액(MnyOrdAbleAmt)은 실계좌에서
        이 값보다 크게 와 쓰지 않는다. 당일매매손익 조회의 MnyOrdAbleAmt는 0으로 온다.
        """
        try:
            res = self._post(self.ORDERABLE, {"BnsTpCode": "2", "IsuNo": "A005930", "OrdPrc": 0},
                             log_tag="Db.get_balance(orderable)")
            if res.get("rsp_cd") != self.RSP_OK:
                raise self._query_failure(res, "get_balance(orderable)")
            return int(res["Out"]["MgnRat100pctOrdAbleAmt"])
        except (finestock.FinestockError, KeyError, TypeError, ValueError) as error:
            logger.warning(f"[{self.api_type}] 주문가능금액을 받지 못해 cash_orderable을 None으로 둡니다"
                           f"({type(error).__name__}: {error})")
            return None

    def _read_balance(self):
        dep_res = self._post(self.DEPOSIT, {}, log_tag="Db.get_balance(deposit)")
        if dep_res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(dep_res, "get_balance(deposit)")

        dep = dep_res.get("Out1", {})
        holds, complete = self._fetch_holdings()

        withdrawable = dep.get("WthdwAbleAmt")  # 출금가능금액
        number, sub, reported = self._balance_account()
        return finestock.Account(
            number, sub,
            int(dep.get("DpsBalAmt") or 0),        # 예수금잔고금액
            int(dep.get("PrsmptDpsD1") or 0),       # 추정예수금(D+1)
            int(dep.get("PrsmptDpsD2") or 0),       # 추정예수금(D+2)
            holds,
            int(withdrawable) if withdrawable not in (None, "") else None,
            holdings_complete=complete,
            deposit_reported=dep.get("DpsBalAmt") not in (None, ""),
            account_num_reported=reported,
        )

    def _fetch_account_number(self):
        """계좌거래내역(CDPCQ04700) 첫 행의 계좌번호. 예수금·잔고 응답에는 번호가 없다(2026-12-28 실전·모의 확인).

        최근 12개월에 거래도 입출금도 없는 계좌는 알 수 없다. 모의는 내역이 0건이었다. 실전은 숫자 11자리였다.
        """
        today = datetime.now(self._KST).date()
        res = self._post(self.TRADING_HISTORY, {
            "QryTp": "0", "QrySrtDt": (today - timedelta(days=364)).strftime("%Y%m%d"),
            "QryEndDt": today.strftime("%Y%m%d"), "SrtNo": 0, "IsuNo": ""}, log_tag="Db.account_number")
        if res.get("rsp_cd") == "2679":  # 조회내역이 없습니다
            return None
        if res.get("rsp_cd") != self.RSP_OK:
            raise self._query_failure(res, "account number")
        rows = res.get("Out1") or []
        for row in rows if isinstance(rows, list) else [rows]:  # 명세는 오브젝트지만 실제로는 목록이 온다
            number = str(row.get("AcntNo") or "").strip()
            if number.isascii() and number.isdigit() and number.strip("0"):
                return number
        return None

    def _fetch_holdings(self):
        url = f"{self.DOMAIN}/{self.BALANCE}"
        headers = dict(self.headers, cont_yn="N", cont_key="")
        body = json.dumps({"In": {"QryTpCode0": "0"}})
        holds = []
        seen_keys, seen_codes = set(), set()
        for page in range(self._HOLDINGS_MAX_PAGES):
            response = self._request("POST", url, headers=dict(headers), data=body,
                                     log_tag="Db.get_balance(balance)")
            result = self._json(response)
            if response.status_code != 200 or result.get("rsp_cd") != self.RSP_OK:
                raise self._query_failure(result, f"get_balance(balance) page {page + 1}")
            rows = result.get("Out1")
            flag = str(response.headers.get("cont_yn") or "").strip().upper()
            # An empty first terminal page is a valid empty account. An empty continuation is ambiguous.
            if not isinstance(rows, list) or (not rows and (page or flag == "Y")):
                return holds, False
            try:
                page_holds = self._parse_holds(rows)
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
                return holds, False
            page_codes = {hold.code.strip() for hold in page_holds}
            if len(page_codes) != len(page_holds) or seen_codes.intersection(page_codes):
                return holds, False
            holds.extend(page_holds)
            seen_codes.update(page_codes)
            if flag == "N":
                return holds, True
            if flag != "Y":
                return holds, False if page else None
            key = response.headers.get("cont_key") or ""
            if not key.strip() or key in seen_keys:
                return holds, False
            seen_keys.add(key)
            headers.update(cont_yn="Y", cont_key=key)
        return holds, False

    @staticmethod
    def _parse_holds(rows):
        """보유수량은 체결 기준(BalQty0)이다. BalQty는 결제 기준이라 오늘 산 주식이 빠지고(2026-12-24 실계좌:
        매수 체결 뒤 BalQty=0, BalQty0=1) 오늘 판 주식이 남는다."""
        holds = []
        for row in rows:
            code = row["IsuNo"]
            if not isinstance(code, str) or not code.strip():
                raise ValueError("DB holdings row has no instrument code")
            if "BalQty0" in row:
                qty = int(row["BalQty0"])
            else:
                qty = int(row["BalQty"])
                logger.warning("DB 잔고 응답에 체결 기준 수량(BalQty0)이 없어 결제 기준 수량(BalQty)을 씁니다. "
                               "오늘 매매한 수량이 반영되지 않았을 수 있습니다")
            pchs_amt = int(row.get("PchsAmt") or 0)
            # 주식잔고조회(CSPAQ03420)엔 평균매입가 필드가 없어 매입금액/잔고수량으로 역산한다.
            avg_price = int(pchs_amt / qty) if qty else 0
            holds.append(finestock.Hold(code, row["IsuNm"], avg_price, qty,
                                        pchs_amt, int(row.get("EvalAmt") or 0)))
        return holds

    def get_holds(self):
        balance = self._read_balance()  # 주문가능금액은 필요 없어 호출을 아낀다
        if balance and balance.holdings_complete is False:
            raise finestock.FinestockAPIError("DB holdings response is incomplete")
        return balance.hold if balance else []

    def _history_record(self, row, day):
        req = self._history_required
        side = {"1": finestock.ORDER_FLAG.SELL, "2": finestock.ORDER_FLAG.BUY}.get(req(row, "BnsTpCode"))
        code = req(row, "IsuNo")
        if len(code) == 7 and code[0] == "A":
            code = code[1:]
        try:
            filled_qty = int(float(req(row, "AllExecQty")))
            avg = float(req(row, "AvrExecPrc"))
            org_no = int(float(row.get("OrgOrdNo") or 0))
            return finestock.OrderRecord(
                order_date=day.strftime("%Y%m%d"), order_num=str(int(float(req(row, "OrdNo")))), code=code,
                name="",  # 응답에 종목명이 없다
                order_flag=side, order_price=int(float(req(row, "OrdPrc"))), order_qty=int(float(req(row, "OrdQty"))),
                filled_qty=filled_qty, filled_amt=round(filled_qty * avg),
                remain_qty=int(float(req(row, "MrcAbleQty"))),
                canceled=int(float(req(row, "OrdTrxPtnCode"))) == 8,  # 0 정상 6 정정확인 7 정정중 8 취소확인 9 취소중
                rejected_qty=0, order_time="",  # TrxTime은 마지막 처리시각이지 주문시각이 아니다
                orig_order_num=str(org_no) if org_no else "",
                avg_price=avg if filled_qty else None, branch_no="")
        except ValueError as e:
            raise finestock.FinestockIncompleteHistoryError(f"DB order history response has a malformed number: {e}") from None

    def _history_today(self, filled, order_flag):
        """CSPAQ04800을 연속조회(cont_yn/cont_key 헤더)로 끝까지 받아 Out1 행 목록으로 돌려준다."""
        url = f"{self.DOMAIN}/{self.ORDER_HISTORY}"
        body = json.dumps({"In": {
            "SorTpYn": "2",  # SOR 구분 없이 전체
            "ExecYn": {None: "0", True: "1", False: "2"}[filled],  # 0 전체 / 1 체결 / 2 미체결
            "TrdMktCode": "0",  # 전체(KRX/NXT)
            "BnsTpCode": {None: "0", finestock.ORDER_FLAG.SELL: "1", finestock.ORDER_FLAG.BUY: "2"}[order_flag],
            "IsuTpCode": "0",
            "QryTp": "0",
        }})
        header = self.headers.copy()
        header["cont_yn"], header["cont_key"] = "N", ""
        rows, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            with self._history_page(page):
                response = self._request("POST", url, headers=dict(header), data=body, log_tag="Db")
                res = self._json(response)
                if response.status_code != 200 or res.get("rsp_cd") != self.RSP_OK:
                    raise self._query_failure(res, f"get_order_history page {page + 1}")
            block = res.get("Out1") or []
            rows.extend(block if isinstance(block, list) else [block])
            if response.headers.get("cont_yn") != "Y":
                return rows
            key = str(response.headers.get("cont_key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockIncompleteHistoryError(
                    "DB get_order_history: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["cont_yn"], header["cont_key"] = "Y", key
        raise finestock.FinestockIncompleteHistoryError(
            f"DB get_order_history: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    def _reject_previous_day(self, rows):
        """받은 목록이 지난 거래일의 것이면 오늘 날짜를 붙이지 않고 FinestockIncompleteHistoryError를 낸다.

        서버는 오늘이 아니라 마지막 거래일의 주문을 준다(2026-12-25 휴장일 02:07 실계좌에서 24일 주문 25건). 응답에 주문일이
        없어, 처리시각(TrxTime, 체결된 행에만 있다)이 지금보다 늦은 행이 있는지로 가린다. 시계 오차로 1분을 봐준다.
        """
        now = datetime.now(self._KST)
        latest = (now + timedelta(minutes=1)).strftime("%H%M%S")
        if any(str(row.get("TrxTime") or "")[:6] > latest for row in rows):
            raise finestock.FinestockIncompleteHistoryError(
                "DB returned orders processed later than the current time; the list is from an earlier trading day")
        if rows and now.strftime("%H%M") >= "0905":  # 개장 직후에는 오늘 일봉이 아직 없을 수 있다
            self._reject_holiday(now.strftime("%Y%m%d"), opened=now.strftime("%H%M") >= "1005")
        elif rows:
            logger.warning("[DB.get_order_history] 장 시작 전에 받은 주문내역이라 지난 거래일의 주문일 수 있습니다. "
                           "DB는 주문일을 알려 주지 않습니다")

    _trading_day = None  # 거래일로 확인한 날짜. 하루에 한 번만 확인한다

    def _reject_holiday(self, today, opened):
        """코스피 일봉에 오늘이 없으면 휴장일이고, 받은 주문은 지난 거래일의 것이다. 확인하지 못하면 경고만 남긴다.

        opened는 늦게 여는 날(연초 첫 거래일과 수능일은 10시)에도 개장했을 시각인지다. 아니면 일봉이 없어도 단정하지 않는다.
        """
        if self._trading_day == today:
            return
        try:
            traded = any(bar.workday == today for bar in self.get_index("KOSPI", today, today))
        except Exception as error:  # 주문내역 조회를 다른 조회의 실패로 막지 않는다
            logger.warning(f"[DB.get_order_history] 오늘이 거래일인지 확인하지 못했습니다({type(error).__name__}). "
                           "휴장일이면 지난 거래일의 주문일 수 있습니다")
            return
        if not traded and not opened:
            logger.warning("[DB.get_order_history] 오늘 일봉이 아직 없습니다. 10시에 여는 날이 아니라 휴장일이면 지난 거래일의 주문입니다")
            return
        if not traded:
            raise finestock.FinestockIncompleteHistoryError(
                "DB returned orders but the market is closed today; the list is from an earlier trading day")
        self._trading_day = today

    def get_order_history(self, frdate, todate, code="", order_flag=None, filled=None, order_num=""):
        """체결/미체결조회(CSPAQ04800)로 오늘의 주문과 누적 체결을 받는다. **당일만 지원한다.** 오늘은 한국 날짜다.

        서버는 휴장일과 새벽에 지난 거래일의 주문을 준다. 처리시각이 지금보다 늦은 행이 있거나, 10시 5분 이후인데 코스피 일봉에
        오늘이 없으면 FinestockIncompleteHistoryError다(하루 한 번 지수 조회 1건이 늘어난다). 그 전에 체결된 주문이 없는
        목록을 받으면 가리지 못해 경고만 남긴다.

        이 TR에는 날짜 입력이 없고, 날짜별 조회가 되는 일자별매매내역(CSPEQ00400)은 주문번호가 없는 체결
        집계라 주문 내역으로 쓸 수 없다. 그래서 frdate와 todate가 둘 다 오늘이 아니면 NotImplementedError다.
        filled/order_flag는 서버 조건, code/order_num은 받은 뒤 거른다. 연속조회가 이어지지 않거나 필수
        필드가 비면 빈 값으로 채우지 않고 FinestockAPIError, 조회 실패도 예외다.

        행에 종목명과 주문시각이 없어 name/order_time은 빈 문자열이다. canceled는 주문처리유형코드 8(취소확인),
        rejected_qty는 항상 0이다.
        """
        start, end = self._history_range(frdate, todate, order_flag)
        today = datetime.now(self._KST).date()
        if start != today or end != today:
            raise NotImplementedError(
                "Db.get_order_history supports today's orders only; the broker API has no date parameter")

        def fetch(day):
            rows = self._history_today(filled, order_flag)
            self._reject_previous_day(rows)
            return rows
        return self._collect_order_history(
            today, today, fetch, self._history_record,
            code=code, order_flag=order_flag, order_num=order_num)

    # --- 기간별 실현손익 ------------------------------------------------------

    def get_realized_pnl(self, frdate, todate, code=""):
        """주식 실현손익조회(CSPAQ07800)로 frdate~todate의 매매일자·종목별 실현손익을 받는다.

        수수료적용구분(CmsnAppTpCode)을 1(제비용 포함)로 보내 pnl(SellPnlAmt)은 수수료·세금을 반영한 값이다.
        Out1에는 보유 잔고 정보(BalQty 등)도 같이 오므로 금일매도체결수량(CrdaySellExecQty)이 0인 행은 제외한다.
        sell_price는 SellPrc, buy_price는 평균단가(AvrUprc), fee는 수수료(Cmsn), tax는 제세금(EvrTax)이다.
        당일 데이터는 장 마감 후에 반영되고(2026-12-24 실계좌: 18:30에도 0건) 실시간 당일 손익은 CSPAQ01800이다(연동하지
        않았다). 기간에 오늘이 있는데 오늘 행이 없으면 경고를 남긴다. 연속조회는
        cont_yn/cont_key로 끝까지 따라가며 이어받을 수 없거나 필수 필드가 비면 FinestockAPIError다.

        조회 이력이 없으면 rsp_cd 2679(조회내역이 없습니다)가 오며 빈 목록으로 돌려준다(실계정 확인). 다만 확인한 계좌에
        매매 이력이 없어 행 매핑은 실응답으로 검증하지 못했다. 특히 Out1 한 행이 하루의 한 종목 합계인지는 모른다.
        """
        start, end = self._pnl_range(frdate, todate)
        url = f"{self.DOMAIN}/{self.REALIZED_PNL}"
        body = json.dumps({"In": {
            "SrtDt": start.strftime("%Y%m%d"), "EndDt": end.strftime("%Y%m%d"),
            "IsuNo": code or "", "CmsnAppTpCode": "1",
        }})
        header = self.headers.copy()
        header["cont_yn"], header["cont_key"] = "N", ""
        rows, seen = [], set()
        for page in range(self._HISTORY_MAX_PAGES):
            response = self._request("POST", url, headers=dict(header), data=body, log_tag="Db")
            res = self._json(response)
            if res.get("rsp_cd") == "2679" and not page:  # 조회내역이 없습니다(실계정 확인) — 오류가 아니라 빈 결과
                return self._pnl_with_today_warning([], start, end)
            if res.get("rsp_cd") != self.RSP_OK:
                raise self._query_failure(res, "get_realized_pnl" if not page else f"get_realized_pnl page {page + 1}")
            block = res.get("Out1") or []
            rows.extend(block if isinstance(block, list) else [block])
            if response.headers.get("cont_yn") != "Y":
                break
            key = str(response.headers.get("cont_key") or "").strip()
            if not key or key in seen:
                raise finestock.FinestockAPIError(
                    "DB get_realized_pnl: server announced more pages but gave no new continuation key")
            seen.add(key)
            header["cont_yn"], header["cont_key"] = "Y", key
        else:
            raise finestock.FinestockAPIError(
                f"DB get_realized_pnl: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

        records = []
        for row in rows:
            num = lambda key, required=True: self._pnl_number(row, key, required=required, label="DB realized pnl")
            if num("CrdaySellExecQty") <= 0:
                continue
            item_code = str(row.get("IsuNo") or "").strip()
            if len(item_code) == 7 and item_code[0] in "AJQ":
                item_code = item_code[1:]
            day = str(row.get("BnsDt") or "").strip()
            if not item_code or len(day) != 8 or not day.isdigit():
                raise finestock.FinestockAPIError("DB realized pnl response is missing IsuNo or has a malformed BnsDt")
            if code and item_code != code.lstrip("A"):
                continue
            fee, tax = num("Cmsn", False), num("EvrTax", False)
            records.append(finestock.RealizedPnl(
                date=day, code=item_code, name=str(row.get("IsuNm") or "").strip(), pnl=round(num("SellPnlAmt")),
                sell_qty=round(num("CrdaySellExecQty")), buy_price=num("AvrUprc", False),
                sell_price=num("SellPrc", False), pnl_rate=num("PnlRat0", False),
                fee=None if fee is None else round(fee), tax=None if tax is None else round(tax)))
        return self._pnl_with_today_warning(records, start, end)

    # --- 결제 기준 매매내역 ----------------------------------------------------
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """계좌거래내역(CDPCQ04700, 매매)으로 결제일이 frdate~todate인 국내주식 매매를 받는다.

        2026-12-29 실계좌로 확인한 것: TrdDt는 결제일이다(매매일자 12/24인 실현손익의 매도수량이 12/29 행과 일치). 체결일은 오지
        않아 DB 일봉의 거래일로 계산한다. 수수료·세금은 일부 행에만 있다. 서버가 한 번에 12개월까지 주므로 나눠 조회한다.
        응답의 상대계좌와 의뢰인은 개인정보라 읽지 않는다. 취소된 거래는 뺀다.
        """
        return self._collect_trade_history(frdate, todate, code, order_flag)

    def _trade_history_rows(self, frdate, todate, first):
        body = json.dumps({"In": {"QryTp": "3", "QrySrtDt": frdate, "QryEndDt": todate, "SrtNo": 0, "IsuNo": ""}})  # 매매

        def send(page, extra):
            response = self._request("POST", f"{self.DOMAIN}/{self.TRADING_HISTORY}", data=body, log_tag="Db",
                                     headers={**self.headers, "cont_yn": "N", "cont_key": "", **extra})
            res = self._json(response)
            more = response.headers.get("cont_yn") == "Y"
            if response.status_code == 200 and res.get("rsp_cd") == "2679" and not page and not more:  # 조회내역이 없습니다
                return response, [], False
            if response.status_code != 200 or res.get("rsp_cd") != self.RSP_OK:
                raise self._query_failure(res, "get_trade_history")
            block = res.get("Out1") or []
            return response, [block] if isinstance(block, dict) else block, more

        return self._without_cancelled(self._trade_history_pages(send, "cont_yn", "cont_key", first), "CancTpNm")

    def _trade_history_record(self, row):
        return self._make_trade_history(
            row, settle="TrdDt", code="IsuNo", name="IsuNm", side="TpCodeNm", trade_type="SmryNm", qty="TrdQty",
            price="TrdUprc", amount="TrdAmt", fee="CmsnAmt", tax="TaxSumAmt", currency="CrcyCode",
            deposit="DpsCrbalAmt", balance="SecCrbalQty", interest="IntrstUtlfee", overdue="OvdSum", trade_no="TrdNo")
