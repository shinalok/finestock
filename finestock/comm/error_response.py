"""증권사별로 제각각인 오류 응답을 하나의 표준 형식(ErrorResponse)으로 정리한다.

증권사마다 오류 필드(error_code/rsp_cd/return_code ...)와 코드 체계가 달라 호출부가 증권사별로
분기해야 했다. ErrorResponse는 공통 오류 코드(ErrorCode)와 공통 메시지를 앞세우고, 증권사 원본
정보(응답 코드, 오류 코드, 오류 메시지, HTTP 상태, 원본 응답)는 부가 정보로 함께 담는다.

분류 우선순위: 알려진 증권사 오류 코드 → 오류 메시지 키워드 → HTTP 상태 → UNKNOWN.
증권사 코드 표(BROKER_ERROR_CODES)는 확인된 코드만 담고 있으므로 새 코드를 확인하면 추가한다.
"""
import dataclasses
import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

from .errors import FinestockAPIError, FinestockNetworkError


class ErrorCode(str, Enum):
    """증권사와 무관한 공통 오류 코드."""
    AUTH_FAILED = "AUTH_FAILED"          # 앱 키/시크릿 오류 등 인증 실패
    TOKEN_INVALID = "TOKEN_INVALID"      # 접근 토큰이 유효하지 않음
    TOKEN_EXPIRED = "TOKEN_EXPIRED"      # 접근 토큰 만료
    RATE_LIMITED = "RATE_LIMITED"        # 호출 횟수 제한 초과
    INVALID_REQUEST = "INVALID_REQUEST"  # 잘못된 요청 값(종목코드, 파라미터 등)
    INSUFFICIENT_FUNDS = "INSUFFICIENT_FUNDS"        # 주문가능금액 부족
    INSUFFICIENT_QUANTITY = "INSUFFICIENT_QUANTITY"  # 주문가능수량 부족(보유·미체결 수량 초과)
    NOT_PERMITTED = "NOT_PERMITTED"      # 계좌·종목 권한 없음(파생ETF 미신청 등). 신청·권한 부여 전에는 재시도해도 같다
    NOT_TRADABLE = "NOT_TRADABLE"        # 거래할 수 없는 종목(시세 없는 코드, 거래정지 등). 확정 거절이다
    NO_HOLDING = "NO_HOLDING"            # 매도할 보유(잔고)가 없음. 확정 거절이다
    NO_OPEN_QUANTITY = "NO_OPEN_QUANTITY"  # 정정·취소할 잔량이 없음(이미 체결·취소됨). 확정 거절이다
    NETWORK_ERROR = "NETWORK_ERROR"      # 연결 실패, 타임아웃
    SERVER_ERROR = "SERVER_ERROR"        # 증권사 서버 오류(5xx, JSON이 아닌 응답)
    UNKNOWN = "UNKNOWN"                  # 분류하지 못한 오류


# 공통 오류 코드별 기본 메시지.
COMMON_MESSAGES: Dict[ErrorCode, str] = {
    ErrorCode.AUTH_FAILED: "인증에 실패했습니다. 앱 키와 시크릿을 확인하세요.",
    ErrorCode.TOKEN_INVALID: "접근 토큰이 유효하지 않습니다. 토큰을 다시 발급받으세요.",
    ErrorCode.TOKEN_EXPIRED: "접근 토큰이 만료되었습니다. 토큰을 다시 발급받으세요.",
    ErrorCode.RATE_LIMITED: "요청 횟수 제한을 초과했습니다. 잠시 후 다시 시도하세요.",
    ErrorCode.INVALID_REQUEST: "요청 값이 올바르지 않습니다.",
    ErrorCode.INSUFFICIENT_FUNDS: "주문가능금액이 부족합니다. 예수금을 확인하세요.",
    ErrorCode.INSUFFICIENT_QUANTITY: "주문가능수량을 초과했습니다. 보유·미체결 수량을 확인하세요.",
    ErrorCode.NOT_PERMITTED: "이 계좌로는 해당 종목·거래를 할 수 없습니다. 증권사 계좌 권한(신청 여부)을 확인하세요.",
    ErrorCode.NOT_TRADABLE: "거래할 수 없는 종목입니다. 종목코드와 거래 가능 여부를 확인하세요.",
    ErrorCode.NO_HOLDING: "매도할 보유 수량이 없습니다. 잔고를 확인하세요.",
    ErrorCode.NO_OPEN_QUANTITY: "정정·취소할 수량이 없습니다. 이미 체결되었거나 취소된 주문인지 주문 내역을 확인하세요.",
    ErrorCode.NETWORK_ERROR: "증권사 서버에 연결하지 못했습니다. 네트워크 연결을 확인하세요.",
    ErrorCode.SERVER_ERROR: "증권사 서버 오류입니다. 잠시 후 다시 시도하세요.",
    ErrorCode.UNKNOWN: "알 수 없는 오류입니다. 증권사 응답을 확인하세요.",
}

