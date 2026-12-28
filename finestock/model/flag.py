from enum import Enum

class TRADE_FLAG(Enum):
    ORDER = 1
    MODIFY = 2
    CANCEL = 3
    COMPLETE = 4
    REJECT = 5  # 주문·정정·취소가 거부됨(접수되지 않았다)

class ORDER_FLAG(Enum):
    BUY = 1
    SELL = 2
    VIEW = 3

class MARKET_FLAG(Enum):
    KOSPI = 1
    KOSDAQ = 2
    #ETF = 3
    #ETN = 4

class QuoteExchange(Enum):
    KRX = "KRX"
    NXT = "NXT"
    UNIFIED = "UNIFIED"

__all__ = ['TRADE_FLAG', 'ORDER_FLAG', 'MARKET_FLAG', 'QuoteExchange']
