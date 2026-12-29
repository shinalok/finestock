from ._version import __version__

from .api_factory import APIFactory, APIProvider
from .model import Price, IndexPrice, OrderBook, Hoga, Hold, Account, Order, Trade, Stock, Index, OrderRecord, Orderable, RealizedPnl, TotalAsset, TradeHistory, HolidayInfo, StreamEvent, StreamEventKind, SubscriptionResult, SubscriptionStatus, InvestorFlow, TRADE_FLAG, ORDER_FLAG, QuoteExchange
from .model import SecurityType, StockIndustry, StockMaster
from .comm.stock_master import supplement_stock_master
from .comm.call_stats import CallStats
from .comm.errors import FinestockError, FinestockNetworkError, FinestockAPIError, FinestockAuthError, FinestockIncompleteHistoryError
from .comm.error_response import ErrorCode, ErrorResponse, TokenResult, OrderResult
from .order import (
    AmountSource, HistoryStatus, MatchStatus, OrderAccountSnapshot, OrderCapabilities,
    OrderHistory, OrderHistoryEntry, OrderMatch, OrderNotice, OrderNumberKind,
    OrderOutcome, OrderReference, OrderState, OrderSubmission,
)

__all__ = ['Price', 'OrderBook', 'Hoga', 'Hold', 'Account', 'Order', 'Trade', 'Stock', 'Index', 'OrderRecord', 'Orderable', 'RealizedPnl', 'TotalAsset', 'TradeHistory', 'HolidayInfo', 'StreamEvent', 'StreamEventKind', 'SubscriptionResult', 'SubscriptionStatus', 'InvestorFlow', 'TRADE_FLAG', 'ORDER_FLAG', 'QuoteExchange', 'APIFactory', 'APIProvider', 'create_api',
           'FinestockError', 'FinestockNetworkError', 'FinestockAPIError', 'FinestockAuthError', 'ErrorCode', 'ErrorResponse', 'TokenResult', 'OrderResult']
__all__ += ['FinestockIncompleteHistoryError', 'AmountSource', 'HistoryStatus', 'MatchStatus',
            'OrderAccountSnapshot', 'OrderCapabilities', 'OrderHistory', 'OrderHistoryEntry',
            'OrderMatch', 'OrderNotice', 'OrderNumberKind', 'OrderOutcome', 'OrderReference',
            'OrderState', 'OrderSubmission']

__all__ += ['IndexPrice', 'CallStats']
__all__ += ['SecurityType', 'StockIndustry', 'StockMaster', 'supplement_stock_master']

def print_version_info():
    print(f"The version of this stock finance API is {__version__}.")

def create_api(api_provider: APIProvider, mode=None):
    return APIFactory.create_api(api_provider, mode=mode)