# 주문 호출이 제한에 걸렸을 때의 메시지. 증권사가 주문을 접수하지 않았다고 보장하지 않는다.
ORDER_RATE_LIMITED_MESSAGE = ("요청 횟수 제한 응답을 받았습니다. 주문 접수 여부는 확정되지 않았으니 "
                              "다시 보내기 전에 주문 내역을 조회해 확인하세요.")

# 증권사(소문자, 모의투자 V 접미사 제외) → {증권사 오류 코드: 공통 오류 코드}
BROKER_ERROR_CODES: Dict[str, Dict[str, ErrorCode]] = {
    "kis": {
        "EGW00103": ErrorCode.AUTH_FAILED,     # 유효하지 않은 AppKey
        "EGW00105": ErrorCode.AUTH_FAILED,     # 유효하지 않은 AppSecret
        "EGW00121": ErrorCode.TOKEN_INVALID,   # 유효하지 않은 token
        "EGW00123": ErrorCode.TOKEN_EXPIRED,   # 기간이 만료된 token
        "EGW00133": ErrorCode.RATE_LIMITED,    # 접근토큰 발급 잠시 후 재시도(1분당 1회)
        "EGW00201": ErrorCode.RATE_LIMITED,    # 초당 거래건수 초과
        "EGW00215": ErrorCode.RATE_LIMITED,    # 원장 초당 거래건수 초과(2026-12-24 실계좌 잔고 조회)
        # 아래 세 코드는 HTTP 500으로 내려와도 서버 장애가 아니라 증권사가 요청을 거부한 확정 응답이다
        # (모의투자 서버에 실제로 호출해 확인). 처리되지 않았으므로 result_unknown이 False여야 한다.
        "EGW02007": ErrorCode.AUTH_FAILED,     # 해당 앱키는 모의투자용 앱키가 아닙니다(실전 키로 모의 호출)
        "EGW02006": ErrorCode.INVALID_REQUEST, # 모의투자 TR 이 아닙니다(모의 서버에 없는 TR)
        "OPSQ0002": ErrorCode.INVALID_REQUEST, # 없는 서비스 코드 입니다
        # 실계좌 주문으로 확인한 확정 거절(2026-10-28)
        "APBK0952": ErrorCode.INSUFFICIENT_FUNDS,     # 주문가능금액을 초과 했습니다
        "APBK0400": ErrorCode.INSUFFICIENT_QUANTITY,  # 주문 가능한 수량을 초과했습니다
        "APBK1497": ErrorCode.NOT_PERMITTED,          # 파생ETF 미 신청(선택확인서 미 징구) 계좌는 파생ETF 거래가 불가
        "APBK3061": ErrorCode.INVALID_REQUEST,        # [애프터마켓] 애프터 지정가/최유리/최우선 주문만 가능합니다
        # 모의투자 서버의 장중 주문으로 확인한 확정 거절(doc/FINESTOCK_REQUESTS.md). 처리되지 않았다
        "40030000": ErrorCode.INVALID_REQUEST,        # 모의투자 주문처리가 안되었습니다(호가단위 오류) — 5원 단위가 아닌 가격으로 확인
        "40270000": ErrorCode.INVALID_REQUEST,        # 모의투자 상/하한가 오류 — 하한가 아래 매수가로 확인
        "40070000": ErrorCode.NOT_TRADABLE,           # 모의투자 주문처리가 안되었습니다(매매불가 종목) — 시세 없는 코드 주문으로 확인
        "40240000": ErrorCode.NO_HOLDING,             # 모의투자 잔고내역이 없습니다(보유 없는 매도)
        "40250000": ErrorCode.INSUFFICIENT_FUNDS,     # 모의투자 주문가능금액이 부족합니다 (실측 확인 2026-12-23)
        "40330000": ErrorCode.NO_OPEN_QUANTITY,       # 정정/취소할 수량이 없습니다(이미 체결됨)
    },
    # 호출 거래건수를 초과하였습니다. HTTP 500으로 내려와 코드로 분류하지 않으면 서버 오류로 보인다
    # (LS t1516 운영 실측 2026-12-23, DB 공식 오류 코드표).
    "ls": {"IGW00201": ErrorCode.RATE_LIMITED},
    "nh": {
        "IGW42901": ErrorCode.RATE_LIMITED,        # 시스템 총 호출 거래건수를 초과하였습니다
        "IGW42902": ErrorCode.RATE_LIMITED,        # APP 호출 거래건수를 초과하였습니다(공식 오류코드표)
        "IGW42903": ErrorCode.RATE_LIMITED,        # 앱·API 호출 한도 초과
        # "유효하지 않은 요청입니다". 등록하지 않으면 문구의 "유효하지 않" 때문에 인증 실패로 분류된다
        "IGW40030": ErrorCode.INVALID_REQUEST,
        # 2026-12-24 실계좌, 보유 없는 매도. 같은 상황에 두 코드가 왔다
        "16935": ErrorCode.NO_HOLDING,             # 해당 잔고가 없습니다
        "16157": ErrorCode.INSUFFICIENT_QUANTITY,  # 주문가능수량이 부족합니다
    },
    "db": {"IGW00201": ErrorCode.RATE_LIMITED},
}

