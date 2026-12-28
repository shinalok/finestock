"""REST 호출 횟수와 대기 시간 집계. 조회가 느릴 때 서버 때문인지 finestock의 대기 때문인지 가리는 데 쓴다."""
import threading
from dataclasses import dataclass, fields


@dataclass(frozen=True)
class CallStats:
    """API 객체를 만든 뒤 지금까지의 누적값. 두 시점의 값을 빼면 그 사이에 일어난 일만 남는다.

        before = api.call_stats
        api.get_order_history(day, day)
        used = api.call_stats - before

    시간은 모두 초다. 주문도 포함해 센다. 여러 스레드가 같은 객체를 쓰면 합쳐서 센다.
    """
    requests: int = 0             # 보낸 HTTP 요청 수(재시도와 토큰 발급 포함, 실패한 요청 포함)
    request_seconds: float = 0.0  # 요청을 보내고 응답을 받기까지 걸린 시간의 합
    pace_seconds: float = 0.0     # 호출 한도를 지키려고 요청 전에 기다린 시간의 합
    retries: int = 0              # 호출 한도 초과로 거부되어 다시 보내기로 한 횟수
    retry_seconds: float = 0.0    # 다시 보내기 전에 쉰 시간의 합

    def __sub__(self, earlier):
        if not isinstance(earlier, CallStats):
            return NotImplemented
        return CallStats(*(getattr(self, f.name) - getattr(earlier, f.name) for f in fields(self)))


class CallCounter:
    """CallStats를 스레드 안전하게 쌓는다."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stats = CallStats()

    def add(self, **amounts):
        with self._lock:
            self._stats = CallStats(*(getattr(self._stats, f.name) + amounts.get(f.name, 0) for f in fields(CallStats)))

    def snapshot(self):
        with self._lock:
            return self._stats
