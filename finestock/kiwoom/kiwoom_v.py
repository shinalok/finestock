from loguru import logger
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
