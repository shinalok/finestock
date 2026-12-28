"""KIS 주문·정정·취소. Kis 클래스가 상속해 쓴다."""
import json

from loguru import logger

import finestock
from finestock.comm.api import redact


class KisOrder:
    @staticmethod
    def _order_dvsn(order_type, price):
        """주문구분(ORD_DVSN)과 주문단가(ORD_UNPR). order_type=None이면 기존 동작(price==0이면 시장가)."""
        valid_types = (None, "limit", "market", "after_limit", "after_best", "after_first")
        if order_type not in valid_types:
            raise ValueError(f"order_type must be None, 'limit', 'market', 'after_limit', 'after_best' or 'after_first': {order_type!r}")
        if order_type in ("limit", "after_limit") and price <= 0:
            raise ValueError(f"{order_type} order requires price > 0")
        if order_type == "after_limit":
            return "41", str(price)  # KRX애프터마켓지정가
        if order_type == "after_best":
            return "44", "0"  # KRX애프터마켓최유리지정가
        if order_type == "after_first":
            return "47", "0"  # KRX애프터마켓최우선지정가




        if order_type == "market" or (order_type is None and price == 0):
            return "01", "0"  # 시장가
        return "00", str(price)  # 지정가

    def _place_order(self, tr_id, code, buy_flag, price, qty, excg_id_dvsn_cd, order_type, max_retries,
                     connect_timeout=None, read_timeout=None, throttle=True):
        dvsn, unpr = self._order_dvsn(order_type, price)
        timeout = self._call_timeout(connect_timeout, read_timeout)
        url = f"{self.DOMAIN}/{self.ORDER}"
        header = self.headers.copy()
        header["tr_id"] = tr_id
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            "PDNO": code,  # 종목코드
            "ORD_DVSN": dvsn,  # 주문구분(00: 지정가, 01: 시장가, 41: 애프터지정가, 44: 애프터최유리, 47: 애프터최우선)
            "ORD_QTY": str(qty),  # 주문수량
            "ORD_UNPR": unpr,  # 주문단가
            "EXCG_ID_DVSN_CD": excg_id_dvsn_cd,  # 거래소ID구분코드(KRX/NXT/SOR)
            "SLL_TYPE": "",  # 매도유형(매도 주문에서만 쓰임 — 01/02/05)
            "CNDT_PRIC": ""  # 조건가격(스탑지정가 등에서만 쓰임)
        }

        try:
            res = self._throttled_request("POST", url, headers=header, data=json.dumps(param),
                                          log_tag=f"{self.api_type}.do_order", max_retries=max_retries,
                                          timeout=timeout, throttle=throttle)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        logger.debug(f"[{self.api_type}.do_order] response: {redact(res)}")

        data = res.get('output') if isinstance(res.get('output'), dict) else {}
        result = self._order_answer(res, res.get('rt_cd') == "0", data.get('ODNO'), lambda _: finestock.Order(
            code, '', price, qty, buy_flag, data['ODNO'], data.get('ORD_TMD'),
            krx_fwdg_ord_orgno=data.get('KRX_FWDG_ORD_ORGNO')))
        if not result.ok:
            logger.error(f"[{self.api_type}.do_order] 주문 실패: {result.error}")
        return result

    def do_order(self, code, buy_flag, price, qty, excg_id_dvsn_cd="KRX", *, order_type=None, max_retries=0,
                 connect_timeout=None, read_timeout=None, throttle=True):
        """주식 주문(현금). 응답 유실 시 재전송하지 않는 것이 기본이다.

        2025-03 넥스트레이드(NXT) 도입 이후 KIS 주식주문(현금) TR이 거래소 라우팅을 지원하는
        TTTC0012U(매수)/TTTC0011U(매도)로 바뀌었다(구 TTTC0802U/TTTC0801U는 더 이상 공식 예제에 등장하지
        않는다 — koreainvestment/open-trading-api examples_llm/domestic_stock/order_cash 기준).
        excg_id_dvsn_cd로 거래소를 고른다("KRX"/"NXT"/"SOR" — SOR은 스마트오더라우팅). 기본은 KRX.

        order_type: None(기본, 기존 동작: price==0이면 시장가) / "limit"(price>0 필수, 아니면 ValueError) /
            "market"(price 무시, 시장가로 0 전송) / "after_limit"(KRX 애프터마켓 지정가, price>0 필수, ORD_DVSN="41") /
            "after_best"(KRX 애프터마켓 최유리지정가, ORD_DVSN="44", ORD_UNPR="0") /
            "after_first"(KRX 애프터마켓 최우선지정가, ORD_DVSN="47", ORD_UNPR="0").
            계산 오류로 생긴 price 0이 시장가가 되는 것을 막으려면
            "limit"를 명시한다.
        max_retries: 호출 제한(EGW00201) 응답을 받았을 때 다시 보내는 횟수. 기본 0 = 한 번만 보낸다.
            이 응답이 "미접수"임을 KIS가 보장하지 않으므로, 실패 시 결과의 error.code가 RATE_LIMITED여도
            접수 여부는 불명으로 보고 주문 조회로 확인한 뒤 다시 낸다.
        connect_timeout/read_timeout: 이 호출의 (연결, 응답 읽기) 제한 초. 생략하면 DEFAULT_TIMEOUT(3, 10)이고,
            하나만 주면 나머지는 기본값이다. 읽기 타임아웃은 요청이 이미 전송됐을 수 있으므로 결과가 불명이다
            (error.result_unknown=True) — 연결 실패와 구분하지 않고 모두 불명으로 둔다.
        throttle: True(기본)면 직전 요청과 _MIN_REQUEST_INTERVAL(실전 0.35초, 모의 1.15초) 간격을 맞추려고 그만큼까지 잔다. False면 자지 않고 바로 보낸다.
            이때 EGW00201(초당 거래건수 초과)은 호출자가 간격을 두어 피한다.
        """
        tr_id = "TTTC0012U" if buy_flag == finestock.ORDER_FLAG.BUY else "TTTC0011U"  # [실전]매수/매도
        return self._place_order(tr_id, code, buy_flag, price, qty, excg_id_dvsn_cd, order_type, max_retries,
                                 connect_timeout, read_timeout, throttle)

    def _order_rvsecncl(self, tr_id, rvse_cncl_dvsn_cd, order_num, code, price, qty,
                         krx_fwdg_ord_orgno, ord_dvsn, qty_all_ord_yn, excg_id_dvsn_cd, max_retries=0,
                         connect_timeout=None, read_timeout=None, throttle=True):
        """
        주식주문(정정취소) 공통 호출. KIS는 정정(01)과 취소(02)를 같은 TR/엔드포인트로
        처리한다 — koreainvestment/open-trading-api examples_llm/domestic_stock/
        order_rvsecncl/order_rvsecncl.py 기준. do_order_cancel/do_order_modify가
        rvse_cncl_dvsn_cd만 다르게 이 메서드를 호출한다.

        krx_fwdg_ord_orgno는 do_order()가 반환한 Order.krx_fwdg_ord_orgno 값을 그대로
        넘겨야 한다 — KIS가 브로커/지점 라우팅에 쓰는 값이라 임의로 채울 수 없다.
        """
        if not krx_fwdg_ord_orgno:
            raise ValueError("krx_fwdg_ord_orgno is required: pass Order.krx_fwdg_ord_orgno from do_order()")
        timeout = self._call_timeout(connect_timeout, read_timeout)

        url = f"{self.DOMAIN}/{self.ORDER_RVSECNCL}"
        header = self.headers.copy()
        header["tr_id"] = tr_id
        param = {
            "CANO": self.account_num,
            "ACNT_PRDT_CD": self.account_num_sub,
            "KRX_FWDG_ORD_ORGNO": krx_fwdg_ord_orgno,  # 한국거래소전송주문조직번호(원주문 응답값)
            "ORGN_ODNO": order_num,  # 원주문번호
            "ORD_DVSN": ord_dvsn,  # 주문구분(00: 지정가, 01:시장가)
            "RVSE_CNCL_DVSN_CD": rvse_cncl_dvsn_cd,  # 정정취소구분코드(01: 정정, 02: 취소)
            "ORD_QTY": str(qty),  # 주문수량(잔량 전부면 QTY_ALL_ORD_YN=Y이므로 무시됨)
            "ORD_UNPR": str(price),  # 주문단가(취소면 의미 없음)
            "QTY_ALL_ORD_YN": qty_all_ord_yn,  # 잔량전부주문여부(Y: 전량, N: 일부)
            "EXCG_ID_DVSN_CD": excg_id_dvsn_cd  # 거래소ID구분코드(KRX/NXT/SOR)
        }

        try:
            res = self._throttled_request("POST", url, headers=header, data=json.dumps(param),
                                          log_tag=f"{self.api_type}._order_rvsecncl", max_retries=max_retries,
                                          timeout=timeout, throttle=throttle)
        except (finestock.FinestockNetworkError, finestock.FinestockAPIError) as error:
            return self._order_error(error=error)
        logger.debug(f"[{self.api_type}] response: {redact(res)}")

        data = res.get('output') if isinstance(res.get('output'), dict) else {}
        result = self._order_answer(res, res.get('rt_cd') == "0", data.get('ODNO'), lambda _: finestock.Order(
            code, '', price, qty, finestock.ORDER_FLAG.VIEW, data['ODNO'], data.get('ORD_TMD'),
            krx_fwdg_ord_orgno=data.get('KRX_FWDG_ORD_ORGNO', krx_fwdg_ord_orgno)))
        if not result.ok:
            logger.error(f"[{self.api_type}._order_rvsecncl] 정정/취소 실패: {result.error}")
        return result

    def _resolve_rvse_ord_dvsn(self, order_type, ord_dvsn):
        if order_type is not None:
            dvsn, _ = self._order_dvsn(order_type, 1)
            return dvsn
        return ord_dvsn

    def do_order_cancel(self, order_num, code, qty, krx_fwdg_ord_orgno="",
                        ord_dvsn="00", qty_all_ord_yn="Y", excg_id_dvsn_cd="KRX", *, order_type=None, max_retries=0,
                        connect_timeout=None, read_timeout=None, throttle=True):
        # qty_all_ord_yn="Y"(기본값)이면 잔량 전부를 취소하므로 qty는 무시된다.
        # 일부만 취소하려면 qty_all_ord_yn="N"과 함께 실제 취소 수량을 qty로 넘긴다.
        # connect_timeout/read_timeout/throttle은 do_order와 같다.
        return self._order_rvsecncl("TTTC0013U", "02", order_num, code, 0, qty,
                                    krx_fwdg_ord_orgno, self._resolve_rvse_ord_dvsn(order_type, ord_dvsn), qty_all_ord_yn, excg_id_dvsn_cd, max_retries,
                                    connect_timeout, read_timeout, throttle)

    def do_order_modify(self, order_num, code, price, qty, krx_fwdg_ord_orgno="",
                        ord_dvsn="00", qty_all_ord_yn="Y", excg_id_dvsn_cd="KRX", *, order_type=None, max_retries=0,
                        connect_timeout=None, read_timeout=None, throttle=True):
        # 정정 가능 수량은 원주문 수량을 넘을 수 없다(원주문의 미체결 수량 이하만 가능).
        return self._order_rvsecncl("TTTC0013U", "01", order_num, code, price, qty,
                                    krx_fwdg_ord_orgno, self._resolve_rvse_ord_dvsn(order_type, ord_dvsn), qty_all_ord_yn, excg_id_dvsn_cd, max_retries,
                                    connect_timeout, read_timeout, throttle)
