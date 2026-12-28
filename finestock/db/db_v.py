from loguru import logger

from .db import Db


class DbV(Db):
    """
    DB증권 모의투자. REST 도메인/엔드포인트는 실전과 동일하고(계좌번호·토큰으로 구분),
    웹소켓 포트만 다르다 — path.py의 DbV 항목(DOMAIN_WS)이 이미 그 차이를
    반영하므로 메서드 오버라이드는 필요 없다(NhV와 동일한 패턴).
    """

    def __init__(self):
        super().__init__()
        logger.debug("create DbV Components")
