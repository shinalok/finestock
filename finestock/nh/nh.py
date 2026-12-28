import json
from collections import deque

from loguru import logger

import finestock
from finestock.comm import API
from finestock.comm.rate_limit import Rule
from finestock.comm.support import PerThread
from .market import NhMarket
from .master import NhMaster
from .order import NhOrder
from .account import NhAccount
from .realtime import NhRealtime


class Nh(NhMarket, NhMaster, NhOrder, NhAccount, NhRealtime, API):
    """
    NH투자증권 나무(Namuh) Open API.

    - 모든 REST 호출은 POST + JSON, 요청은 {"Input_0": {...}}, 응답은
      rsp_cd/rsp_msg + Output_0(+Output_1...) + message 봉투를 사용한다.
    - 인증은 Authorization: Bearer {access_token} + x-client-id + x-client-secret 헤더.
    - 접근토큰발급(oauth2/token)은 모의투자 환경에서도 항상 운영 도메인(OAUTH_DOMAIN)에서만
      발급된다 — DOMAIN이 모의투자(moapi)로 바뀌는 NhV에서도 이 값은 고정이다.
    - 계좌번호(act_no)는 /n2/acctinfo 응답의 acct_no(11자리) 하나로 구성되며 별도의
      계좌상품코드 분리가 없다. set_account_info(account_num, account_num_sub)는 다른
      브로커와의 인터페이스 호환을 위해 유지하되, account_num_sub는 비워두거나(단일
      계좌번호를 account_num에 그대로 전달) 필요 시 account_num에 이어붙일 접미사로 쓴다.
    """

    RSP_OK = "00000"
    _CALLS_PER_SECOND = 4  # 조회 간격. 공식 한도는 AppKey 합산 초당 5회이고, 공식 SDK도 4회로 조절한다
    _TOTAL_PER_SECOND = 5  # 주문과 조회를 합산한 공식 한도
    _last_response = PerThread()  # 이 스레드가 받은 마지막 응답. 다음 페이지 정보(cts)가 헤더에 있다

    def _rate_rule(self, url, headers):
        if url == f"{self.OAUTH_DOMAIN}/{self.OAUTH}" or not url.startswith(f"{self.DOMAIN}/"):  # 토큰 발급·공개 파일
            return None
        total = self._burst("rest", self._TOTAL_PER_SECOND)
        if self._is_order_url(url):
            return Rule((total,), order=True)
        return Rule((self._spaced("rest", self._CALLS_PER_SECOND), total), marks=("rest", url))

    def _rate_refusal(self, response, rule):
        """IGW42903은 그 API만의 한도(APP+API), IGW42901(시스템 전체)·IGW42902(APP)는 앱 전체의 한도를 넘은 것이다."""
        try:
            body = response.json()
        except ValueError:
            return None
        code = str(body.get("rsp_cd") or "") if isinstance(body, dict) else ""
        if not code.startswith(self._RATE_LIMIT_PREFIX):
            return None
        return rule.keys[1] if code == "IGW42903" else rule.keys[0]

    def _is_order_url(self, url):
        return url in (f"{self.DOMAIN}/{path}" for path in (
            self.ORDER_CASH_BUY, self.ORDER_CASH_SELL, self.ORDER_CANCEL, self.ORDER_MODIFY))

    def __init__(self):
        super().__init__()
        self._notice_acks = {tr: deque() for tr in self._NOTICE_CHANNELS}
        self._notice_attempt = None
        self._notice_ack_timer = None
        logger.debug("create Nh Components")

    # ------------------------------------------------------------------
    # 인증
    # ------------------------------------------------------------------
    def set_oauth_info(self, app_key, app_secret):
        self._share_rate_limiter(app_key)
        self.app_key = app_key
        self.app_secret = app_secret
        self.headers['x-client-id'] = app_key
        self.headers['x-client-secret'] = app_secret

    def oauth(self):
        # 접근토큰발급은 모의투자 미제공 — 항상 운영 도메인(OAUTH_DOMAIN)에서만 발급받는다.
        url = f"{self.OAUTH_DOMAIN}/{self.OAUTH}"
        header = {"Content-Type": "application/x-www-form-urlencoded"}
        data = {
            "appkey": self.app_key,
            "appsecretkey": self.app_secret,
            "grant_type": "client_credentials",
            "scope": "oob",
        }
        response = self._request("POST", url, headers=header, data=data, log_tag="Nh.oauth")
        try:
            res = response.json()
        except ValueError:
            res = response.text

        if response.status_code == 200 and isinstance(res, dict) and "access_token" in res:
            self.set_access_token(res['access_token'])
        return res

    def get_account_list(self):
        """/n2/acctinfo — 보유 계좌 목록([{acct_no, acct_type}, ...]) 조회. 인터페이스 외 헬퍼."""
        res = self._post(self.ACCOUNT_LIST, {})
        if res.get('rsp_cd') == self.RSP_OK:
            return res.get('Output_0', [])
        raise self._query_failure(res, "get_account_list")

    def _act_no(self):
        if self.account_num_sub:
            return f"{self.account_num}{self.account_num_sub}"
        return self.account_num

    def _post(self, path, input_0, extra_headers=None):
        response, res = self._post_response(path, input_0, extra_headers)
        self._last_response = response
        return res

    _RATE_LIMIT_PREFIX = "IGW429"      # IGW42901 시스템 총 호출 초과, IGW42903 앱·API 호출 초과(2026-12-24 실측)

    def _post_response(self, path, input_0, extra_headers=None):
        """요청을 보내고 (response, 본문)을 돌려준다."""
        header = self.headers.copy()
        if extra_headers:
            header.update(extra_headers)
        response = self._request("POST", f"{self.DOMAIN}/{path}", headers=header,
                                 data=json.dumps({"Input_0": input_0}), log_tag="Nh")
        return response, self._json(response)

    # --- 일별 주문체결 조회 -------------------------------------------------
    _HISTORY_MAX_PAGES = 100
    # 조회 결과가 0건이면 Output_0 블록이 아예 오지 않는다(공식 문서). 이때 rsp_msg가 완료·없음을 뜻하면 빈 날로 본다.
    _HISTORY_EMPTY_MARKERS = ("완료", "없")

    @staticmethod
    def _history_required(row, key):
        value = row.get(key)
        if value is None or str(value).strip() == "":
            raise finestock.FinestockIncompleteHistoryError(f"NH order history response is missing {key}")
        return str(value).strip()
