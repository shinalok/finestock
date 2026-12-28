import json

from loguru import logger

import finestock
from finestock.comm import API
from finestock.comm.rate_limit import Rule
from .market import DbMarket
from .master import DbMaster
from .order import DbOrder
from .account import DbAccount
from .realtime import DbRealtime


class Db(DbMarket, DbMaster, DbOrder, DbAccount, DbRealtime, API):
    """
    DB증권(DB금융투자) Open API.

    - 모든 REST 호출은 POST + JSON, 요청은 {"In": {...}}, 응답은
      {"Out": {...}(, "Out1": [...] 등 부가 블록), "rsp_cd", "rsp_msg"} 봉투를 쓴다
      (LS의 CSPAT/rsp_cd 계열과 동일한 관례 — 성공 코드는 "00000").
    - 인증은 OAuth2 client_credentials(POST /oauth2/token, x-www-form-urlencoded)이지만
      필드명이 다른 브로커와 달라(access_token이 아니라 "token") oauth()를 오버라이드한다.
      REST 호출 인증은 Header의 "authorization"에 발급받은 토큰을 싣는다
      (set_access_token()이 "Bearer {token}"으로 채워주는 베이스 동작을 그대로 쓴다).
    - REST 도메인은 실전/모의투자가 동일하다(둘 다 openapi.dbsec.co.kr:8443) — 계좌번호와
      토큰으로 실전/모의가 구분되며, KIS처럼 별도 모의투자 도메인이 없다. 웹소켓만
      포트가 다르다(운영 7070 / 모의투자 17070, path.py의 Db/DbV가 구분).
    - 보유종목과 주문 이력은 cont_yn/cont_key 헤더로 연속 조회한다.
    - 웹소켓은 {"header": {"token", "tr_type"}, "body": {"tr_cd", "tr_key"}} 형태로
      구독을 등록/해제한다(tr_type 1:등록 2:해제 3:계좌등록). tr_key는 시장분류코드를
      2자리로 좌측정렬(공백 패딩)한 뒤 종목코드를 붙인 형태다(예: "J 005930").
    """

    RSP_OK = "00000"
    MIN_DATA_CNT = 2000  # 분차트조회(CHARTMIN) dataCnt 최대값

    # 경로(path.py 이름)별 초당 허용 건수(DB증권 공식 API 표의 TPS).
    _RATE_LIMITS = {
        "PRICE": 5, "MULTI_PRICE": 2, "ORDERBOOK": 3, "CHART": 4, "CHART_MIN": 4, "INVESTOR": 2, "INDEX_INVESTOR": 2,
        "STOCK_LIST": 3, "INDUSTRY_LIST": 2, "INDUSTRY_MEMBERS": 2,
        "BALANCE": 2, "DEPOSIT": 1, "ORDERABLE": 2, "ORDER_HISTORY": 2, "REALIZED_PNL": 1,
        "TRADING_HISTORY": 2,
    }

    _ORDER_LIMITS = {"ORDER": 10, "ORDER_MODIFY": 3, "ORDER_CANCEL": 3}
    _TOTAL_PER_SECOND = 20  # 앱(계좌) 전체 합산. 이 안에서는 서로 다른 API를 바로 이어 불러도 된다(공식 FAQ)
    _RATE_LIMIT_CODES = ("IGW00201",)  # 전체와 API별 중 무엇을 넘었는지는 알려 주지 않아 그 API만 쉰다

    def _rate_rule(self, url, headers):
        for name, per_second in self._RATE_LIMITS.items():
            if url == f"{self.DOMAIN}/{getattr(self, name)}":
                return Rule((self._spaced(name, per_second), self._burst("total", self._TOTAL_PER_SECOND)))
        for name, per_second in self._ORDER_LIMITS.items():
            if url == f"{self.DOMAIN}/{getattr(self, name)}":
                return Rule((self._burst(name, per_second), self._burst("total", self._TOTAL_PER_SECOND)), order=True)
        return None

    def __init__(self):
        super().__init__()
        self.headers["Content-Type"] = "application/json;charset=utf-8"
        self.headers["cont_yn"] = "N"
        self.headers["cont_key"] = ""
        self._notice_ack = None       # 마지막으로 보낸 주문통보 구독의 응답을 기다리는 asyncio.Event
        self._notice_retries = {}     # 채널 -> 10016으로 다시 신청한 횟수
        self._notice_tasks = set()    # 다시 신청하려고 기다리는 작업
        logger.debug("create DB Components")

    # ------------------------------------------------------------------
    # 인증
    # ------------------------------------------------------------------
    def oauth(self, header=None, data=None):
        header = header or {"Content-Type": "application/x-www-form-urlencoded"}
        data = data or {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "appsecretkey": self.app_secret,
            "scope": "oob",
        }
        url = f"{self.DOMAIN}/{self.OAUTH}"
        response = self._request("POST", url, headers=header, data=data, log_tag="Db.oauth")
        res = self._json(response)

        # DB증권 응답은 access_token이 아니라 "token" 필드를 쓴다.
        if response.status_code == 200 and "access_token" in res:
            self.set_access_token(res["access_token"])

        return res

    # ------------------------------------------------------------------
    # 공통 요청 헬퍼
    # ------------------------------------------------------------------
    def _post(self, path, in_body, log_tag=None):
        url = f"{self.DOMAIN}/{path}"
        header = self.headers.copy()
        body = {"In": in_body}
        response = self._request("POST", url, headers=header, data=json.dumps(body),
                                  log_tag=log_tag or "Db")
        return self._json(response)

    @staticmethod
    def _tr_key(code, market_div_code="J"):
        # 시장분류코드는 2자리 고정(부족하면 공백 패딩) + 종목코드. ex) "J 005930"
        return f"{market_div_code:<2}{code}"

    # ------------------------------------------------------------------
    # 시세
    # ------------------------------------------------------------------
    # 시장분류코드와 종목코드: KRX는 J와 종목코드, NXT는 NJ와 N-종목코드, 통합은 UJ와 U-종목코드
    @staticmethod
    def _market_and_symbol(code, exchange):
        return {
            finestock.QuoteExchange.KRX: ("J", code),
            finestock.QuoteExchange.NXT: ("NJ", f"N-{code}"),
            finestock.QuoteExchange.UNIFIED: ("UJ", f"U-{code}"),
        }[exchange]

    _MULTI_PRICE_BATCH_SIZE = 50  # MULTIPRICE 1회 최대 50종목
    _MULTI_PRICE_INTERVAL = 0.55  # MULTIPRICE 유량 2 TPS

    @staticmethod
    def _strip_exchange_prefix(code):
        code = str(code).strip()
        for prefix in ("N-", "U-"):
            if code.startswith(prefix):
                return code[len(prefix):]
        return code

    @staticmethod
    def _resolve_index_code(code: str) -> str:
        raw = str(code).strip()
        upper = raw.upper()
        if upper in ("KOSPI", "0001", "1001"):
            return "1001"
        if upper in ("KOSDAQ", "2001"):
            return "2001"
        if upper in ("KOSPI200", "3001"):  # U00 공식 예제 tr_key 주석 기준
            return "3001"
        if upper in ("KOSDAQ150", "2203"):
            return "2203"
        return raw

    # --- 체결/미체결 조회 (당일만) ------------------------------------------
    _HISTORY_MAX_PAGES = 100

    @staticmethod
    def _history_required(row, key):
        value = row.get(key)
        if value is None or str(value).strip() == "":
            raise finestock.FinestockIncompleteHistoryError(f"DB order history response is missing {key}")
        return str(value).strip()