# DB 모의는 여러 사유에 같은 코드(M100)를 쓴다. 공식 오류표의 문구 중 처리되지 않았음이 분명한 것만 거절로 분류한다.
# "서비스가 지연", "조회실패", "주문처리가 안되었습니다"는 접수 여부를 단정할 수 없어 넣지 않는다.
_DB_VIRTUAL_REJECTIONS = {
    "모의투자주문가능금액이부족합니다": ErrorCode.INSUFFICIENT_FUNDS,
    "모의투자매도가능수량이부족합니다": ErrorCode.INSUFFICIENT_QUANTITY,
    "모의투자정정/취소할수량이없습니다": ErrorCode.NO_OPEN_QUANTITY,
    "모의투자주문이불가한계좌입니다": ErrorCode.NOT_PERMITTED,
    "모의투자상하한가오류": ErrorCode.INVALID_REQUEST,
    "모의투자장시작전입니다": ErrorCode.INVALID_REQUEST,
    "모의투자주문구분을확인하세요": ErrorCode.INVALID_REQUEST,
    "모의투자FOK,IOC는제공하지않습니다": ErrorCode.INVALID_REQUEST,
    "모의투자에서는해당업무가제공되지않습니다": ErrorCode.INVALID_REQUEST,
}

# 오류 메시지 키워드(소문자 비교) → 공통 오류 코드. 위에서부터 먼저 맞는 항목을 쓴다.
_MESSAGE_KEYWORDS = (
    (ErrorCode.TOKEN_EXPIRED, ("만료", "expired")),
    (ErrorCode.RATE_LIMITED, ("초당", "잠시 후", "횟수", "too many", "rate limit")),
    (ErrorCode.TOKEN_INVALID, ("token", "토큰")),
    (ErrorCode.AUTH_FAILED, ("appkey", "appsecret", "secretkey", "app key", "app secret",
                             "유효하지 않", "인증", "unauthorized", "invalid client")),
)

# 실전 코드가 확인되지 않은 증권사는 주문 응답의 명시적인 거절 문구만 사용한다.
_LIVE_FUNDS_MESSAGES = frozenset({
    "주문가능금액이부족합니다",
    "주문가능금액을초과했습니다",
    "매수가능금액이부족합니다",
    "매수증거금이부족합니다",
})

# 증권사별 오류 응답 필드 이름. 앞에서부터 값이 있는 첫 필드를 쓴다.
_CODE_KEYS = ("error_code", "msg_cd", "rsp_cd", "return_code", "code", "error")
_MESSAGE_KEYS = ("error_description", "msg1", "rsp_msg", "return_msg", "message", "msg", "return_msg")


def broker_family(provider: Optional[str]) -> str:
    """'KisV' → 'kis', 'LSV' → 'ls'. 증권사 이름만 남긴다."""
    name = (provider or "").lower()
    return name[:-1] if name.endswith("v") else name


