import dataclasses
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import json
import requests
import time
from contextlib import contextmanager
import math
import re
from datetime import date, datetime, timedelta
from loguru import logger
from finestock.path import _API_PATH_
from finestock.model import QuoteExchange, ORDER_FLAG
from .api_interface import BaseProvider
from .errors import FinestockError, FinestockNetworkError, FinestockAPIError, FinestockAuthError, FinestockIncompleteHistoryError
from .error_response import ErrorCode, ErrorResponse, TokenResult
from .order_api import ORDER_WRITE, OrderAPI
from .call_stats import CallCounter, CallStats
from .rate_limit import RETRY, Limit, RateLimiter, shared_limiter
from .realtime import RealtimeClient
from .support import PerThread, unsupported
from .trade_history import TradeHistoryAPI

# 로깅 시 마스킹할 민감 필드 이름(소문자 비교). 브로커별로 appkey/appsecret/token
# 헤더 이름이 조금씩 다르므로(appkey/appsecret/appsecretkey/secretkey/x-client-id/
# x-client-secret/authorization/access_token/token) 전부 나열해둔다.
_SENSITIVE_KEYS = {
    "appkey", "appsecret", "appsecretkey", "secretkey",
    "authorization", "access_token", "token",
    "x-client-id", "x-client-secret",
    "app_key", "app_secret", "refresh_token", "approval_key",
    "account_num", "account_num_sub", "cano", "acnt_prdt_cd",
    "inptpwd", "acntno", "acntnm",
    "substocnum", "substonum", "daeyong",  # LS 선물옵션 통보의 대용주권계좌번호
    "9201",  # 키움 실시간 주문통보의 계좌번호
}

# 계좌번호·계좌명·비밀번호 이름의 모양. 증권사와 TR마다 이름이 달라(NH act_no·acct_no, 키움 acctNo·acnt_no, DB OppAcntNo,
# LS ordacntno 등) 하나씩 적으면 빠진다. 소문자로 바꾸고 밑줄을 뺀 이름과 비교한다. contract_no 같은 이름은 걸리지 않는다.
_SENSITIVE_NAME = re.compile(
    r"(acnt|acct|account)(no|num|number|nm|name|pwd|print)[0-9]*$|accno[0-9]*$|^act?no$|(pwd|passwd|password)$")


def _is_sensitive(key):
    name = str(key).lower()
    return name in _SENSITIVE_KEYS or _SENSITIVE_NAME.search(name.replace("_", "")) is not None


def redact(value):
    """
    dict(헤더/응답 등)를 로깅하기 전에 민감 필드 값을 '***'로 마스킹한 사본을 반환한다.
    브로커에 따라 body를 dict가 아니라 json.dumps()된 문자열로 넘기는 경우(Kis/Kiwoom
    등)도 있어, 문자열이면 JSON 파싱을 시도한 뒤 중첩 dict/list까지 마스킹한다. dict도
    JSON 문자열도 아니면 그대로 반환한다(HTML 에러 페이지 등 비-JSON 응답 포함).
    """
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return value
        return redact(parsed)
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        k: ("***" if _is_sensitive(k) else redact(v))
        for k, v in value.items()
    }


def redact_url_query(text):
    """URL의 '?' 뒤(쿼리 문자열)를 가린다. requests의 오류 문구에는 전체 URL이 들어 있어서, GET 조회의
    계좌번호(CANO 등)가 로그와 예외 메시지로 새어 나간다. 주소와 실패 원인은 남긴다."""
    return re.sub(r"\?[^\s'\")]+", "?***", str(text))


def response_preview(text, limit=2000):
    """Mask the complete JSON before truncating; never log an opaque body."""
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return "<non-JSON response omitted>"
    # Scalar responses have no field names against which to apply masking.
    if not isinstance(value, (dict, list)):
        return "<scalar JSON response omitted>"
    return json.dumps(redact(value), ensure_ascii=False)[:limit]


