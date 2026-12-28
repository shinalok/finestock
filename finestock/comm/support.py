"""증권사별 지원 기능 표시와 스레드별 상태."""
import threading


class PerThread:
    """스레드마다 따로 보관하는 속성. 여러 스레드가 한 객체를 써도 서로의 응답 상태를 덮어쓰지 않는다.

    이 스레드가 넣은 값이 없으면 다른 스레드가 마지막에 넣은 값을 준다(로그인만 다른 스레드에서 한 경우 등).
    """

    def __init__(self, default=None):
        self._default = default

    def __set_name__(self, owner, name):
        self._name = f"_per_thread_{name}"

    def _slot(self, instance):
        return instance.__dict__.setdefault(self._name, [threading.local(), self._default])

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        local, latest = self._slot(instance)
        return getattr(local, "value", latest)

    def __set__(self, instance, value):
        slot = self._slot(instance)
        slot[0].value = slot[1] = value


def unsupported(method):
    """이 증권사에서 쓸 수 없는 메서드라는 표시. 호출하면 NotImplementedError를 내야 한다.

    api.supports("메서드 이름")이 이 표시를 읽으므로, 지원 목록을 따로 적어 두고 맞출 필요가 없다.
    """
    method._finestock_unsupported = True
    return method
