from loguru import logger
from finestock.comm.rate_limit import Rule
from finestock.comm.support import unsupported
from finestock.nh import Nh


def _live_only(name, is_async=False):
    """모의 서버가 제공하지 않는 메서드. 호출하면 이유를 알려 준다."""
    message = f"NhV.{name} is not supported; the NH mock server does not provide it. Use APIProvider.NH"

    if is_async:
        async def method(self, *args, **kwargs):
            raise NotImplementedError(message)
    else:
        def method(self, *args, **kwargs):
            raise NotImplementedError(message)
    method.__name__ = name
    method.__doc__ = "NH 모의 서버가 제공하지 않는다. 실전(Nh)을 쓴다."
    return unsupported(method)


class NhV(Nh):
    """
    NH투자증권 모의투자(Mock). DOMAIN/DOMAIN_WS만 모의투자(moapi) 도메인으로 바뀌며
    (path.py 참고), 주문·잔고·주문내역·실현손익·주문통보의 엔드포인트·필드는 운영과 동일하다.

    모의 서버는 시세를 주지 않는다(2026-12-24 실서버: REST IGW40023 "모의투자에서는 제공하지 않는 API",
    실시간 WSS10006 "허용되지 않는 tr_cd"). 시세는 Nh로 받는다.

    접근토큰발급(oauth2/token)은 모의투자에서 제공되지 않아 Nh.oauth()가 항상
    OAUTH_DOMAIN(운영)을 바라보도록 되어 있고, 여기서도 그대로 상속해 사용한다.
    실전과 모의가 같은 앱키를 쓰면 토큰을 새로 받을 때마다 앞의 토큰이 무효가 되므로, 토큰 하나를 함께 쓴다.
    """

    # 같은 API마다 초당 건수. 실측(2026-12-24 장 마감 후, tools/probe_nhv_rate.py): 같은 조회는 1초 간격이 20/20건
    # 통과하고 0.5초 간격은 9/20건이 IGW42903으로 거부됐다. 다른 조회는 바로 이어 불러도 40/40건 통과했다.
    _CALLS_PER_SECOND = 1

    def _rate_rule(self, url, headers):
        """조회는 같은 API끼리만 간격을 둔다. 주문은 한도를 재지 않아 종류와 관계없이 앞뒤 호출과 모두 간격을 둔다."""
        rule = super()._rate_rule(url, headers)
        if rule is None:
            return None
        if rule.order:
            return Rule((self._spaced("any", self._CALLS_PER_SECOND),), marks=("any", "order"), order=True)
        return Rule((self._spaced(url, self._CALLS_PER_SECOND), self._spaced("order", self._CALLS_PER_SECOND)),
                    marks=("any", url))

    get_price = _live_only("get_price")
    get_orderbook = _live_only("get_orderbook")
    get_ohlcv = _live_only("get_ohlcv")
    get_ohlcv_min = _live_only("get_ohlcv_min")
    get_investor = _live_only("get_investor")
    recv_price = _live_only("recv_price", is_async=True)
    recv_orderbook = _live_only("recv_orderbook", is_async=True)
    subscribe_price = _live_only("subscribe_price", is_async=True)

    def __init__(self):
        super().__init__()
        logger.debug("create NhV Components")