class API(RealtimeClient, OrderAPI, TradeHistoryAPI, BaseProvider):
    """증권사 공통 부분.

    동시 사용: 여러 스레드가 함께 쓸 때는 스레드마다 객체를 나누는 것을 권한다. 같은 앱키의 객체들은 호출 간격을 함께
    지킨다. 응답 상태(last_status_code 등)는 스레드별로 보관하지만 토큰·계좌 설정과 받아 둔 자료는 객체에 하나뿐이다.
    """
    # 서브클래스에서 self._redact(header_or_res)로 바로 쓸 수 있게 노출.
    _redact = staticmethod(redact)

    # 분봉 등에서 쓰던 증권사별 거래소 구분 문자열(exchgubun)을 QuoteExchange로 바꾼다.
    _EXCHGUBUN_ALIASES = {
        "K": QuoteExchange.KRX, "J": QuoteExchange.KRX, "KRX": QuoteExchange.KRX,
        "N": QuoteExchange.NXT, "NX": QuoteExchange.NXT, "NXT": QuoteExchange.NXT,
        "U": QuoteExchange.UNIFIED, "UN": QuoteExchange.UNIFIED, "UNT": QuoteExchange.UNIFIED,
        "UNIFIED": QuoteExchange.UNIFIED,
    }

    @classmethod
    def _resolve_exchange(cls, exchange=None, regular_close=False, exchgubun=None):
        """조회할 거래소를 하나로 정한다.

        기본값은 통합(UNIFIED). regular_close=True면 정규장 마감 기준이므로 KRX로 고정되며,
        KRX가 아닌 거래소를 함께 지정하면 ValueError다. exchgubun은 기존 문자열 인자(호환용)이고
        exchange와 함께 지정할 수 없다.
        """
        if exchange is not None and not isinstance(exchange, QuoteExchange):
            raise ValueError("exchange must be a QuoteExchange value")
        if exchgubun is not None:
            if exchange is not None:
                raise ValueError("exchange and exchgubun cannot both be specified")
            exchange = cls._EXCHGUBUN_ALIASES.get(str(exchgubun).upper())
            if exchange is None:
                raise ValueError("exchgubun must indicate KRX, NXT or unified trading")
        if regular_close:
            if exchange not in (None, QuoteExchange.KRX):
                raise ValueError("regular_close=True requires exchange=QuoteExchange.KRX")
            return QuoteExchange.KRX
        return QuoteExchange.UNIFIED if exchange is None else exchange

    def _reject_regular_close(self, regular_close, method):
        """증권사 API가 정규장 마감 기준 조회를 제공하지 않으면 조용히 다른 값을 주지 않고 거부한다."""
        if regular_close:
            raise NotImplementedError(
                f"{self.api_type}.{method} does not support regular_close; "
                "the broker API offers no regular-session-close option")

    @staticmethod
    def _parse_date(value, name):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str) and len(value) == 8 and value.isascii() and value.isdigit():
            return datetime.strptime(value, "%Y%m%d").date()
        raise ValueError(f"{name} must be a date or a YYYYMMDD string")

    _HISTORY_MAX_DAYS = 31  # 하루씩만 조회되는 증권사는 일수만큼 호출한다. 넘으면 나눠서 호출

    def _history_range(self, frdate, todate, order_flag):
        """get_order_history 인자를 검증해 (시작일, 종료일)을 돌려준다."""
        start, end = self._parse_date(frdate, "frdate"), self._parse_date(todate, "todate")
        if start > end:
            raise ValueError("frdate must not be after todate")
        if order_flag not in (None, ORDER_FLAG.BUY, ORDER_FLAG.SELL):
            raise ValueError("order_flag must be None, ORDER_FLAG.BUY or ORDER_FLAG.SELL")
        return start, end

    def _collect_order_history(self, frdate, todate, fetch_day, to_record, *, code="", order_flag=None, order_num=""):
        """주문일 하루씩만 받는 증권사용 get_order_history 골격.

        주말을 뺀 날짜마다 fetch_day(day) -> 원본 행 목록을 부르고 to_record(row, day) -> OrderRecord로 바꾼다.
        체결 여부(filled)는 증권사마다 서버 조건이 달라 fetch_day가 처리하고, 종목·매매구분·주문번호는 여기서
        한 번 더 거른다. 같은 주문이 두 번 나오면 FinestockAPIError다. 기간은 _HISTORY_MAX_DAYS일까지다.
        """
        start, end = self._history_range(frdate, todate, order_flag)
        if (end - start).days >= self._HISTORY_MAX_DAYS:
            raise ValueError(f"range exceeds {self._HISTORY_MAX_DAYS} days; query it in smaller parts")
        wanted_no = str(order_num).lstrip("0") if order_num else ""
        records, keys = [], set()
        completed_day = False
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            try:
                rows = fetch_day(day)
            except (FinestockNetworkError, FinestockAPIError) as error:
                if completed_day and not isinstance(error, FinestockIncompleteHistoryError):
                    raise self._incomplete_history(error) from error
                raise
            for row in rows:
                record = to_record(row, day)
                key = (record.order_date, record.order_num)
                if key in keys:
                    raise FinestockIncompleteHistoryError(
                        f"{self.api_type} order history returned order {record.order_num} twice (page overlap)")
                keys.add(key)
                if code and record.code != code:
                    continue
                if order_flag is not None and record.order_flag != order_flag:
                    continue
                if wanted_no and record.order_num.lstrip("0") != wanted_no:
                    continue
                records.append(record)
            completed_day = True
        return records

    def _incomplete_history(self, error):
        return FinestockIncompleteHistoryError(
            str(error), error=ErrorResponse.from_exception(self.api_type, error))

    @contextmanager
    def _history_page(self, page):
        try:
            yield
        except (FinestockNetworkError, FinestockAPIError) as error:
            if page and not isinstance(error, FinestockIncompleteHistoryError):
                raise self._incomplete_history(error) from error
            raise

    @unsupported
    def get_prices(self, codes, exchange=None, regular_close=False):
        """멀티 현재가 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사(KIS, LS, Kiwoom, DB)가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_prices is not supported yet")

    def _price_rows(self, rows, code_key):
        """멀티 현재가 응답 목록에서 종목코드가 있는 행만 고른다.

        증권사는 없는 종목 자리에 모든 값이 비거나 0인 행을 준다. 그대로 두면 가격 0원짜리 행이 된다.
        """
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise FinestockAPIError(f"{self.api_type} response has no valid row list")
        return [row for row in rows if str(row.get(code_key) or "").strip()]

    def _collect_prices_in_chunks(self, codes, chunk_size, fetch_chunk, *, interval=0.0):
        """종목 리스트를 중복 제거(입력 순서 유지)한 뒤 chunk_size 단위로 나눠 조회한다.

        중간 묶음에서 실패하면 부분 결과를 돌려주지 않고 FinestockIncompleteHistoryError를 낸다.
        증권사가 시세를 주지 않은 종목(없는 코드 등)은 결과에서 빠지고 경고 로그에 남는다.
        """
        if isinstance(codes, (str, bytes)):
            raise ValueError("codes must be a sequence of stock codes, not a string")
        normalized = []
        seen = set()
        for raw in codes:
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError("each stock code must be a non-empty string")
            code = raw.strip()
            if code not in seen:
                seen.add(code)
                normalized.append(code)
        if not normalized:
            return []

        prices = []
        for idx, start in enumerate(range(0, len(normalized), chunk_size)):
            if idx > 0 and interval > 0:
                self._pace_sleep(interval)
            chunk = normalized[start:start + chunk_size]
            with self._history_page(idx):
                prices.extend(fetch_chunk(chunk))
        returned = {price.code for price in prices}
        missing = [code for code in normalized if code not in returned]
        if missing:
            logger.warning(f"[{self.api_type}.get_prices] 시세를 받지 못한 종목 {len(missing)}건: "
                           f"{', '.join(missing[:10])}")
        return prices

    @unsupported
    def get_stock_master(self, *, include_industry=True):
        """종목마스터 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_stock_master is not supported yet")

    _MASTER_MAX_PAGES = 100

    def _master_pages(self, fetch_page, what, interval, *, started=False):
        """종목마스터용 연속조회. fetch_page(key) -> (행 목록, 다음 키). 첫 키와 마지막의 다음 키는 None이다.

        다음 키가 비었거나 반복되면 잘린 목록을 돌려주지 않고 FinestockIncompleteHistoryError를 낸다.
        started=True면 앞 단계가 이미 끝난 것이라 첫 페이지 실패도 부분 실패로 본다. interval은 요청 전 대기(초)이며,
        조회 도중 간격이 바뀌는 증권사는 값을 돌려주는 함수로 준다.
        """
        rows, seen, key = [], set(), None
        for page in range(self._MASTER_MAX_PAGES):
            self._pace_sleep(interval() if callable(interval) else interval)
            with self._history_page(page or started):
                block, key = fetch_page(key)
            if not isinstance(block, list) or (not block and (page or key is not None)):
                raise FinestockIncompleteHistoryError(f"{self.api_type} {what}: page {page + 1} has no valid list")
            rows.extend(block)
            if key is None:
                return rows
            if not key or key in seen:
                raise FinestockIncompleteHistoryError(
                    f"{self.api_type} {what}: server announced more pages but gave no new continuation key")
            seen.add(key)
        raise FinestockIncompleteHistoryError(
            f"{self.api_type} {what}: more than {self._MASTER_MAX_PAGES} pages; refusing to truncate")

    @unsupported
    def get_order_history(self, frdate, todate, code="", order_flag=None, filled=None, order_num=""):
        """주문체결 내역 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_order_history is not supported yet")

    @unsupported
    def get_realized_pnl(self, frdate, todate, code=""):
        """기간별 실현손익 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_realized_pnl is not supported yet")

    def _read_cash_orderable(self, row, key):
        """잔고 응답 row의 key(미수 없는 주문가능금액, 원). 없거나 숫자가 아니면 경고를 남기고 None이다."""
        try:
            return int(row[key])
        except (KeyError, TypeError, ValueError):
            logger.warning(f"[{self.api_type}] 잔고 응답에서 {key}를 읽지 못해 cash_orderable을 None으로 둡니다")
            return None

    @unsupported
    def get_total_asset(self):
        """전체자산 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_total_asset is not supported yet")

    def _asset_amount(self, row, key):
        """전체자산 응답의 금액(원). 비었거나 숫자가 아니면 0으로 채우지 않고 FinestockAPIError다."""
        value = row.get(key) if isinstance(row, dict) else None
        try:
            amount = Decimal(str(value).replace(",", "").strip())
            if amount.is_finite():
                return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        except InvalidOperation:
            pass
        raise FinestockAPIError(f"{self.api_type} total asset response has a missing or malformed {key}")

    def _pnl_range(self, frdate, todate):
        """get_realized_pnl의 기간 인자를 검증해 (시작일, 종료일)을 돌려준다."""
        start, end = self._parse_date(frdate, "frdate"), self._parse_date(todate, "todate")
        if start > end:
            raise ValueError("frdate must not be after todate")
        return start, end

    def _pnl_with_today_warning(self, records, start, end):
        """기간에 오늘(평일)이 있는데 오늘 행이 없으면 경고하고, 받은 목록을 그대로 돌려준다.

        LS·DB의 기간 손익 조회는 당일 매매를 늦게 반영한다(2026-12-24 실계좌: 18:30에도 0건). 빈 결과만으로는 오늘 판
        것이 없는지, 아직 반영되지 않았는지 알 수 없다.
        """
        today = datetime.now(self._KST)
        if (start <= today.date() <= end and today.weekday() < 5
                and not any(record.date == today.strftime("%Y%m%d") for record in records)):
            logger.warning(f"[{self.api_type}.get_realized_pnl] 오늘({today:%Y%m%d}) 실현손익이 없습니다. 오늘 판 주식이 "
                           "있다면 증권사가 아직 반영하지 않은 것일 수 있습니다. get_order_history()로 확인하세요")
        return records

    @staticmethod
    def _pnl_number(row, key, *, required=True, label="realized pnl"):
        """실현손익 응답 행에서 숫자 필드를 float로 읽는다. 쉼표·부호 문자열을 허용한다.
        필수 필드가 비었거나 숫자가 아니면 0으로 채우지 않고 FinestockAPIError, 선택 필드는 None이다."""
        value = row.get(key)
        if value is None or str(value).strip() == "":
            if required:
                raise FinestockAPIError(f"{label} response is missing {key}")
            return None
        try:
            return float(str(value).replace(",", "").strip())
        except ValueError:
            raise FinestockAPIError(f"{label} response has a malformed number in {key}") from None

    @unsupported
    def get_orderable(self, code, price, order_type="limit"):
        """매수가능 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사(KIS)가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_orderable is not supported yet")

    @unsupported
    def get_holidays(self, first, last):
        """휴장일 조회 TR을 제공하지 않는 증권사의 기본 동작. 지원하는 증권사(KIS)가 오버라이드한다."""
        raise NotImplementedError(
            f"{self.api_type}.get_holidays is not supported; the broker API offers no holiday calendar")

    @unsupported
    def get_investor(self, code, frdate="", todate=""):
        """종목별 투자자 순매수를 지원하지 않는 증권사 기본 구현."""
        raise NotImplementedError(f"{self.api_type}.get_investor is not supported yet")

    _INVESTOR_DEFAULT_DAYS = 45  # frdate를 생략했을 때 조회할 달력 일수(약 30거래일)

    def _investor_range(self, frdate, todate):
        """get_investor의 (시작일, 종료일). 종료일은 오늘을 넘지 않는다. 시작일을 생략하면 최근 약 30거래일이다."""
        today = datetime.now(self._KST).date()
        end = min(self._parse_date(todate, "todate"), today) if todate else today
        start = self._parse_date(frdate, "frdate") if frdate else end - timedelta(days=self._INVESTOR_DEFAULT_DAYS)
        if todate and start > self._parse_date(todate, "todate"):
            raise ValueError("frdate must not be after todate")
        return start, end

    def _merge_investor_days(self, code, amounts, quantities):
        """{날짜: (외국인, 기관, 개인)} 금액(원)과 수량(주)을 합친다. 날짜가 다르면 한쪽이 잘린 것이라 예외다."""
        from finestock.model import InvestorFlow
        if set(amounts) != set(quantities):
            raise FinestockIncompleteHistoryError(
                f"{self.api_type} get_investor: amount and quantity cover different days")
        if not amounts:
            logger.warning(f"[{self.api_type}.get_investor] {code}: 조회된 거래일이 없습니다(없는 종목이거나 휴장 기간)")
        return [InvestorFlow(day.strftime("%Y%m%d"), code, *amounts[day], *quantities[day]) for day in sorted(amounts)]

    @unsupported
    def get_index_investor(self, code, frdate="", todate=""):
        """시장·업종별 투자자 순매수를 지원하지 않는 증권사 기본 구현."""
        raise NotImplementedError(f"{self.api_type}.get_index_investor is not supported yet")
    # 종가 단일가가 체결되는 정규장 마지막 봉의 후보 시각. 평소 15:30, 수능일처럼 장이 1시간 밀린 날은 16:30.
    REGULAR_CLOSE_BAR_TIMES = ("153000", "163000")

    @staticmethod
    def _shift_time(hhmmss, minutes):
        return (datetime.strptime(hhmmss, "%H%M%S") + timedelta(minutes=minutes)).strftime("%H%M%S")

    @classmethod
    def _regular_close_time(cls, times):
        """그날 분봉 시각들에서 종가 단일가 봉 시각(15:30 또는 16:30)을 찾는다. 없으면 None.

        종가 단일가(마감 10분 전부터)는 체결이 마감 시각 한 번에 이뤄져서, 그 봉 바로 앞 5분(T-5~T-1)에는
        연속매매 봉이 하나도 없다. 수능일은 15:30에도 연속매매 봉이 있으므로 15:30 봉이 있다는 것만으로는
        마감 봉이 아니다. 후보 중 이 조건을 만족하는 가장 늦은 시각을 쓴다. 이 날 거래가 없어서
        마감 봉 자체가 없으면 None이며, 그러면 시각 보정 예외와 통합을 하지 않는다.
        """
        present = set(times)
        for candidate in reversed(cls.REGULAR_CLOSE_BAR_TIMES):
            if candidate in present and not any(cls._shift_time(candidate, -k) in present for k in range(1, 6)):
                return candidate
        return None

    @classmethod
    def _normalize_minute_bars(cls, bars, exchange, end_labeled=False):
        """분봉을 증권사와 관계없이 같은 모양으로 맞춘다.

        1. end_labeled=True(LS, NH처럼 봉 종료 시각으로 표기하는 증권사)면 시각을 1분 앞당겨
           봉 시작 시각 표기로 바꾼다(08:01 -> 08:00, 20:00 -> 19:59). 종가 단일가 봉(평소 15:30,
           수능일 16:30)은 마감 시각 한 번에 체결돼 어느 표기로도 그 시각이므로 그대로 둔다.
        2. 시간 오름차순으로 정렬한다.
        3. 정규장 마감 후 시간외 종가 체결을 종가 단일가 봉에 합친다. 증권사마다 이 체결을 마감 봉(LS/NH),
           한 봉(Kiwoom, 평소 15:35), 분 단위 봉(DB, 평소 15:40~15:59)으로 제각각 돌려주기 때문이다.
           합치는 구간은 KRX가 마감 시각 초과~30분 미만, 그 외(NXT·통합)는 NXT 애프터마켓이 마감 10분 뒤에
           시작하므로 마감 시각 초과~10분 미만이다. 시가·종가는 마감 봉 값을 유지하고, 고가·저가는 넓히며,
           거래량·거래대금은 더한다. 마감 봉은 날짜별로 찾는다(_regular_close_time).
        4. KRX 장전 시간외 거래량은 정규장 첫 봉에 더한다(_fold_preopen_volume).
        5. 거래량이 0인 봉은 뺀다. LS·NH만 거래가 없던 분을 직전 가격으로 채워 주고 나머지는 주지 않기 때문이다.

        그래도 LS·NH와 KIS·키움·DB는 정각(예: 10:00:00)의 체결을 각각 앞 분과 뒤 분의 봉에 넣는다. 분봉만으로는
        되돌릴 수 없어 두 부류의 봉별 값은 조금 다르다.
        """
        by_day = {}
        for bar in bars:
            by_day.setdefault(bar.workday, []).append(bar)
        window = 30 if exchange == QuoteExchange.KRX else 10

        result = []
        for day in sorted(by_day):
            day_bars = by_day[day]
            close_time = cls._regular_close_time([b.time for b in day_bars if b.time])
            shifted = []
            for bar in day_bars:
                if end_labeled and bar.time and bar.time != close_time:
                    bar = dataclasses.replace(bar, time=cls._shift_time(bar.time, -1))
                shifted.append(bar)
            shifted.sort(key=lambda b: b.time or "")
            if exchange == QuoteExchange.KRX:
                shifted = cls._fold_preopen_volume(shifted)
            if close_time is None:
                result.extend(b for b in shifted if b.volume != 0)
                continue

            cutoff = cls._shift_time(close_time, window)
            merged, base = [], None
            for bar in shifted:
                if bar.time == close_time:
                    base = len(merged)
                elif bar.time is not None and close_time < bar.time < cutoff:
                    merged[base] = dataclasses.replace(
                        merged[base], high=max(merged[base].high, bar.high), low=min(merged[base].low, bar.low),
                        volume=merged[base].volume + bar.volume,
                        volume_amt=merged[base].volume_amt + bar.volume_amt)
                    continue
                merged.append(bar)
            result.extend(b for b in merged if b.volume != 0)
        return result

    @staticmethod
    def _fold_preopen_volume(bars):
        """KRX 장전 시간외(08:30~) 봉의 거래량을 정규장 첫 봉에 더한다. 전일 종가로 체결된 것이라 가격은 넣지 않는다.

        DB는 이 체결을 08:30대 봉으로 따로 주고, LS·NH는 09:00 봉의 거래량에 넣어 준다(2026-12-23 실서버 대조).
        """
        early = [b for b in bars if b.time and b.time < "090000"]
        regular = [b for b in bars if not (b.time and b.time < "090000")]
        if not early or not regular or not regular[0].time:
            return bars
        first = regular[0]
        regular[0] = dataclasses.replace(
            first, volume=(first.volume or 0) + sum(b.volume or 0 for b in early),
            volume_amt=(first.volume_amt or 0) + sum(b.volume_amt or 0 for b in early))
        return regular

    _AUTH_ERROR_CODES = (ErrorCode.AUTH_FAILED, ErrorCode.TOKEN_INVALID, ErrorCode.TOKEN_EXPIRED)

    def _query_failure(self, res, what):
        """조회 실패 응답을 예외로 바꿔 돌려준다(raise self._query_failure(...)).

        조회가 실패했는데 빈 결과(`[]`/`None`)를 돌려주면 "데이터가 없다"와 구분되지 않는다. 인증 오류는
        FinestockAuthError, 그 밖의 증권사 거부는 FinestockAPIError이며, 원본 응답 본문은 싣지 않는다.
        """
        error = ErrorResponse.from_response(self.api_type, res, http_status=self.last_status_code)
        logger.error(f"[{self.api_type}] {what} 실패: {error.code.value} [{error.broker_code}] {error.broker_message}")
        exc_type = FinestockAuthError if error.code in self._AUTH_ERROR_CODES else FinestockAPIError
        detail = f" [{error.broker_code}] {error.broker_message}" if error.broker_code or error.broker_message else ""
        return exc_type(f"{self.api_type} {what} failed ({error.code.value}){detail}",
                        status_code=self.last_status_code, error=error)

    def _reject_exchange(self, exchange, method):
        """거래소(KRX/NXT/통합) 선택을 지원하지 않는 증권사의 실시간 구독은 값을 조용히 무시하지 않고 거부한다."""
        if exchange is not None:
            raise NotImplementedError(
                f"{self.api_type}.{method} does not support selecting the exchange; "
                "the broker's realtime channel is fixed")

    def _reject_adjusted(self, adjusted, method):
        """수정주가/원주가 선택을 지원하지 않는 증권사는 값을 조용히 무시하지 않고 거부한다."""
        if adjusted is not None:
            raise NotImplementedError(
                f"{self.api_type}.{method} does not support the adjusted option; "
                "the broker API offers no adjusted/raw price selection")

    # (connect, read) 초. 브로커 서버가 응답을 지연/무응답하면 스레드가 무기한
    # 블록되는 걸 막는다. 필요하면 _request(..., timeout=(c, r))로 호출별 오버라이드.
    DEFAULT_TIMEOUT = (3, 10)

    last_status_code = PerThread()  # 이 스레드가 받은 마지막 HTTP 상태 코드 (오류 표준화에 사용)

    def __init__(self):
        super().__init__()
        self._rate_limiter = RateLimiter()
        self._call_counter = CallCounter()
        self.api_type = type(self).__name__
        self.app_secret = None
        self.app_key = None
        self.access_token = None
        self.token_type = None
        self.token_expires_at = None  # 유닉스 시간(초). oauth() 응답의 expires_in이 있을 때만 채운다
        self.account_num = None
        self.account_num_sub = None
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "text/plain",
            "charset": "UTF-8"
        }
        self.headers_rt = {}
        self._init_path()

    def _init_path(self):
        self.path = _API_PATH_[self.api_type]
        for key, value in self.path.items():
            setattr(self, key, value)

    # 구현은 있지만 서버가 제공하지 않는 것으로 확인된 메서드 이름(모의투자 등)
    _UNAVAILABLE_ON_SERVER = frozenset()

    @classmethod
    def supports(cls, method):
        """이 증권사에서 method(예: "get_index")를 쓸 수 있으면 True. 없는 이름이면 ValueError다.

        메서드 단위로만 알려준다. regular_close, adjusted, exchange 같은 인자나 특정 지수코드의 지원 여부는 각 메서드
        설명을 본다. True는 finestock에 구현돼 있다는 뜻이며 실서버 검증이 끝났다는 뜻은 아니다.
        """
        target = getattr(cls, method, None) if isinstance(method, str) and not method.startswith("_") else None
        if not callable(target):
            raise ValueError(f"unknown finestock method: {method!r}")
        return not getattr(target, "_finestock_unsupported", False) and method not in cls._UNAVAILABLE_ON_SERVER

    def set_oauth_info(self, app_key, app_secret):
        self._share_rate_limiter(app_key)
        self.app_key = app_key
        self.app_secret = app_secret
        self.headers['appkey'] = app_key
        self.headers['appsecret'] = app_secret

    def _share_rate_limiter(self, app_key):
        """증권사는 한도를 앱키 단위로 합산한다. 같은 앱키로 만든 객체들이 한 줄에 서게 한다. 실전과 모의는 따로 센다."""
        if app_key:
            self._rate_limiter = shared_limiter(self.api_type, app_key)

    def set_access_token(self, token, expires_at=None):
        """토큰을 주입한다. expires_at(유닉스 시간, 초)은 보관해 둔 만료 시각을 되돌려 넣을 때만 준다.
        주지 않으면 이전 토큰의 만료 시각이 남지 않도록 None으로 비운다."""
        self.access_token = token
        self.token_type = "Bearer"
        self.token_expires_at = expires_at
        self.headers['authorization'] = f"Bearer {token}"

    def get_access_token(self):
        return self.access_token

    def get_token_expires_at(self):
        """토큰 만료 시각(유닉스 시간, 초). oauth() 응답에 expires_in이 있었거나 set_access_token(expires_at=)으로
        넣어 준 경우에만 값이 있고, 모르면 None이다."""
        return self.token_expires_at

    @classmethod
    def _call_timeout(cls, connect_timeout=None, read_timeout=None):
        """호출별 (connect, read) 타임아웃. 둘 다 None이면 None(= DEFAULT_TIMEOUT). 하나만 주면 나머지는 기본값을 쓴다."""
        if connect_timeout is None and read_timeout is None:
            return None
        for name, value in (("connect_timeout", connect_timeout), ("read_timeout", read_timeout)):
            if value is not None and not value > 0:
                raise ValueError(f"{name} must be > 0")
        return (cls.DEFAULT_TIMEOUT[0] if connect_timeout is None else connect_timeout,
                cls.DEFAULT_TIMEOUT[1] if read_timeout is None else read_timeout)

    def set_account_info(self, account_num, account_num_sub):
        self.account_num = account_num
        self.account_num_sub = account_num_sub

    _account_lookup = (None, None)  # (조회한 토큰, 번호). 토큰이 계좌를 정하므로 토큰이 바뀌면 다시 조회한다

    def _fetch_account_number(self):
        """토큰의 계좌번호를 증권사에서 받는다. 알려 주지 않으면 None, 조회 실패는 예외다. 키움·DB가 재정의한다."""
        return None

    def _balance_account(self):
        """잔고에 담을 (계좌번호, 상품코드, 증권사가 알려 준 번호인지).

        번호를 넣어 두었으면 추가 조회 없이 그대로 쓴다. 넣지 않았을 때만 한 번 조회해 기억한다. 얻은 번호를 계좌 설정에
        넣지는 않는다. 조회 한 번으로 주문 대상이 바뀌면 안 된다.
        """
        if self.account_num:
            return self.account_num, self.account_num_sub, False
        token = self.access_token
        if not token:
            return None, "", False
        if self._account_lookup[0] != token:
            try:
                self._account_lookup = (token, self._fetch_account_number())
            except (FinestockError, KeyError, TypeError, ValueError) as error:  # 잔고 조회는 실패시키지 않는다
                logger.warning(f"[{self.api_type}] 계좌번호를 받지 못했습니다({type(error).__name__})")
                return None, "", False
            if self._account_lookup[1] is None:
                logger.warning(f"[{self.api_type}] 증권사 응답에서 계좌번호를 찾지 못했습니다")
        number = self._account_lookup[1]
        return number, "", number is not None

    # TR(또는 경로)별 초당 허용 건수. 증권사 공식 문서의 값이며 증권사 클래스가 채운다. 표에 없으면 기다리지 않는다.
    # 근거는 doc/api/{증권사}/호출제한_조사_20261225.md에 있다.
    _RATE_LIMITS = {}
    _ORDER_LIMITS = {}   # 주문·정정·취소의 초당 허용 건수
    _RATE_MARGIN = 1.05  # 서버가 재는 시각과의 오차를 감안해 간격을 5% 넓힌다
    _RATE_LIMIT_CODES = ()         # 한도 초과를 뜻하는 rsp_cd
    _RATE_LIMIT_WAITS = (1, 2, 4)  # 초. 한도 초과로 거부된 조회를 다시 보내기 전 대기

    @classmethod
    def _spaced(cls, key, per_second):
        """조회용 한도. 초당 per_second건이 되도록 요청 사이를 고르게 띄운다. 몰아 보내면 서버 집계와 어긋나 거부된다."""
        return Limit(key, cls._RATE_MARGIN / per_second)

    @classmethod
    def _burst(cls, key, per_second):
        """주문용 한도. 최근 1초에 per_second건까지는 바로 내보내고, 넘을 때만 기다리게 한다."""
        return Limit(key, cls._RATE_MARGIN, per_second)

    def _rate_rule(self, url, headers):
        """이 요청에 적용할 Rule. 제한을 모르면 None이며, 기다리지도 다시 보내지도 않는다."""
        return None

    def _rate_refusal(self, response, rule):
        """한도 초과로 거부된 응답이면 함께 쉬게 할 key, 아니면 None. 증권사가 범위를 알려 주면 재정의한다."""
        try:
            body = response.json()
        except ValueError:
            return None
        code = body.get("rsp_cd") if isinstance(body, dict) else None
        return rule.keys[0] if code and code in self._RATE_LIMIT_CODES else None

    @property
    def call_stats(self) -> CallStats:
        """지금까지의 호출 횟수와 대기 시간(누적). 호출 전후의 값을 빼면 그 호출에 든 것만 남는다."""
        return self._call_counter.snapshot()

    @contextmanager
    def _count_pace(self):
        """안에서 기다린 시간을 간격 대기로 센다."""
        started = time.monotonic()
        try:
            yield
        finally:
            self._call_counter.add(pace_seconds=time.monotonic() - started)

    def _pace_sleep(self, seconds):
        with self._count_pace():
            time.sleep(seconds)

    def _count_retry(self, seconds):
        """호출 한도 초과로 seconds초 쉬었다가 다시 보내기로 했음을 센다."""
        self._call_counter.add(retries=1, retry_seconds=seconds)

    def _request(self, method, url, headers=None, params=None, data=None, timeout=None, log_tag=None, *,
                 retry_waits=None, on_refused=None):
        """한도를 지켜 요청을 보낸다. 조회가 한도 초과로 거부되면 쉬었다가 다시 보낸다.

        쉬는 동안 같은 한도를 쓰는 다른 조회도 함께 쉰다. 주문·정정·취소는 거부되어도 접수 여부를 단정할 수 없어 다시
        보내지 않는다. 끝내 거부되면 마지막 응답을 그대로 돌려준다. 네트워크 오류는 다시 보내지 않는다.
        retry_waits는 이 요청에만 쓸 대기 목록(초)이고, on_refused는 거부될 때마다 부를 함수다.
        """
        priority = None
        waits = self._RATE_LIMIT_WAITS if retry_waits is None else retry_waits
        for wait in (*waits, None):
            rule = self._rate_rule(url, headers or {})  # 거부 응답에서 한도를 배우면 달라질 수 있어 매번 정한다
            if rule is not None:
                with self._count_pace():
                    self._rate_limiter.wait(rule, priority)
            response = self._send(method, url, headers, params, data, timeout, log_tag)
            if rule is None or rule.order or wait is None:
                return response
            refused = self._rate_refusal(response, rule)
            if refused is None:
                return response
            if on_refused is not None:
                on_refused()
            logger.warning(f"[{log_tag or self.api_type}] {refused} 호출 한도 초과, {wait}초 뒤 다시 조회합니다")
            self._rate_limiter.pause(refused, wait)
            self._count_retry(wait)
            time.sleep(wait)
            priority = RETRY

    def _send(self, method, url, headers=None, params=None, data=None, timeout=None, log_tag=None):
        """
        HTTP 요청 한 번. 한도는 보지 않으므로 증권사 코드는 _request를 쓴다.
        - timeout을 강제한다(지정 안 하면 DEFAULT_TIMEOUT) — 브로커 서버가 응답을
          지연/무응답해도 무기한 블록되지 않는다.
        - 연결 실패/타임아웃 등 네트워크 예외는 FinestockNetworkError로 감싸 던진다
          (원인이 로그에 남고, 호출부가 finestock.FinestockNetworkError 하나만
          잡으면 되게 통일한다).
        - 요청/응답을 민감정보 마스킹(self._redact) 후 표준 포맷으로 디버그 로깅한다.
        - HTTP 상태 코드/브로커별 성공 판정 필드(rt_cd, rsp_cd 등)는 체크하지 않고
          raw Response를 그대로 반환한다 — 판정 로직은 브로커마다 달라 호출부 몫으로
          남긴다. JSON 파싱만 안전하게 하려면 self._json(response)를 함께 쓴다.
        """
        tag = log_tag or self.api_type
        options = {}
        write = ORDER_WRITE.get()
        if write is not None and write["api"] is self:
            if write["started"]:
                raise FinestockAPIError("Unified order calls permit only one HTTP request")
            write["started"] = True
            timeout = write["timeout"]
            options["allow_redirects"] = False
        failure = None
        started = time.monotonic()
        try:
            response = requests.request(
                method, url, headers=headers, params=params, data=data,
                timeout=timeout or self.DEFAULT_TIMEOUT,
                **options,
            )
        except requests.exceptions.RequestException as e:
            failure = f"{type(e).__name__}: {redact_url_query(e)}"
        finally:
            self._call_counter.add(requests=1, request_seconds=time.monotonic() - started)
        if failure is not None:
            # except 밖에서 던진다. 원본 예외가 연결되면 traceback에 계좌번호가 든 URL이 그대로 출력된다.
            safe_url = redact_url_query(url)
            logger.error(f"[{tag}] network error: {method} {safe_url} | {failure}")
            raise FinestockNetworkError(f"{method} {safe_url} failed: {failure}")

        self.last_status_code = response.status_code
        if write is not None and write["api"] is self:
            write["status"] = response.status_code
        body_for_log = data if data is not None else params
        logger.debug(f"[{tag}]\n"
                      f"[URL: {method} {url}]\n"
                      f"[header: {self._redact(headers)}]\n"
                      f"[param: {self._redact(body_for_log)}]\n"
                      f"[status: {response.status_code}]\n"
                      f"[response: {response_preview(response.text)}]")
        return response

    def _json(self, response, log_tag=None):
        """
        response.json()을 안전하게 파싱한다. 실패(브로커가 502/503이나 HTML 에러
        페이지처럼 비-JSON 바디를 반환하는 경우)해도 raw JSONDecodeError가 그대로
        전파되는 대신, 원인을 로그에 남기고 FinestockAPIError로 감싸 던진다.
        """
        try:
            body = response.json()
        except ValueError as e:
            tag = log_tag or self.api_type
            text = response_preview(response.text, limit=500)
            logger.error(f"[{tag}] non-JSON response (status={response.status_code}): {text}")
            raise FinestockAPIError(
                f"non-JSON response (status={response.status_code})",
                status_code=response.status_code, response_text=text,
            ) from e
        write = ORDER_WRITE.get()
        if write is not None and write["api"] is self:
            status = response.status_code
            write["status"] = status
            if not isinstance(body, dict) or 300 <= status < 400 or status >= 500:
                raise FinestockAPIError("Unusable order response", status_code=status)
            if not 200 <= status < 300:
                error = ErrorResponse.from_response(self.api_type, body, http_status=status, context="order")
                raise FinestockAPIError("Order HTTP request failed", status_code=status, error=error)
        return body

    def oauth(self, header=None, data=None):
        url = f"{self.DOMAIN}/{self.OAUTH}"
        _header = header or {"Content-Type": "application/x-www-form-urlencoded"}
        _data = data or {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "appsecretkey": self.app_secret
        }
        response = self._request("POST", url, headers=_header, data=_data, log_tag=f"{self.api_type}.oauth")
        res = self._json(response)

        if response.status_code == 200:
            if "access_token" in res:
                self.access_token = res['access_token']
                self.token_expires_at = self._expires_at(res.get("expires_in"))
            if "token_type" in res:
                self.token_type = res['token_type']

            if (self.access_token is not None) and (self.token_type is not None):
                self.headers['authorization'] = f"{self.token_type} {self.access_token}"

        return res

    @staticmethod
    def _expires_at(expires_in):
        """발급 응답의 expires_in(초)을 지금 시각에 더해 만료 시각으로 바꾼다. 없거나 숫자가 아니면 None."""
        try:
            seconds = float(expires_in)
        except (TypeError, ValueError):
            return None
        return time.time() + seconds if seconds > 0 else None

    def request_token(self) -> TokenResult:
        """oauth()를 실행하고 결과를 증권사와 무관한 표준 형식(TokenResult)으로 돌려준다.

        성공하면 result.token, 실패하면 result.error(ErrorResponse)에 공통 오류 코드/메시지와
        증권사 원본 정보가 담긴다. 네트워크 오류 등 예외도 던지지 않고 ErrorResponse로 변환한다.
        """
        self.last_status_code = None
        previous = self.get_access_token()
        try:
            response = self.oauth()
        except (FinestockNetworkError, FinestockAPIError) as error:
            return TokenResult(error=ErrorResponse.from_exception(self.api_type, error))
        token = self.get_access_token()
        # 재발급이 거부되면 예전 토큰이 그대로 남아 있다. 토큰이 있다는 것만으로 성공으로 보지 않고, 이번 응답이
        # 준 토큰인지 확인한다. 증권사가 유효한 기존 토큰을 다시 주는 경우(같은 값)는 성공이다.
        issued = (response.get("access_token") or response.get("token")) if isinstance(response, dict) else None
        if token and (token == issued or token != previous):
            return TokenResult(token=token, expires_at=self.token_expires_at)
        return TokenResult(error=ErrorResponse.from_response(
            self.api_type, response, http_status=self.last_status_code, context="oauth"))

    def _order_error(self, response=None, error=None):
        """Build the same structured failure payload used by request_token()."""
        from .error_response import OrderResult
        if error is not None:
            return OrderResult(error=ErrorResponse.from_exception(self.api_type, error))
        write = ORDER_WRITE.get()
        status = write["status"] if write is not None and write["api"] is self else self.last_status_code
        return OrderResult(error=ErrorResponse.from_response(
            self.api_type, response, http_status=status, context="order"))

    def set_data_queue(self, queue):
        """
        Inject a queue for receiving realtime data.
        """
        self.queue = queue

    def add_data(self, data):
        if self.queue is not None:
            self.queue.put(data)

    # --- 실시간 지수(recv_index) 공통 ------------------------------------------
    @classmethod
    def _kst_today(cls):
        """거래일자를 주지 않는 실시간 TR용. 수신 시점의 한국 날짜(YYYYMMDD)."""
        return datetime.now(cls._KST).strftime("%Y%m%d")

    @staticmethod
    def _build_realtime_index(workday, code, event_time, price, open_, high, low, volume, *,
                              volume_amt, acc_volume, hightime=None, lowtime=None):
        """브로커별 지수 체결 필드를 IndexPrice로 만든다. 부호가 붙은 지수(키움)는 절댓값으로 바꾼다.

        코드가 비었거나 시각이 HHMMSS가 아니거나 지수가 유한한 숫자가 아니면 ValueError다.
        """
        from finestock.model import IndexPrice
        code, event_time, workday = str(code or "").strip(), str(event_time or "").strip(), str(workday).strip()
        if not code:
            raise ValueError("empty index code")
        if not re.fullmatch(r"[0-9]{8}", workday):
            raise ValueError(f"invalid workday {workday!r}")
        if not (re.fullmatch(r"[0-9]{6}", event_time) and int(event_time[:2]) < 24
                and int(event_time[2:4]) < 60 and int(event_time[4:]) < 60):
            raise ValueError(f"invalid time {event_time!r}")
        values = [abs(float(str(v).strip())) for v in (price, open_, high, low)]
        if not all(math.isfinite(v) for v in values):
            raise ValueError("non-finite index price")
        return IndexPrice.from_realtime_trade(
            workday, code, *values, volume, time=event_time, volume_amt=volume_amt, acc_volume=acc_volume,
            hightime=str(hightime).strip() or None if hightime is not None else None,
            lowtime=str(lowtime).strip() or None if lowtime is not None else None)

    def add_price(self, data):
        self.add_data(data)

    def add_trade(self, data):
        self.add_data(data)

    def add_orderbook(self, data):
        self.add_data(data)
