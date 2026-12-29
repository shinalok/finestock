import re
import json

from loguru import logger

import finestock
from finestock.comm.api import API
from finestock.comm.rate_limit import Rule
from .market import KiwoomMarket
from .master import KiwoomMaster
from .order import KiwoomOrder
from .account import KiwoomAccount
from .realtime import KiwoomRealtime


class Kiwoom(KiwoomMarket, KiwoomMaster, KiwoomOrder, KiwoomAccount, KiwoomRealtime, API):
    # 실전 한도는 TR마다 따로 세고 서로 합산하지 않는다(키움 답변 2026-12-09·12-14). 표에 없는 TR은 초당 5회다.
    # 표의 값은 공식 API 가이드(2026-12-25 확인)이며, 초과 응답이 다른 한도를 알려 주면 그 값을 배워 쓴다.
    _TR_LIMITS = {
        "kt00001": 1, "kt00003": 1, "kt00007": 1, "kt00018": 1,  # 계좌 TR. 2026-11-12부터 1회
        # 시세·차트 TR. 2026-12-09부터 일시 감축해 3회이며, 되돌리는 시점은 키움이 따로 공지한다
        "ka10004": 3, "ka10080": 3, "ka10081": 3, "ka20005": 3, "ka20006": 3,
    }
    _DEFAULT_PER_SECOND = 5
    _ORDER_API_IDS = ("kt10000", "kt10001", "kt10002", "kt10003")

    def _per_second(self, api_id):
        return self._rate_limiter.learned.get(api_id) or self._TR_LIMITS.get(api_id, self._DEFAULT_PER_SECOND)

    def _rate_rule(self, url, headers):
        api_id = headers.get("api-id")
        if not api_id:
            return None
        if api_id in self._ORDER_API_IDS:
            return Rule((self._burst(api_id, self._per_second(api_id)),), order=True)
        return Rule((self._spaced(api_id, self._per_second(api_id)),), marks=(api_id, "query"))

    def __init__(self):
        super().__init__()
        self.headers["content-type"] = "application/json"

    @staticmethod
    def _rate_limit_message(response):
        """호출 한도 초과 응답(return_code 5, 1700~1702)이면 그 문구, 아니면 None."""
        try:
            body = response.json()
        except ValueError:
            return None
        message = str(body.get("return_msg") or "") if isinstance(body, dict) else ""
        return message if re.search(r"\[?170[012]:", message) else None

    def _rate_refusal(self, response, rule):
        """1700은 그 TR, 1701(전체)·1702(그룹)는 조회 전체를 쉬게 한다. 1700이 알려 준 한도는 배워 둔다."""
        message = self._rate_limit_message(response)
        if message is None:
            return None
        if "1700:" not in message:
            return "query"
        api_id = rule.keys[0]
        limit = re.search(r"유량=(\d+)", message)
        if limit and int(limit[1]) > 0:
            self._rate_limiter.learned[api_id] = int(limit[1])
        return api_id

    def _query_json(self, response, what):
        """조회 응답을 검증해 파싱한 dict를 돌려준다. HTTP 오류, JSON이 아닌 본문, 오류 코드(return_code/rt_cd가
        0이 아님)는 빈 결과로 바꾸지 않고 예외(raise self._query_failure)로 알린다. 코드가 아예 없으면 성공으로 본다."""
        if response.status_code != 200:
            try:
                raw = response.json()
            except ValueError:
                raw = None
            raise self._query_failure(raw, what)
        res = self._json(response)
        code = res.get("return_code", res.get("rt_cd")) if isinstance(res, dict) else None
        if not isinstance(res, dict) or (code is not None and str(code) != "0"):
            raise self._query_failure(res, what)
        return res

    # 거래량처럼 비어 올 수 있는 보조 값용. 빈 값은 0이고, 숫자가 아닌 값도 0으로 두되 경고한다.
    # 현재가처럼 없으면 안 되는 값에는 _price를 쓴다.
    def _parse_int(self, val):
        try:
            return int(val)
        except (TypeError, ValueError):
            if val not in (None, ""):
                logger.warning(f"[Kiwoom] 숫자가 아닌 값을 0으로 대신합니다: {val!r}")
            return 0

    def _parse_float(self, val):
        try:
            return float(val)
        except (TypeError, ValueError):
            if val not in (None, ""):
                logger.warning(f"[Kiwoom] 숫자가 아닌 값을 0으로 대신합니다: {val!r}")
            return 0.0

    @staticmethod
    def _price(value):
        """현재가. 전일대비 부호를 떼고, 비었거나 숫자가 아니면 0원으로 바꾸지 않고 ValueError를 낸다."""
        text = str(value if value is not None else "").strip()
        if not text:
            raise ValueError("price is empty")
        return abs(float(text))

    def oauth(self):
        data = {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "secretkey": self.app_secret,
        }
        header = {"Content-Type": "application/json; charset=UTF-8"}
        res = super().oauth(header=header, data=json.dumps(data))
        
        if res and 'token' in res:
             self.access_token = res['token']
             self.token_type = res.get('token_type', 'Bearer')
             self.token_expires_at = None  # 이전 토큰의 만료 시각을 새 토큰에 남기지 않는다(응답에 expires_in이 없다)
             self.headers['authorization'] = f"{self.token_type} {self.access_token}"
             
        return res

    _MULTI_PRICE_BATCH_SIZE = 30  # ka10095 1회 최대 30종목
    _MULTI_PRICE_INTERVAL = 0.25  # 공식 예제의 요청 간격은 0.2초

    @staticmethod
    def _strip_exchange_suffix(code):
        code = str(code).strip()
        for suffix in ("_NX", "_AL"):
            if code.endswith(suffix):
                return code[:-len(suffix)]
        return code

    @staticmethod
    def _resolve_index_code(code: str) -> str:
        raw = str(code).strip()
        upper = raw.upper()
        if upper in ("KOSPI", "1001", "0001", "001"):
            return "001"
        if upper in ("KOSDAQ", "2001", "101"):
            return "101"
        if upper in ("KOSPI200", "201"):  # 키움 업종코드 201 = KOSPI200 (ka20006/0J 문서)
            return "201"
        if upper in ("KOSDAQ150", "150"):  # 키움 업종코드 150 = KOSDAQ 150 (ka10101/ka20006 실서버 확인)
            return "150"
        return raw

    # --- 계좌별 주문체결내역 조회 ---------------------------------------------
    _HISTORY_MAX_PAGES = 100
    _HISTORY_INTERVAL = 0.25  # 공식 예제의 요청 간격은 0.2초

    @staticmethod
    def _history_required(row, key):
        value = row.get(key)
        if value is None or str(value).strip() == "":
            raise finestock.FinestockIncompleteHistoryError(f"Kiwoom order history response is missing {key}")
        return str(value).strip()
