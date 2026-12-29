from loguru import logger
from finestock.comm.support import unsupported
from finestock.kiwoom.kiwoom import Kiwoom

class KiwoomV(Kiwoom):
    """
    Kiwoom Mock Investment Version
    """
    _MASTER_INTERVAL = 1.05  # 모의는 같은 TR 초당 1회

    _TR_LIMITS = {}
    _DEFAULT_PER_SECOND = 1  # 모의는 주문과 조회 모두 같은 TR마다 초당 1회다

    def __init__(self):
        super().__init__()
        logger.debug("create KiwoomV Components")

    @unsupported
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """위탁종합거래내역(kt00015)은 모의투자에서 제공되지 않는다(2026-12-29 실측, return_code 20)."""
        raise NotImplementedError("KiwoomV.get_trade_history is not supported; kt00015 is live-only")
