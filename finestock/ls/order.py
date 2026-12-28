"""LS 주문·정정·취소. LS 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock


class LSOrder:
    def do_order(self, code, buy_flag, price, qty):
        url = f"{self.DOMAIN}/{self.ORDER}"
        header = self.headers.copy()
        header["tr_cd"] = "CSPAT00601"
        order_code = "1" if buy_flag == finestock.ORDER_FLAG.SELL else "2"
        OrdprcPtnCode = "03" if price == 0 else "00"  #00: 지정가, 03: 시장가
        body = {
            "CSPAT00601InBlock1": {
                "IsuNo": code,
                "OrdQty": qty,
                "OrdPrc": price,
                "BnsTpCode": order_code,
                "OrdprcPtnCode": OrdprcPtnCode,
                "MgntrnCode": "000",
                "LoanDt": "",
                "OrdCndiTpCode": "0"
            }
        }

        try:
            response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS.do_order")
            res = self._json(response)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)

        data1 = res.get('CSPAT00601OutBlock1') or {}
        data2 = res.get('CSPAT00601OutBlock2') or {}
        return self._order_answer(res, res.get('rsp_cd') in ("00040", "00039"), data2.get('OrdNo'), lambda _: (
            finestock.Order(data1.get('IsuNo') or code, data2.get('IsuNm', ''), data1.get('OrdPrc', price),
                            data1.get('OrdQty', qty), buy_flag, data2['OrdNo'], data2.get('OrdTime'),
                            data2.get('AcntNm'), data1.get('AcntNo'))))

    def do_order_cancel(self, order_num, code, qty):
        from finestock.comm.error_response import OrderResult
        url = f"{self.DOMAIN}/{self.ORDER}"
        header = self.headers.copy()
        header["tr_cd"] = "CSPAT00801"
        body = {
            "CSPAT00801InBlock1": {
                "OrgOrdNo": int(order_num),
                "IsuNo": code,
                "OrdQty": qty
            }
        }

        try:
            response = self._request("POST", url, headers=header, data=json.dumps(body), log_tag="LS.do_order_cancel")
            res = self._json(response)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)

        if res.get('rsp_cd') == "00156":
            data1 = res['CSPAT00801OutBlock1']
            data2 = res['CSPAT00801OutBlock2']

            return OrderResult(order=finestock.Order(data1['IsuNo'], data2['IsuNm'], 0, 0, finestock.ORDER_FLAG.VIEW,
                                                     data1['OrgOrdNo'], data2['OrdTime'], account_num=data1.get("AcntNo")),
                               change_order_num=data2.get("OrdNo"))
        if self.api_type == "LSV" and res.get("rsp_cd") == "00463":
            data1 = res.get("CSPAT00801OutBlock1")
            data2 = res.get("CSPAT00801OutBlock2")
            if isinstance(data1, dict) and isinstance(data2, dict):
                original = str(data1.get("OrgOrdNo", "")).strip().lstrip("0")
                if original and original == str(body["CSPAT00801InBlock1"]["OrgOrdNo"]):
                    return OrderResult(order=finestock.Order(
                        data1.get("IsuNo") or code, data2.get("IsuNm", ""), 0, 0, finestock.ORDER_FLAG.VIEW,
                        data1["OrgOrdNo"], data2.get("OrdTime"), account_num=data1.get("AcntNo")),
                        change_order_num=data2.get("OrdNo"))
        # 모르는 코드라도 취소 주문번호가 있으면 거절로 단정하지 않는다
        data2 = res.get("CSPAT00801OutBlock2")
        return self._order_answer(res, False, data2.get("OrdNo") if isinstance(data2, dict) else None, None)

    def do_order_modify(self, order_num, code, price, qty, *, order_type=None):
        """CSPAT00701 현물정정주문. 접수 시 새 주문번호를 가진 Order를 담은 OrderResult를 반환한다.

        order_type: None(기본, price==0이면 시장가) / "limit"(price>0 필수) / "market"(시장가).
        qty는 정정할 수량이다. 응답은 접수 결과이며 체결 완료가 아니다.
        명세에 성공 코드 목록이 없어 양수 OrdNo를 접수 근거로 사용한다.
        네트워크/응답 오류 시 자동 재전송하지 않고 error(result_unknown=True)를 담아 돌려준다.
        """
        import math

        if order_type not in (None, "limit", "market"):
            raise ValueError(f"order_type must be None, 'limit' or 'market': {order_type!r}")
        if order_type == "limit" and price <= 0:
            raise ValueError("limit order requires price > 0")
        original_num = str(order_num)
        if not original_num.isascii() or not original_num.isdigit() or int(original_num) <= 0:
            raise ValueError("order_num must be a positive integer order number")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code is required")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            raise ValueError("qty must be a positive integer")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price < 0:
            raise ValueError("price must be a finite non-negative number")
        # 문서: 모의투자 일반 주식은 A+종목코드. ELW(J)/ETN(Q) 접두사는 유지.
        issue = code
        if self.api_type == "LSV" and len(code) == 6 and code.isascii() and code.isdigit():
            issue = "A" + code
        header = self.headers.copy()
        header.update({"tr_cd": "CSPAT00701", "tr_cont": "N", "tr_cont_key": ""})
        body = {"CSPAT00701InBlock1": {
            "OrgOrdNo": int(original_num), "IsuNo": issue, "OrdQty": qty,
            "OrdprcPtnCode": "03" if order_type == "market" or (order_type is None and price == 0) else "00",
            "OrdCndiTpCode": "0", "OrdPrc": price,
        }}
        try:
            response = self._request(
                "POST", f"{self.DOMAIN}/{self.ORDER}", headers=header,
                data=json.dumps(body), log_tag="LS.do_order_modify")
            res = self._json(response)
            return self._modify_result(response, res)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            # 요청이 전달됐는지, 처리됐는지 알 수 없다. 자동 재전송하지 않고 표준 오류로 알린다.
            return self._order_error(error=error)

    def _modify_result(self, response, res):
        """CSPAT00701 응답을 OrderResult로. 응답 형식이 깨졌으면 FinestockAPIError(처리 여부 불명)."""
        import math
        from finestock.comm.error_response import OrderResult
        if response.status_code != 200:
            logger.error("[LS.do_order_modify] HTTP rejection: {}", response.status_code)
            return self._order_error(res if isinstance(res, dict) else None)
        if not isinstance(res, dict):
            raise finestock.FinestockAPIError("Invalid LS modification response")
        data2 = res.get("CSPAT00701OutBlock2")
        if data2 is None:
            if res.get("rsp_cd"):
                logger.warning("[LS.do_order_modify] No order acknowledgement; rsp_cd={}", res["rsp_cd"])
                return self._order_error(res)
            raise finestock.FinestockAPIError("Missing LS modification response block")
        if not isinstance(data2, dict):
            raise finestock.FinestockAPIError("Invalid LS modification response block")
        number = data2.get("OrdNo")
        if number in (0, "0", "", None):
            if "OrdNo" not in data2:
                raise finestock.FinestockAPIError("Missing LS modification order number")
            logger.warning("[LS.do_order_modify] Order not accepted; rsp_cd={}", res.get("rsp_cd"))
            return self._order_error(res)
        try:
            if isinstance(number, bool) or not str(number).isascii() or not str(number).isdigit() or int(number) <= 0:
                raise ValueError("Invalid order number")
            data1 = res["CSPAT00701OutBlock1"]
            returned_price = float(data1["OrdPrc"])
            returned_qty = int(data1["OrdQty"])
            if not math.isfinite(returned_price) or returned_price < 0 or returned_qty <= 0:
                raise ValueError("Invalid order price/quantity")
            flag = {"1": finestock.ORDER_FLAG.SELL, "2": finestock.ORDER_FLAG.BUY}[str(data2["BnsTpCode"])]
            return OrderResult(order=finestock.Order(
                code=data1["IsuNo"], name=data2.get("IsuNm", ""),
                price=int(returned_price) if returned_price.is_integer() else returned_price,
                qty=returned_qty, order_flag=flag, order_num=str(number),
                order_time=data2.get("OrdTime"), id=data2.get("AcntNm"),
                account_num=data1.get("AcntNo")))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise finestock.FinestockAPIError("Invalid LS modification acknowledgement") from exc
