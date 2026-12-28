"""Kiwoom 주문·정정·취소. Kiwoom 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock


class KiwoomOrder:
    def do_order(self, code, buy_flag, price, qty):
        from finestock.comm.error_response import OrderResult
        # Determine TR Code
        if buy_flag == finestock.ORDER_FLAG.BUY:
            api_id = "kt10000"
        elif buy_flag == finestock.ORDER_FLAG.SELL:
            api_id = "kt10001"
        else:
            logger.error(f"[Kiwoom] Invalid buy_flag: {buy_flag}")
            return OrderResult(error=finestock.ErrorResponse.from_response(self.api_type,
                {"return_code": "INVALID_REQUEST", "return_msg": f"Invalid buy_flag: {buy_flag}"}, context="order"))

        # Determine Price Type
        if price == 0:
            trde_tp = "3" # Market
            ord_uv = ""
        else:
            trde_tp = "0" # Limit
            ord_uv = str(price)

        url = f"{self.DOMAIN}/api/dostk/ordr" # Endpoint for Order

        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": api_id,
            "cont-yn": "N",
            "next-key": ""
        }

        params = {
            "dmst_stex_tp": "KRX",
            "stk_cd": code,
            "ord_qty": str(qty),
            "ord_uv": ord_uv,
            "trde_tp": trde_tp,
            "cond_uv": ""
        }

        try:
            response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
            order = self._parse_order_response(response, code, buy_flag, price, qty)
            if order is None:
                try: raw = response.json()
                except ValueError: raw = response.text
                return self._order_error(raw)
            return OrderResult(order=order)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)

    def do_order_cancel(self, order_num, code, qty):
        from finestock.comm.error_response import OrderResult
        url = f"{self.DOMAIN}/api/dostk/ordr"

        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "kt10003",
            "cont-yn": "N",
            "next-key": ""
        }

        params = {
            "dmst_stex_tp": "KRX",
            "orig_ord_no": str(order_num),
            "stk_cd": code,
            "cncl_qty": str(qty)
        }

        try:
            response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom")
            order = self._parse_order_response(response, code, finestock.ORDER_FLAG.VIEW, 0, qty)
            if order is None:
                try: raw = response.json()
                except ValueError: raw = response.text
                return self._order_error(raw)
            return OrderResult(order=order)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)

    def _parse_order_response(self, response, code, order_flag, price, qty):
        """Return an accepted order, or None on HTTP/business rejection.

        Kiwoom's return_code is authoritative; a missing code is not success.
        Invalid JSON propagates the common FinestockAPIError from _json().
        """
        if response.status_code != 200:
            logger.error("[Kiwoom] Order HTTP error: {}", response.status_code)
            return None
        res = self._json(response)
        if not isinstance(res, dict) or str(res.get('return_code')) != '0':
            logger.error("[Kiwoom] Order rejected or missing success code")
            return None
        order_num = res.get('ord_no')
        if not isinstance(order_num, str) or not order_num.strip():
            raise finestock.FinestockAPIError(
                "Kiwoom accepted order response is missing ord_no",
                status_code=response.status_code)
        return finestock.Order(
            code=code, name='', price=price, qty=qty, order_flag=order_flag,
            order_num=order_num, account_num=self.account_num)

    def do_order_modify(self, order_num, code, price, qty, *, order_type=None):
        from finestock.comm.error_response import OrderResult
        if order_type not in (None, "limit", "market"):
            raise ValueError(f"order_type must be None, 'limit' or 'market': {order_type!r}")
        if order_type == "limit" and price <= 0:
            raise ValueError("limit order requires price > 0")

        if order_type == "market" or price == 0:
            # 정정 TR(kt10002)에는 매매구분 항목이 없어 시장가로 바꿀 수 없다.
            raise NotImplementedError("Kiwoom.do_order_modify cannot change an order to a market order; "
                                      "cancel it and place a new one")

        url = f"{self.DOMAIN}/api/dostk/ordr"
        header = {
            "Content-Type": "application/json;charset=UTF-8",
            "authorization": f"{self.token_type} {self.access_token}",
            "api-id": "kt10002",
            "cont-yn": "N",
            "next-key": ""
        }
        params = {
            "dmst_stex_tp": "KRX",
            "orig_ord_no": str(order_num),
            "stk_cd": code,
            "mdfy_qty": str(qty),  # '0'이면 잔량 전부
            "mdfy_uv": str(price),
            "mdfy_cond_uv": ""
        }

        try:
            response = self._request("POST", url, headers=header, data=json.dumps(params), log_tag="Kiwoom.do_order_modify")
            order = self._parse_order_response(response, code, finestock.ORDER_FLAG.VIEW, price, qty)
            if order is None:
                try: raw = response.json()
                except ValueError: raw = response.text
                return self._order_error(raw)
            return OrderResult(order=order)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
