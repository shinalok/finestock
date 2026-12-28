from dataclasses import dataclass, field
from typing import List, Optional
from .flag import QuoteExchange


def _volume_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class Price:
    """시세 데이터. 실시간 주식 체결의 volume, volume_amt, acc_volume은 각각 건별 체결량, 누적거래대금, 누적거래량이다."""

    workday: str
    code: str
    price: float
    open: float
    high: float
    low: float
    close: float
    volume: Optional[int]
    volume_amt: Optional[int]
    time: str = None
    hightime: str = None
    lowtime: str = None
    exchange: Optional[QuoteExchange] = None
    acc_volume: Optional[int] = None

    @classmethod
    def from_values(cls, workday, code, price, open_, high, low, close, volume, volume_amt,
                    time=None, hightime=None, lowtime=None, exchange=None, *, acc_volume=None):
        return cls(
            workday=str(workday),
            code=str(code),
            price=float(price),
            open=float(open_),
            high=float(high),
            low=float(low),
            close=float(close),
            volume=int(volume) if volume is not None else None,
            volume_amt=int(volume_amt) if volume_amt is not None else None,
            time=time,
            hightime=hightime,
            lowtime=lowtime,
            exchange=exchange,
            acc_volume=_volume_or_none(acc_volume),
        )

    @classmethod
    def from_realtime_trade(cls, workday, code, price, open_, high, low, volume, *,
                            volume_amt, acc_volume, time=None, hightime=None, lowtime=None, exchange=None):
        """건별 체결량은 절댓값으로 저장한다. 수신하지 못한 거래량과 거래대금은 None이다."""
        volume = _volume_or_none(volume)
        return cls.from_values(
            workday, code, price, open_, high, low, price,
            abs(volume) if volume is not None else None, _volume_or_none(volume_amt),
            time=time, hightime=hightime, lowtime=lowtime, exchange=exchange,
            acc_volume=acc_volume,
        )

    @classmethod
    def from_series(cls, series):
        """
        Converts a pandas Series (a row from a DataFrame) into a Price instance.
        If `code` is not provided, attempts to use series['code'].
        """
        return cls.from_values(
            workday=series['date'],
            code=series['code'],
            price=series['close'],
            open_=series['open'],
            high=series['high'],
            low=series['low'],
            close=series['close'],
            volume=series['volume'],
            volume_amt=series['volume_amt'],
            time=series.get('time', None),
            hightime=series.get('hightime', None),
            lowtime=series.get('lowtime', None),
            exchange=series.get('exchange', None),
            acc_volume=series.get('acc_volume'),
        )


@dataclass(frozen=True)
class IndexPrice(Price):
    """실시간 지수 시세. 거래일자를 주지 않는 KIS(H0UPCNT0)·LS(IJ_)·키움(0J)은 workday가 프레임을 수신한
    한국 날짜이고, DB(U00)는 브로커가 준 실시간일자다. volume은 건별, acc_volume은 누적 거래량이다."""


@dataclass(frozen=True)
class Hoga:
    price: int
    qty: int

@dataclass(frozen=True)
class OrderBook:
    code: str
    total_buy: int
    total_sell: int
    buy: List[Hoga] = field(default_factory=list)
    sell: List[Hoga] = field(default_factory=list)
    exchange: Optional[QuoteExchange] = None  # 호가를 낸 거래소. 실시간 호가를 거래소별로 받는 증권사(KIS)만 채운다.

__all__ = ['Price', 'IndexPrice', 'Hoga', 'OrderBook']
