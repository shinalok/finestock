import json
import re
import time

from loguru import logger

import finestock
from finestock.comm import API
from finestock.comm.api import redact
from finestock.comm.rate_limit import RETRY, Limit, Rule
from .market import KisMarket
from .master import KisMaster
from .order import KisOrder
from .account import KisAccount
from .realtime import KisRealtime


class Kis(KisMarket, KisMaster, KisOrder, KisAccount, KisRealtime, API):
    _TRADE_TR_ID = "H0STCNI0"
    _INDEX_TR_ID = "H0UPCNT0"
    _INDEX_RECORD_FIELDS = 30
    _INDEX_CODES = {"KOSPI": "0001", "KOSDAQ": "1001", "KOSPI200": "2001", "KOSDAQ150": "3003"}

    # 초당 거래건수 제한(EGW00201, 원장 쪽은 EGW00215) 대응. 요청 사이 최소 간격을 둬서 미리 제한에
    # 걸리지 않게 하고(쓰로틀링), 그래도 한도 초과 응답을 받으면 짧게 쉬었다가
    # 재시도한다. 모의투자(KisV)는 이 제한이 더 빡빡해서 특히 도움이 된다.
    # 공식 공지(2026.04.20 기준)의 실전 한도는 앱키당 초당 18건이고, 새로 신청한 앱키는 3일 동안 초당 3건이다.
    # 어느 앱키든 넘지 않게 초당 3건 아래로 맞춘다. 모의는 KisV가 더 길게 덮어쓴다. 근거: doc/api/kis/호출제한.md
    _MIN_REQUEST_INTERVAL = 0.35  # 초
    # EGW00201은 이 앱키의 한도, EGW00215는 모든 고객이 함께 쓰는 잔고조회 원장의 한도(초당 120건)를 넘은 것이다.
    _RATE_LIMIT_MSG_CDS = ("EGW00201", "EGW00215")
    _MAX_RETRIES = 3

    def __init__(self):
        super().__init__()
        self.approval_key = None
        self.hts_id = None
        self._index_min_rows = {}  # 이미 받은 지수 분봉. 서버가 최근 102행만 주어 이어 붙이는 데 쓴다
        self._notice_keys = {}  # tr_id -> (key, iv). 구독 응답으로 받는, 체결통보 복호화용 AES 키
        self.headers_rt = {"custtype": "P", "tr_type": "1", "content-type": "utf-8"}
        logger.debug("create Kis Components")

    def _rate_rule(self, url, headers):
        """토큰과 실시간 접속키 발급은 각각 초당 1건이다. 나머지 조회·주문 간격은 _throttle이 맡는다."""
        if url in (f"{self.DOMAIN}/{self.OAUTH}", f"{self.DOMAIN}/oauth2/Approval"):
            return Rule((self._spaced(url, 1),))
        return None

    def _rest_rule(self, order=False):
        return Rule((Limit("rest", self._MIN_REQUEST_INTERVAL),), order=order)

    def _throttle(self, order=False, retry_after=None):
        """차례가 올 때까지 기다린다. 주문은 밀린 조회보다 먼저 나간다. retry_after는 거부된 뒤 쉴 시간(초)이다."""
        if retry_after is None:
            self._rate_limiter.wait(self._rest_rule(order))
        else:
            self._rate_limiter.wait(self._rest_rule(order), RETRY, delay=retry_after)

    def _throttled_response(self, method, url, headers=None, params=None, data=None, log_tag=None,
                            max_retries=None, timeout=None, throttle=True):
        """
        쓰로틀링/재시도를 얹은 요청. (response, 파싱된 JSON dict)를 돌려준다 — 연속조회가 응답 헤더
        (tr_cont)를 봐야 해서 response도 함께 준다.

        재시도는 EGW00201·EGW00215(초당 거래건수 초과) 응답을 받았을 때만 한다. 네트워크 오류·timeout은 재전송하지
        않는다. max_retries=None이면 기본값(_MAX_RETRIES)을 쓰고, 0이면 재시도 없이 한 번만 보낸다.
        주문·정정·취소처럼 상태를 바꾸는 호출은 0으로 보낸다(do_order 등).
        timeout은 (connect, read) 초이며 None이면 DEFAULT_TIMEOUT이다. throttle=False면 요청 사이 최소 간격을
        맞추려고 자지 않는다(보낸 시각은 기록하므로 뒤따르는 조회의 간격에는 반영된다).
        """
        retries = self._MAX_RETRIES if max_retries is None else max_retries
        if retries < 0:
            raise ValueError("max_retries must be >= 0")
        order = method == "POST"  # 이 경로의 POST는 주문·정정·취소뿐이다
        for attempt in range(retries + 1):
            if attempt:  # 한도 초과 뒤의 재전송은 throttle=False여도 쉬었다가 보낸다
                started = time.monotonic()
                self._throttle(order, retry_after=2 ** (attempt - 1))  # 1초, 2초, 4초
                self._count_retry(time.monotonic() - started)
            elif throttle:
                with self._count_pace():
                    self._throttle(order)
            else:
                self._rate_limiter.record(self._rest_rule(order))
            response = self._request(method, url, headers=headers, params=params, data=data, timeout=timeout,
                                     log_tag=log_tag)
            res = self._json(response)
            if res.get("msg_cd") not in self._RATE_LIMIT_MSG_CDS:
                return response, res
            logger.warning(f"[{log_tag or self.api_type}] 초당 거래건수 제한({res.get('msg_cd')}) "
                            f"응답 ({attempt + 1}/{retries + 1}회)")
            if res.get("msg_cd") == "EGW00201":  # 같은 앱키를 쓰는 다른 조회도 함께 쉰다
                self._rate_limiter.pause("rest", 2 ** attempt)
        return response, res

    def _throttled_request(self, method, url, headers=None, params=None, data=None, log_tag=None,
                           max_retries=None, timeout=None, throttle=True):
        """
        KIS TR 공통 요청 헬퍼. 반환값은 self._json(response)와 동일(파싱된 JSON dict) — 호출부의
        기존 rt_cd 체크 로직은 그대로 둔다. 재시도 규칙은 _throttled_response 참고.
        """
        return self._throttled_response(method, url, headers=headers, params=params, data=data,
                                        log_tag=log_tag, max_retries=max_retries, timeout=timeout,
                                        throttle=throttle)[1]

    def oauth(self, header=None, data=None):
        data = {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "appsecret": self.app_secret
        }
        header = {"Content-Type": "application/json; charset=UTF-8"}
        return super().oauth(header=header, data=json.dumps(data))

    def approval(self):
        header = self.headers.copy()
        data = {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "secretkey": self.app_secret
        }
        response = self._request("POST", f"{self.DOMAIN}/oauth2/Approval", headers=header, data=json.dumps(data), log_tag="Kis.approval")
        res = self._json(response)
        if response.status_code == 200 and "approval_key" in res:
            self.approval_key = res['approval_key']
        return res

    @classmethod
    def _resolve_index_code(cls, code: str) -> str:
        raw = str(code).strip()
        resolved = cls._INDEX_CODES.get(raw.upper(), raw)
        if not re.fullmatch(r"[0-9]{4}", resolved):
            raise ValueError("KIS index requires a known index name or a four-digit sector code")
        return resolved

    _MAX_PAGES = 100  # 연속조회 안전 상한. 넘으면 잘린 결과를 돌려주지 않고 예외를 낸다

    def _fetch_pages(self, url, header, param, log_tag, stop_fn=None):
        """KIS 연속조회(tr_cont, CTX_AREA_FK100/NK100)를 끝까지 따라가 페이지 응답 목록을 돌려준다.

        첫 페이지가 실패(rt_cd != 0)하면 [res] 그대로 돌려주어 호출부가 기존 방식으로 처리하게 한다.
        그 뒤 페이지의 실패, 다음 페이지가 있다는데 이어받을 키가 비었거나 같은 키가 반복되는 경우,
        상한 초과는 결과를 잘라 돌려주지 않고 FinestockAPIError를 낸다. 목록이 돌아오면 마지막
        페이지까지 받은 것이다(응답 헤더 tr_cont가 M/F가 아니면 끝).
        """
        pages, seen = [], set()
        header, param = dict(header), dict(param)
        for page in range(self._MAX_PAGES):
            with self._history_page(page):
                response, res = self._throttled_response("GET", url, headers=dict(header), params=dict(param), log_tag=log_tag)
                logger.debug(f"[{log_tag}] response: {redact(res)}")
                if res.get("rt_cd") != "0":
                    if pages:
                        raise self._query_failure(res, f"{log_tag} continuation page {len(pages) + 1}")
                    return [res]
            pages.append(res)
            if stop_fn and stop_fn(res):
                return pages
            tr_cont = getattr(response, "headers", {}).get("tr_cont") if response is not None else ""
            if tr_cont not in ("M", "F"):
                return pages
            fk, nk = str(res.get("ctx_area_fk100") or "").strip(), str(res.get("ctx_area_nk100") or "").strip()
            if not (fk or nk) or (fk, nk) in seen:
                raise finestock.FinestockIncompleteHistoryError(
                    f"KIS {log_tag}: server announced more pages but gave no new continuation key")
            seen.add((fk, nk))
            header["tr_cont"] = "N"
            param["CTX_AREA_FK100"], param["CTX_AREA_NK100"] = res.get("ctx_area_fk100", ""), res.get("ctx_area_nk100", "")
        raise finestock.FinestockIncompleteHistoryError(f"KIS {log_tag}: more than {self._MAX_PAGES} pages; refusing to truncate")

    @staticmethod
    def _required(row, key):
        value = row.get(key)
        if value is None or str(value).strip() == "":
            raise finestock.FinestockIncompleteHistoryError(f"KIS daily order response is missing {key}")
        return str(value).strip()
