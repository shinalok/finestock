"""DB 주문·정정·취소. Db 클래스가 상속해 쓴다."""
from loguru import logger

import finestock


class DbOrder:
    # ------------------------------------------------------------------
    # 주문
    # ------------------------------------------------------------------
    def do_order(self, code, buy_flag, price, qty):
        bns_tp_code = "2" if buy_flag == finestock.ORDER_FLAG.BUY else "1"  # 1:매도 2:매수
        ordprc_ptn_code = "03" if price == 0 else "00"  # 00:지정가 03:시장가
        body = {
            "IsuNo": code,
            "TrchNo": 1,  # 거래소 구분(현재 KRX 1로 고정 — SOR 지원 시 확장 예정이라고 문서에 명시)
            "OrdQty": qty,
            "OrdPrc": price,
            "BnsTpCode": bns_tp_code,
            "OrdprcPtnCode": ordprc_ptn_code,
            "MgntrnCode": "000",  # 000: 보통(현금주문)
            "LoanDt": "00000000",
            "OrdCndiTpCode": "0",  # 0:없음 1:IOC 2:FOK
        }
        try:
            res = self._post(self.ORDER, body, log_tag="Db.do_order")
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        data = res.get("Out") if isinstance(res.get("Out"), dict) else {}
        if res.get("rsp_cd") != self.RSP_OK:
            logger.error(f"[Db.do_order] 주문 실패: [{res.get('rsp_cd')}] {res.get('rsp_msg')}")
        return self._order_answer(res, res.get("rsp_cd") == self.RSP_OK, data.get("OrdNo"), lambda number: (
            finestock.Order(code, data.get("IsuNm", ""), price, qty, buy_flag, number, data.get("OrdTime"))))

    def do_order_cancel(self, order_num, code, qty):
        body = {"OrgOrdNo": int(order_num), "IsuNo": code, "OrdQty": qty}
        try:
            res = self._post(self.ORDER_CANCEL, body, log_tag="Db.do_order_cancel")
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        data = res.get("Out") if isinstance(res.get("Out"), dict) else {}
        if res.get("rsp_cd") != self.RSP_OK:
            logger.error(f"[Db.do_order_cancel] 취소 실패: [{res.get('rsp_cd')}] {res.get('rsp_msg')}")
        return self._order_answer(res, res.get("rsp_cd") == self.RSP_OK, data.get("OrdNo"), lambda number: (
            finestock.Order(code, data.get("IsuNm", ""), 0, qty, finestock.ORDER_FLAG.VIEW, number, data.get("OrdTime"))))

    def do_order_modify(self, order_num, code, price, qty, *, order_type=None):
        if order_type not in (None, "limit", "market"):
            raise ValueError(f"order_type must be None, 'limit' or 'market': {order_type!r}")
        if order_type == "limit" and price <= 0:
            raise ValueError("limit order requires price > 0")
        ordprc_ptn_code = "03" if order_type == "market" or (order_type is None and price == 0) else "00"


        body = {
            "OrgOrdNo": int(order_num),
            "IsuNo": code,
            "OrdQty": qty,
            "OrdprcPtnCode": ordprc_ptn_code,
            "OrdCndiTpCode": "0",
            "OrdPrc": price,
        }
        try:
            res = self._post(self.ORDER_MODIFY, body, log_tag="Db.do_order_modify")
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        data = res.get("Out") if isinstance(res.get("Out"), dict) else {}
        if res.get("rsp_cd") != self.RSP_OK:
            logger.error(f"[Db.do_order_modify] 정정 실패: [{res.get('rsp_cd')}] {res.get('rsp_msg')}")
        return self._order_answer(res, res.get("rsp_cd") == self.RSP_OK, data.get("OrdNo"), lambda number: (
            finestock.Order(code, data.get("IsuNm", ""), price, qty, finestock.ORDER_FLAG.VIEW, number, data.get("OrdTime"))))
