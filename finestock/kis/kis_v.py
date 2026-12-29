from loguru import logger
import finestock
from finestock.comm.support import unsupported
from finestock.kis import Kis


class KisV(Kis):
    _TRADE_TR_ID = "H0STCNI9"
    _UNAVAILABLE_ON_SERVER = frozenset({"get_order_status"})  # 아래 get_order_status 주석 참고
    # 모의는 초당 한도가 훨씬 낮다(2026-10-30 실측: 0.3초 간격은 EGW00201이 나고, 0.6초도 조회 직후 정정·매도가
    # 두 번 실패했으며 1.5초 간격은 실패가 없었다). 조회와 주문이 같은 한도를 쓰는 것으로 보고 모든 요청에 건다.
    # 공식 공지(2026.04.20 기준)의 모의 한도는 앱키당 초당 1건이다. 서버가 재는 시각과의 오차만큼 여유를 둔다.
    _MIN_REQUEST_INTERVAL = 1.15  # 초
    _BALANCE_TR_ID = "VTTC8434R"
    _ORDERABLE_TR_ID = "VTTC8908R"  # 모의 매수가능조회(공식 예제 demo 분기). 모의 서버 응답 확인(2026-12-25)

    def __init__(self):
        super().__init__()
        logger.debug("create Kis_Test Components")


    def get_total_asset(self):
        """주식잔고조회의 총평가금액과 순자산. CTRP6548R은 모의 서버가 거부한다(EGW02006, 2026-12-29 실측).
        국내주식 평가금액과 D+2 예수금 기준이다. 합계는 페이지마다 같아 첫 페이지만 받는다."""
        block = self._balance_pages("get_total_asset", stop_fn=lambda res: True)[0].get("output2")
        row = block[0] if isinstance(block, list) and block else block
        return finestock.TotalAsset(self._asset_amount(row, "tot_evlu_amt"), self._asset_amount(row, "nass_amt"),
                                    "DOMESTIC_STOCK", f"{self._BALANCE_TR_ID}.tot_evlu_amt")

    @unsupported
    def get_holidays(self, first, last):
        """국내휴장일조회(CTCA0903R)는 실전 전용이라 모의투자에서는 지원하지 않는다."""
        raise NotImplementedError("KisV.get_holidays is not supported; CTCA0903R is live-only")

    @unsupported
    def get_realized_pnl(self, frdate, todate, code=""):
        """기간별매매손익현황조회(TTTC8715R)는 공식 예제에 모의 TR이 없어 모의투자에서는 지원하지 않는다."""
        raise NotImplementedError("KisV.get_realized_pnl is not supported; TTTC8715R has no demo TR")

    @unsupported
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """수수료·세금을 주는 TTTC8715R이 공식 예제에 모의 TR이 없어 모의투자에서는 지원하지 않는다."""
        raise NotImplementedError("KisV.get_trade_history is not supported; TTTC8715R has no demo TR")

    def _daily_ccld_tr_id(self, older):
        return "VTSC9215R" if older else "VTTC0081R"

    def do_order(self, code, buy_flag, price, qty, excg_id_dvsn_cd="KRX", *, order_type=None, max_retries=0,
                 connect_timeout=None, read_timeout=None, throttle=True):
        # TR ID 변경 배경은 Kis.do_order 주석 참고(2025-03 NXT 도입 이후 개편). 인자 설명도 같다.
        # 모의투자는 애프터마켓(16:00~20:00) 세션을 운영하지 않아 after_* 주문 시 40580000(장종료)으로 거절될 수 있다.
        tr_id = "VTTC0012U" if buy_flag == finestock.ORDER_FLAG.BUY else "VTTC0011U"  # [모의]매수/매도
        return self._place_order(tr_id, code, buy_flag, price, qty, excg_id_dvsn_cd, order_type, max_retries,
                                 connect_timeout, read_timeout, throttle)

    # get_order_status는 오버라이드하지 않는다 — koreainvestment/open-trading-api의
    # inquire_psbl_rvsecncl.py 원본에 env_dv(real/demo) 분기 자체가 없고 tr_id가
    # "TTTC0084R" 하나로 고정돼 있다(VTTC 변형이 존재하지 않는다).
    #
    # 다만 모의투자(openapivts) 서버에 TTTC0084R로 실제 호출해보면
    # rt_cd=1, msg_cd=EGW02006, msg1="모의투자 TR 이 아닙니다."로 거부된다 —
    # VTTC0084R도 rt_cd=1, msg_cd=OPSQ0002("없는 서비스 코드 입니다")로 거부됐다.
    # 즉 TR ID를 뭘 쓰든 문제가 아니라, 주식정정취소가능주문조회 자체가 KIS
    # 모의투자 서버에는 없는 기능으로 보인다(실전에서만 쓸 수 있을 것으로 예상되며,
    # 실전 계좌로는 아직 검증하지 못했다). 그래서 KisV로는 지금 이 메서드가 항상
    # FinestockAPIError로 실패한다(조회 실패를 빈 목록으로 바꾸지 않는다).

    def do_order_cancel(self, order_num, code, qty, krx_fwdg_ord_orgno="",
                        ord_dvsn="00", qty_all_ord_yn="Y", excg_id_dvsn_cd="KRX", *, order_type=None, max_retries=0,
                        connect_timeout=None, read_timeout=None, throttle=True):
        return self._order_rvsecncl("VTTC0013U", "02", order_num, code, 0, qty,
                                    krx_fwdg_ord_orgno, self._resolve_rvse_ord_dvsn(order_type, ord_dvsn), qty_all_ord_yn, excg_id_dvsn_cd, max_retries,
                                    connect_timeout, read_timeout, throttle)

    def do_order_modify(self, order_num, code, price, qty, krx_fwdg_ord_orgno="",
                        ord_dvsn="00", qty_all_ord_yn="Y", excg_id_dvsn_cd="KRX", *, order_type=None, max_retries=0,
                        connect_timeout=None, read_timeout=None, throttle=True):
        return self._order_rvsecncl("VTTC0013U", "01", order_num, code, price, qty,
                                    krx_fwdg_ord_orgno, self._resolve_rvse_ord_dvsn(order_type, ord_dvsn), qty_all_ord_yn, excg_id_dvsn_cd, max_retries,
                                    connect_timeout, read_timeout, throttle)


