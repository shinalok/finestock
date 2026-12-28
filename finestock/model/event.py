from dataclasses import dataclass
from enum import Enum
from typing import Optional


class StreamEventKind(str, Enum):
    """실시간 수신 상태·오류 이벤트의 종류."""
    CONNECTED = "connected"                  # 웹소켓 접속 성공
    DISCONNECTED = "disconnected"            # 연결이 끊김(detail에 사유)
    HEARTBEAT_TIMEOUT = "heartbeat_timeout"  # 정해진 시간 동안 아무 프레임도 오지 않음
    RECONNECTING = "reconnecting"            # 재접속 시도(detail에 시도 번호)
    RECONNECT_FAILED = "reconnect_failed"    # 재접속 시도 하나가 실패
    GIVE_UP = "give_up"                      # 재접속을 포기하고 수신을 멈춤
    RESUBSCRIBED = "resubscribed"            # 재접속 뒤 구독을 복원함
    GAP = "gap"                              # 끊긴 구간(gap_start~gap_end)의 데이터는 받지 못했다
    PARSE_ERROR = "parse_error"              # 시세 프레임 하나를 해석하지 못해 버렸다
    NOTICE_ERROR = "notice_error"            # 체결통보를 복호화·해석하지 못해 버렸다(주문 증거 유실 가능)
    NOTICE_TIME_FALLBACK = "notice_time_fallback"  # 체결통보에 체결 시각이 없거나 깨져 수신 시각으로 채웠다(Trade.trade_time_source="RECEIVED")
    SUBSCRIBE_ERROR = "subscribe_error"      # 서버 거절 또는 구독을 완료하지 못한 오류
    SUBSCRIBE_TIMEOUT = "subscribe_timeout"  # 구독에 필요한 서버 응답이 제한 시간 안에 오지 않음
    SUBSCRIBED = "subscribed"                # 서버가 시세 구독 하나를 승인했다(key는 종목코드. 어느 종목인지 모르면 None)
    SESSION_REPLACED = "session_replaced"    # 같은 앱키로 다른 연결이 맺어져 서버가 이 연결을 끊는다(키움)
    ORDER_NOTICE_READY = "order_notice_ready"  # 주문통보 구독에 필요한 서버 승인을 모두 받았다


@dataclass(frozen=True)
class StreamEvent:
    """실시간 수신의 상태 변화·오류. `set_event_queue()`로 등록한 큐에만 들어간다(시세 큐와 별개).

    GAP은 gap_start~gap_end(KST ISO 8601) 사이의 체결·호가를 받지 못했다는 뜻이다. 재접속 뒤 호출자가 REST
    분봉·조회로 그 구간을 보충해야 한다. NOTICE_ERROR는 주문 증거가 유실됐을 수 있으니 주문 내역을 조회해
    대조한다."""
    kind: StreamEventKind
    time: str
    detail: str = ""
    tr_id: Optional[str] = None
    key: Optional[str] = None
    gap_start: Optional[str] = None
    gap_end: Optional[str] = None


class SubscriptionStatus(str, Enum):
    ACCEPTED = "accepted"          # 서버가 승인했다. 시세가 온다는 보장은 아니다
    REJECTED = "rejected"          # 서버가 거절했거나, 보내기 전에 없는 종목으로 확인됐다
    TIMEOUT = "timeout"            # 제한 시간 안에 응답이 없다. 승인됐는지 모른다
    DISCONNECTED = "disconnected"  # 응답을 받기 전에 연결이 끊겼다


@dataclass(frozen=True)
class SubscriptionResult:
    """subscribe_price()·subscribe_index()의 결과. code는 호출할 때 준 값 그대로다."""
    code: str
    status: SubscriptionStatus
    broker_code: Optional[str] = None
    broker_message: Optional[str] = None
    # True면 응답을 놓쳐 이 연결에서는 승인을 더 확인할 수 없다. 다시 접속해야 한다(LS·DB·키움)
    reconnect_required: bool = False

    @property
    def ok(self) -> bool:
        return self.status is SubscriptionStatus.ACCEPTED


__all__ = ["StreamEvent", "StreamEventKind", "SubscriptionResult", "SubscriptionStatus"]