def _first_value(response: Dict[str, Any], keys) -> Optional[str]:
    for key in keys:
        value = response.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _live_funds_rejection(provider, broker_code, message):
    if provider == "db":
        return broker_code == "2752"  # DB 공식 원장 메시지 코드: 증거금 부족 (실측 확인 2026-12-23)
    if provider == "nh" and broker_code == "17857":
        return True  # NH 실전 주문 실측 코드: 증거금부족으로 주문이 불가합니다.[주문가능수량:N] (2026-12-23)
    if provider == "ls" and broker_code == "08677":
        return True  # LS 실전 주문 실측 코드: (가능수량:N)증거금 부족으로 주문이 불가합니다. (2026-12-23)
    if provider == "kiwoom" and broker_code == "20" and re.search(r"\(\s*855056\s*:", message):
        return True  # 키움 실전 주문 실측 코드: [2000](855056:매수증거금이 부족합니다. N주 매수가능) (2026-12-23)
    if provider not in ("nh", "ls", "kiwoom") or not broker_code:
        return False
    if (not broker_code.isascii() or not broker_code.isdecimal() or not broker_code.strip("0")
            or broker_code in ("00039", "00040", "00048", "00156", "00200", "00463")):
        return False
    if provider == "kiwoom":
        detail = re.fullmatch(r"\[\d+\]\s*\(rc\d+\s*:\s*(.+)\)", message.strip())
        if detail:
            message = detail[1]
    return "".join(message.split()).rstrip(".") in _LIVE_FUNDS_MESSAGES


def _live_quantity_rejection(provider, broker_code, message):
    """실전에서 보유보다 많이 팔려 할 때의 거절(2026-12-24 실계좌 확인)."""
    return ((provider, broker_code) in (("ls", "01584"), ("db", "1584"))  # 매도잔고가 부족합니다
            or provider == "kiwoom" and broker_code == "20"
            and re.search(r"\(\s*800033\s*:", message) is not None)  # 매도가능수량이 부족합니다. N주 매도가능


def _classify(provider, broker_code, broker_message, http_status, context) -> ErrorCode:
    known = BROKER_ERROR_CODES.get(broker_family(provider), {})
    if broker_code in known:
        return known[broker_code]
    text = (broker_message or "").lower()
    if context == "order":
        provider_name = (provider or "").lower()
        mode_and_code = (provider_name, broker_code)
        if mode_and_code in (("nhv", "14250"), ("lsv", "01425")):
            return ErrorCode.INSUFFICIENT_FUNDS
        if mode_and_code == ("kiwoomv", "20") and re.search(r"\brc4025\b", text):
            return ErrorCode.INSUFFICIENT_FUNDS
        if http_status == 200:
            if _live_funds_rejection(provider_name, broker_code, text):
                return ErrorCode.INSUFFICIENT_FUNDS
            if _live_quantity_rejection(provider_name, broker_code, text):
                return ErrorCode.INSUFFICIENT_QUANTITY
            if mode_and_code == ("dbv", "M100"):
                rejection = "".join(text.split()).rstrip(".").upper()
                if rejection in _DB_VIRTUAL_REJECTIONS:
                    return _DB_VIRTUAL_REJECTIONS[rejection]
    for code, keywords in _MESSAGE_KEYWORDS:
        if context == "oauth" and code == ErrorCode.TOKEN_INVALID:
            continue  # 토큰 발급 중의 '토큰' 언급은 토큰 무효 사유가 아니다
        if any(keyword in text for keyword in keywords):
            return code
    if http_status is not None:
        if http_status == 429:
            return ErrorCode.RATE_LIMITED
        if http_status >= 500:
            return ErrorCode.SERVER_ERROR
        if http_status in (401, 403):
            return ErrorCode.AUTH_FAILED if context == "oauth" else ErrorCode.TOKEN_INVALID
        if http_status == 400:
            return ErrorCode.AUTH_FAILED if context == "oauth" else ErrorCode.INVALID_REQUEST
    return ErrorCode.UNKNOWN


