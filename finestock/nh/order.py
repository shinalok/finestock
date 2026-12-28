"""NH 주문·정정·취소. Nh 클래스가 상속해 쓴다."""
import finestock


class NhOrder:
    # ------------------------------------------------------------------
    # 주문
    # ------------------------------------------------------------------
    # 성공 코드가 주문 종류마다 다르다. 2026-12-24 모의와 실전에 실제로 보내 주문내역과 대조해 확인했다.
    _ORDER_OK = {"buy": "00048", "sell": "00047", "modify": "00164", "cancel": "00192"}

    def _order_result(self, res, kind, code, price, qty, flag):
        """주문 응답을 OrderResult로 바꾼다.

        성공한 주문을 거절로 돌려주면 호출자가 다시 보내 중복 주문이 된다. 그래서 모르는 코드라도 새 주문번호가
        있으면 거절로 단정하지 않고 "결과 불명"(result_unknown)으로 알린다.
        """
        from finestock.comm.error_response import ErrorCode, ErrorResponse, OrderResult
        rsp_cd = str(res.get("rsp_cd") or "")
        data = res.get("Output_0")
        number = str((data.get("mkt_orr_no") if isinstance(data, dict) else None) or "").strip()
        has_number = number.isascii() and number.isdecimal() and bool(number.strip("0"))
        accepted = rsp_cd in (self.RSP_OK, self._ORDER_OK[kind])
        if accepted and has_number:
            return OrderResult(order=finestock.Order(code, '', price, qty, flag, number))
        if accepted or has_number:
            return OrderResult(error=ErrorResponse.of(
                ErrorCode.SERVER_ERROR, provider=self.api_type, http_status=self.last_status_code,
                broker_code=rsp_cd, broker_message=res.get("rsp_msg")))
        return self._order_error(res)

    def do_order(self, code, buy_flag, price, qty, rmt_mkt_cd="KRX"):
        path = self.ORDER_CASH_BUY if buy_flag == finestock.ORDER_FLAG.BUY else self.ORDER_CASH_SELL
        nmn_pr_tp_cd = "05" if price == 0 else "01"  # 01:보통가(지정가) 05:시장가

        input_0 = {
            "act_no": self._act_no(),
            "iem_cd": code,
            "orr_qty": qty,
            "orr_pr": price,
            "nmn_pr_tp_cd": nmn_pr_tp_cd,
            "orr_cnd_dit_cd": "00",  # 00:없음 01:IOC 02:FOK
            "ssl_nmn_pr_dit_cd": "00",  # 00:정상(공매도 아님)
            "rmt_mkt_cd": rmt_mkt_cd,  # SOR/KRX/NXT
            "sor_mkt_sli_yn": "Y" if rmt_mkt_cd == "SOR" else "N",
        }
        try:
            res = self._post(path, input_0)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        kind = "buy" if buy_flag == finestock.ORDER_FLAG.BUY else "sell"
        return self._order_result(res, kind, code, price, qty, buy_flag)

    def do_order_cancel(self, order_num, code, qty):
        all_pat_dit_cd = "1" if qty <= 0 else "2"  # 1:전체(전량) 2:일부(잔량)
        input_0 = {
            "act_no": self._act_no(),
            "org_mkt_orr_no": int(order_num),
            "all_pat_dit_cd": all_pat_dit_cd,
            "iem_cd": code,
        }
        if all_pat_dit_cd == "2":
            input_0["cor_qty"] = qty

        try:
            res = self._post(self.ORDER_CANCEL, input_0)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        return self._order_result(res, "cancel", code, 0, qty, finestock.ORDER_FLAG.VIEW)

    def do_order_modify(self, order_num, code, price, qty, *, order_type=None):
        if order_type not in (None, "limit", "market"):
            raise ValueError(f"order_type must be None, 'limit' or 'market': {order_type!r}")
        if order_type == "limit" and price <= 0:
            raise ValueError("limit order requires price > 0")

        nmn_pr_tp_cd = "05" if order_type == "market" or (order_type is None and price == 0) else "01"
        all_pat_dit_cd = "1" if qty <= 0 else "2"  # 1:전체(전량) 2:일부(잔량)
        input_0 = {
            "act_no": self._act_no(),
            "org_mkt_orr_no": int(order_num),
            "all_pat_dit_cd": all_pat_dit_cd,
            "iem_cd": code,
            "cor_pr": price,
            "nmn_pr_tp_cd": nmn_pr_tp_cd,
        }
        if all_pat_dit_cd == "2":
            input_0["cor_qty"] = qty

        try:
            res = self._post(self.ORDER_MODIFY, input_0)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        return self._order_result(res, "modify", code, price, qty, finestock.ORDER_FLAG.VIEW)
