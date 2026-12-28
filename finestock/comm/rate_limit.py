"""증권사별 초당 호출 제한을 지키는 공통 대기줄."""
import bisect
import hashlib
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Tuple

# 줄을 서는 순서. 작을수록 먼저 나간다.
ORDER, RETRY, QUERY = 0, 1, 2
_KEEP = 5.0  # 초. 나간 기록을 보관하는 최소 시간. 한도를 거는 요청이 나중에 처음 올 수 있어 넉넉히 둔다


@dataclass(frozen=True)
class Limit:
    """key로 기록된 요청이 interval초 안에 count건을 넘지 않게 한다. count=1이면 요청 사이를 interval초씩 띄운다."""
    key: str
    interval: float
    count: int = 1

    def _fits(self, at, times):
        """at에 하나를 더 보내도 앞뒤 어느 interval초 구간이든 count건을 넘지 않는지."""
        index = bisect.bisect_right(times, at)
        near = [*times[max(0, index - self.count):index], at, *times[index:index + self.count]]
        return all(last - first >= self.interval - 1e-9 for first, last in zip(near, near[self.count:]))

    def free_from(self, at, times):
        """times(이미 나갔거나 나갈 시각, 오름차순)와 부딪히지 않는, at 이후의 첫 시각."""
        if self._fits(at, times):
            return at
        for sent in times[bisect.bisect_right(times, at - self.interval):]:
            if self._fits(sent + self.interval, times):
                return sent + self.interval
        return at


@dataclass(frozen=True)
class Rule:
    """요청 하나에 적용할 규칙. limits를 모두 만족할 때 나가고, 나간 시각을 marks마다 기록한다.

    marks를 생략하면 limits의 key에 기록한다. order=True면 주문·정정·취소다. 밀린 조회보다 먼저 나가고, 조회가
    거부되어 쉬는 시간(pause)을 기다리지 않으며, 거부되어도 다시 보내지 않는다.
    """
    limits: Tuple[Limit, ...]
    marks: Tuple[str, ...] = ()
    order: bool = False

    @property
    def keys(self):
        return self.marks or tuple(dict.fromkeys(limit.key for limit in self.limits))


class _Ticket:
    def __init__(self, rule, priority, earliest):
        self.rule, self.priority, self.earliest = rule, priority, earliest
        self.start = earliest


class RateLimiter:
    """요청을 줄 세워 한도 안에서 내보낸다. 여러 스레드가 함께 써도 된다.

    은행 번호표와 같다. 요청마다 출발 시각을 정해 두고 그때까지 기다린다. 주문이 오면 앞자리를 내주고 뒤의 조회들은
    출발 시각이 밀린다. 기다리던 쪽은 깨어났을 때 자기 시각이 밀렸는지 확인하고, 밀렸으면 그만큼 더 기다린다.
    별도 스레드는 없다. 부른 스레드가 기다렸다가 직접 보낸다.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._sent = {}     # key -> 나간 시각 목록(time.monotonic 기준)
        self._span = {}     # key -> 기록을 보관할 시간(초). _KEEP보다 긴 간격이 걸린 key만 넣는다
        self._paused = {}   # key -> 조회를 쉬는 시각의 끝
        self._waiting = []  # 도착 순서대로 기다리는 _Ticket
        self.learned = {}   # 서버가 거부 응답에서 알려 준 초당 한도(API별). 같은 앱키의 객체들이 함께 쓴다

    def wait(self, rule, priority=None, delay=0.0):
        """차례가 올 때까지 기다린다. delay는 지금부터 최소한 기다릴 시간(초)이다."""
        if priority is None:
            priority = ORDER if rule.order else QUERY
        with self._lock:
            now = time.monotonic()
            ticket = _Ticket(rule, priority, now + delay)
            self._waiting.append(ticket)
            self._remember_span(rule)
            self._plan()
            start = ticket.start
        try:
            while True:
                if start > now:
                    time.sleep(start - now)
                with self._lock:
                    now = time.monotonic()
                    if ticket.start <= start:
                        self._waiting.remove(ticket)
                        self._mark(rule.keys, max(start, now), now)
                        return
                    start = ticket.start  # 기다리는 동안 주문이 끼어들었거나 쉬는 시간이 생겼다
        except BaseException:  # 기다리다 중단되면(Ctrl+C) 자리를 비운다
            with self._lock:
                if ticket in self._waiting:
                    self._waiting.remove(ticket)
            raise

    def record(self, rule):
        """기다리지 않고 보낸 요청을 기록한다. 뒤따르는 요청의 간격에는 반영된다."""
        with self._lock:
            now = time.monotonic()
            self._remember_span(rule)
            self._mark(rule.keys, now, now)

    def pause(self, key, seconds):
        """key에 기록하는 조회를 모두 seconds초 쉬게 한다. 서버가 한도 초과로 거부했을 때 쓴다. 주문은 쉬지 않는다."""
        with self._lock:
            self._paused[key] = max(time.monotonic() + seconds, self._paused.get(key, 0.0))
            self._plan()

    def _remember_span(self, rule):
        for limit in rule.limits:
            self._span[limit.key] = max(limit.interval, self._span.get(limit.key, _KEEP))

    def _mark(self, keys, at, now):
        for key in keys:
            oldest = now - self._span.get(key, _KEEP)
            self._sent[key] = [sent for sent in self._sent.get(key, ()) if sent > oldest]
            bisect.insort(self._sent[key], at)
        self._plan()

    def _plan(self):
        """기다리는 요청의 출발 시각을 순서대로 다시 정한다. 이미 알려 준 시각보다 앞당기지는 않는다."""
        times = {key: list(sent) for key, sent in self._sent.items()}
        for ticket in sorted(self._waiting, key=lambda t: t.priority):  # 같은 순위는 도착 순서가 유지된다
            at = max(ticket.earliest, ticket.start)
            if ticket.priority == QUERY:
                at = max([at] + [self._paused.get(key, 0.0) for key in ticket.rule.keys])
            settled = False
            while not settled:  # 한 한도를 피해 옮긴 자리가 다른 한도에 걸릴 수 있어 모두 만족할 때까지 본다
                moved = at
                for limit in ticket.rule.limits:
                    moved = limit.free_from(moved, times.get(limit.key, ()))
                settled, at = moved <= at, moved
            ticket.start = at
            for key in ticket.rule.keys:
                bisect.insort(times.setdefault(key, []), at)


_shared = weakref.WeakValueDictionary()
_shared_lock = threading.Lock()


def shared_limiter(provider, app_key):
    """같은 앱키를 쓰는 API 객체들이 함께 쓰는 대기줄. 한 프로세스 안에서만 합산된다.

    provider는 실전과 모의를 구분한 이름(Kis, KisV 등)이다. 쓰는 객체가 모두 사라지면 함께 사라진다. 앱키는 해시로만
    보관한다.
    """
    key = (provider, hashlib.sha256(str(app_key).encode()).hexdigest())
    with _shared_lock:
        limiter = _shared.get(key)
        if limiter is None:
            limiter = _shared[key] = RateLimiter()
        return limiter