@dataclass(frozen=True)
class ErrorResponse:
    """표준 오류 응답. code/message는 증권사와 무관하고, 나머지는 증권사 원본 부가 정보다."""
    code: ErrorCode                       # 공통 오류 코드
    message: str                          # 공통 메시지
    provider: Optional[str] = None        # 증권사 API 클래스 이름 (예: 'Kis', 'KisV')
    http_status: Optional[int] = None     # HTTP 상태 코드
    broker_code: Optional[str] = None     # 증권사 오류 코드 (EGW00133, rsp_cd 등)
    broker_message: Optional[str] = None  # 증권사 오류 메시지
    raw: Any = field(default=None, repr=False)  # 증권사 원본 응답(민감 값 마스킹)

    @property
    def result_unknown(self) -> bool:
        """True면 요청이 처리됐는지 알 수 없다(네트워크 오류·timeout, 서버 오류 응답, 호출 제한).

        주문·정정·취소에서 이 값이 True이면 접수 여부가 확정되지 않았으니 다시 보내기 전에 주문 내역을
        조회해 확인한다. False이면 증권사가 응답으로 거부했거나 인증·요청 값 문제라 처리되지 않은 것이다.
        """
        return self.code in (ErrorCode.NETWORK_ERROR, ErrorCode.SERVER_ERROR, ErrorCode.RATE_LIMITED)

    def __str__(self):
        detail = f" [{self.broker_code}] {self.broker_message}" if self.broker_code or self.broker_message else ""
        return f"{self.code.value}: {self.message}{detail}".rstrip()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "provider": self.provider,
            "http_status": self.http_status,
            "broker_code": self.broker_code,
            "broker_message": self.broker_message,
            "raw": self.raw,
        }

    @classmethod
    def of(cls, code: ErrorCode, *, provider=None, http_status=None, broker_code=None,
           broker_message=None, raw=None):
        return cls(code, COMMON_MESSAGES[code], provider, http_status, broker_code,
                   broker_message, raw)

    @classmethod
    def from_response(cls, provider: Optional[str], response: Any, http_status: Optional[int] = None,
                      context: Optional[str] = None) -> "ErrorResponse":
        """증권사 응답(dict 또는 문자열)을 표준 오류로 바꾼다. context='oauth'면 400/401/403을 인증 실패로 본다."""
        from .api import redact  # 순환 import 방지

        if isinstance(response, dict):
            broker_code = _first_value(response, _CODE_KEYS)
            broker_message = _first_value(response, _MESSAGE_KEYS)
            raw = redact(response)
            if broker_code is None and broker_message is None and response:
                broker_message = json.dumps(raw, ensure_ascii=False)[:200]  # 알 수 없는 형식은 원본 요약
        else:
            text = str(response).strip() if response is not None else ""
            broker_code, broker_message, raw = None, text[:200] or None, None
        code = _classify(provider, broker_code, broker_message, http_status, context)
        error = cls.of(code, provider=provider, http_status=http_status, broker_code=broker_code,
                       broker_message=broker_message, raw=raw)
        if context == "order" and code == ErrorCode.RATE_LIMITED:
            # 호출 제한 응답이 "미접수"라는 보장은 없다. 무작정 다시 내라는 안내를 하지 않는다.
            error = dataclasses.replace(error, message=ORDER_RATE_LIMITED_MESSAGE)
        return error

    @classmethod
    def from_exception(cls, provider: Optional[str], error: Exception) -> "ErrorResponse":
        """finestock 예외를 표준 오류로 바꾼다."""
        attached = getattr(error, "error", None)
        if isinstance(attached, cls):  # 조회 실패를 예외로 올릴 때 이미 분류해 둔 응답
            return attached
        if isinstance(error, FinestockNetworkError):
            return cls.of(ErrorCode.NETWORK_ERROR, provider=provider, broker_message=str(error))
        if isinstance(error, FinestockAPIError):  # JSON이 아닌 응답(점검/장애 페이지 등)
            return cls.of(ErrorCode.SERVER_ERROR, provider=provider, http_status=error.status_code,
                          broker_message=error.response_text)
        return cls.of(ErrorCode.UNKNOWN, provider=provider, broker_message=str(error))


@dataclass(frozen=True)
class TokenResult:
    """request_token()의 결과. 성공이면 token, 실패면 error(ErrorResponse)가 채워진다.

    expires_at은 토큰 만료 시각(유닉스 시간, 초)이다. 발급 응답의 expires_in(초)을 발급 직후 시각에 더한
    값이라, 응답에 expires_in이 없으면 None이다(증권사별로 응답이 달라 모르는 것을 추정해 채우지 않는다).
    """
    token: Optional[str] = None
    error: Optional[ErrorResponse] = None
    expires_at: Optional[float] = None

    @property
    def ok(self) -> bool:
        return bool(self.token)


@dataclass(frozen=True)
class OrderResult:
    """do_order() 결과. 성공이면 order, 실패면 표준 error가 채워진다."""
    order: Any = None
    error: Optional[ErrorResponse] = None
    # Some legacy cancel adapters return the original number in order.order_num.
    change_order_num: Optional[str] = dataclasses.field(default=None, compare=False)

    @property
    def ok(self) -> bool:
        return self.order is not None and self.error is None
