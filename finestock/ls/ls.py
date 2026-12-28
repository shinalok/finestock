from loguru import logger

import finestock
from finestock.comm import API
from finestock.comm.rate_limit import Rule
from .market import LSMarket
from .master import LSMaster
from .order import LSOrder
from .account import LSAccount
from .realtime import LSRealtime


class LS(LSMarket, LSMaster, LSOrder, LSAccount, LSRealtime, API):
    # TR별 초당 전송 건수(LS 공식 TR 가이드의 transactionPerSec). 주문(CSPAT*)은 늦추지 않으므로 넣지 않는다.
    _RATE_LIMITS = {
        "t0424": 2, "t0425": 2, "t1101": 10, "t1102": 10, "t1516": 1, "t1665": 1, "t1702": 1, "t1809": 1,
        "t1859": 1, "t1866": 1, "t8407": 5, "t8409": 1, "t8424": 1, "t8429": 1, "t8436": 2, "t8451": 1, "t8452": 1,
        "CDPCQ04700": 1, "CSPAQ12200": 1, "CSPAQ13700": 1, "CSPBQ00200": 1,
    }

    _ORDER_LIMITS = {"CSPAT00601": 10, "CSPAT00701": 3, "CSPAT00801": 3}  # 주문·정정·취소
    _RATE_LIMIT_CODES = ("IGW00201",)
    _RATE_LIMIT_WAITS = (2, 4, 8)  # 초. 실전에서 2~4초 쉬면 풀렸다(2026-12-24)

    def _rate_rule(self, url, headers):
        tr_cd = headers.get("tr_cd")
        if tr_cd in self._ORDER_LIMITS:
            return Rule((self._burst(tr_cd, self._ORDER_LIMITS[tr_cd]),), order=True)
        return Rule((self._spaced(tr_cd, self._RATE_LIMITS[tr_cd]),)) if tr_cd in self._RATE_LIMITS else None

    def __init__(self):
        super().__init__()
        logger.debug("create LS Components")
        self.headers["tr_cont"] = "N"
        self.headers["tr_cont_key"] = ""
        self.stock_master = None

    def oauth(self):
        data = {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "appsecretkey": self.app_secret,
            "scope": "oob"
        }
        return super().oauth(data=data)

    def _query_block(self, res, block, what, ok="00000"):
        """조회 응답에서 데이터 블록을 꺼낸다. 성공 코드가 아니거나 블록이 없으면 예외다.

        LS는 없어진 TR이나 없는 코드에도 rsp_cd=00000(정상)을 준다(2026-12-24 실서버 t8418). 코드만 믿으면
        이유를 알 수 없는 KeyError가 나거나 빈 결과로 보인다. ok=None이면 성공 코드를 확인하지 못한 TR이라 블록만 본다.
        """
        if (ok is not None and res.get("rsp_cd") != ok) or block not in res:
            raise self._query_failure(res, what)
        return res[block]

    @staticmethod
    def _resolve_index_code(code: str) -> str:
        raw = str(code).strip()
        upper = raw.upper()
        if upper in ("KOSPI", "1001", "0001", "001"):
            return "001"
        if upper in ("KOSDAQ", "2001", "301"):
            return "301"
        if upper in ("KOSPI200", "101"):  # LS 업종코드 101 = KP200 (IJ_/BM_ tr_key 설명)
            return "101"
        if upper in ("KOSDAQ150", "405"):  # LS 업종코드 405 = KOSDAQ 150 (t8424/t8429 실서버 확인)
            return "405"
        return raw

    # --- 주문체결 내역 조회 -------------------------------------------------
    _HISTORY_MAX_PAGES = 100

    @staticmethod
    def _history_required(row, key):
        value = row.get(key)
        if value is None or str(value).strip() == "":
            raise finestock.FinestockIncompleteHistoryError(f"LS order history response is missing {key}")
        return str(value).strip()
