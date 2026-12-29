from abc import ABC, abstractmethod
from datetime import date
from typing import Any, List, Optional, Sequence
from finestock.model import HolidayInfo, Price, OrderBook, OrderRecord, Orderable, RealizedPnl, TotalAsset, TradeHistory, Account, Hold, InvestorFlow, ORDER_FLAG, QuoteExchange, SubscriptionResult
from finestock.model import StockMaster

class AuthenticationProvider(ABC):
    @abstractmethod
    def oauth(self) -> Any:
        raise NotImplementedError

    @abstractmethod
    def set_oauth_info(self, app_key: str, app_secret: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def set_access_token(self, token: str, expires_at: Optional[float] = None) -> None:
        raise NotImplementedError

class MarketDataProvider(ABC):
    """시세 조회. 조회가 실패하면(증권사 거부, HTTP 오류, 해석할 수 없는 응답) 빈 결과(`[]`/`None`)가 아니라
    FinestockAPIError(인증 오류는 FinestockAuthError, 네트워크 오류는 FinestockNetworkError)를 낸다.
    빈 결과는 조회가 성공했는데 데이터가 없을 때만 돌려준다(예외: regular_close 종가가 아직 없으면 None)."""

    @abstractmethod
    def get_price(self, code: str, exchange: Optional[QuoteExchange] = None,
                  regular_close: bool = False) -> Optional[Price]:
        """exchange 생략 시 통합(UNIFIED) 시세. regular_close=True면 KRX 정규장 마감 기준이며,
        증권사 API가 지원하지 않으면 NotImplementedError."""
        raise NotImplementedError

    @abstractmethod
    def get_prices(self, codes: Sequence[str], exchange: Optional[QuoteExchange] = None,
                   regular_close: bool = False) -> List[Price]:
        """복수 종목의 당일 현재가(OHLCV 스냅샷)를 멀티 현재가 API로 묶어 조회한다.
        중복 종목코드는 입력 순서를 유지하며 한 번만 조회하고, 브로커별 1회 최대 건수에 맞춰 분할 호출한다.
        중간 묶음 조회가 실패하면 부분 결과를 돌려주지 않고 FinestockIncompleteHistoryError를 낸다.
        증권사가 시세를 주지 않은 종목(없는 코드 등)은 결과에서 빠지고 경고 로그에 남는다.
        증권사 API가 멀티 현재가를 제공하지 않으면 NotImplementedError(현재 KIS, LS, Kiwoom, DB 지원; DB는 volume/volume_amt=None)."""
        raise NotImplementedError

    @abstractmethod
    def get_ohlcv(self, code: str, frdate: str, todate: str,
                  exchange: Optional[QuoteExchange] = None,
                  regular_close: bool = False, *,
                  adjusted: Optional[bool] = None) -> List[Price]:
        """adjusted: True=수정주가, False=원주가, None(기본)=증권사 기본값(일봉은 모두 수정주가).
        선택을 지원하지 않는 증권사는 None이 아닌 값에 NotImplementedError를 낸다
        (Kiwoom, KIS 일봉만 지원). Kiwoom은 todate 이전의 권리락만 반영한다."""
        raise NotImplementedError

    @abstractmethod
    def get_ohlcv_min(self, code: str, todate: str = "", exchgubun: Optional[str] = None,
                      cts_date: str = "", cts_time: str = "", tr_cont_key: str = "",
                      exchange: Optional[QuoteExchange] = None,
                      regular_close: bool = False, *,
                      adjusted: Optional[bool] = None) -> List[Price]:
        """adjusted: True=수정주가, False=원주가, None(기본)=증권사 기본값.
        분봉의 기본 기준은 증권사마다 다르다: LS·Kiwoom 원주가, NH·DB 수정주가(KIS는 미확인).
        선택을 지원하지 않는 증권사는 None이 아닌 값에 NotImplementedError를 낸다(Kiwoom만 지원)."""
        raise NotImplementedError

    @abstractmethod
    def get_index(self, code: str, frdate: str, todate: str) -> List[Price]:
        """업종/시장 지수 일봉을 날짜 오름차순으로 돌려준다.
        장중 당일 날짜(todate)를 조회하는 경우 마지막 행에 당일 실시간 진행 가격(현재가)이 반영된다.
        직전 거래일 종가는 마지막 직전 행의 close로 계산할 수 있어 지수 현재가 및 전일 대비 산출에 활용된다.
        code는 코스피('0001'/'1001'/'kospi'), 코스닥('1001'/'2001'/'kosdaq') 등 브로커간 코드 차이를 흡수한다."""
        raise NotImplementedError

    @abstractmethod
    def get_index_min(self, code: str, todate: str, cts_date: str = " ", 
                      cts_time: str = "", tr_cont_key: str = "") -> List[Price]:
        raise NotImplementedError

    @abstractmethod
    def get_investor(self, code: str, frdate: str = "", todate: str = "") -> List[InvestorFlow]:
        """종목별 투자자 순매수 일별 목록을 날짜 오름차순으로 돌려준다.
        금액(원, KRW)과 수량(주)을 반환하며 순매수 = 매수 - 매도(양수: 순매수, 음수: 순매도).
        NH는 수량만 제공해 금액이 None이다. 모든 증권사가 지원한다."""
        raise NotImplementedError

    @abstractmethod
    def get_index_investor(self, code: str, frdate: str = "", todate: str = "") -> List[InvestorFlow]:
        """시장·업종별 투자자 순매수 일별 목록을 날짜 오름차순으로 돌려준다.
        code는 코스피('0001'/'1001'/'kospi'), 코스닥('1001'/'2001'/'kosdaq') 등 브로커간 코드 차이를 흡수한다.
        금액(원, KRW)과 수량(주)을 반환하며 순매수 = 매수 - 매도(양수: 순매수, 음수: 순매도).
        증권사가 제공하지 않는 경우 NotImplementedError (현재 KIS, LS, 키움, DB 지원)."""
        raise NotImplementedError

    @abstractmethod
    def get_orderbook(self, code: str) -> Optional[OrderBook]:
        raise NotImplementedError

    @abstractmethod
    def get_holidays(self, first: date, last: date) -> List[HolidayInfo]:
        """first~last(양 끝 포함)의 국내 개장일/영업일/거래일/결제일 여부를 날짜 오름차순으로 돌려준다.
        페이지 이어받기는 구현이 처리한다. 증권사 API가 제공하지 않으면 NotImplementedError
        (현재 KIS만 지원, 모의투자 KisV 포함 나머지는 미지원)."""
        raise NotImplementedError

class TradingProvider(ABC):
    @abstractmethod
    def do_order(self, code: str, buy_flag: ORDER_FLAG, price: int, qty: int) -> Any:
        """Return OrderResult: .order on success, .error on failure.
        구현체에 따라 order_type(예: "limit", "market", "after_limit", "after_best", "after_first") 등의
        옵션을 지원한다."""
        raise NotImplementedError

    @abstractmethod
    def do_order_cancel(self, order_num: str, code: str, qty: int) -> Any:
        """Return OrderResult: .order on success, .error on failure. 실패 사유는 do_order와 같은 표준
        오류(error.code, error.result_unknown)이며, result_unknown이 True이면 처리 여부를 알 수 없으니
        재전송 전에 조회로 확인한다. 증권사가 취소를 지원하지 않으면 NotImplementedError."""
        raise NotImplementedError

    @abstractmethod
    def do_order_modify(self, order_num: str, code: str, price: int, qty: int) -> Any:
        """
        기존 미체결 주문의 가격/수량을 정정한다. Return OrderResult: .order on success, .error on failure
        (do_order_cancel과 같은 규칙). 증권사가 정정을 지원하지 않으면 NotImplementedError.
        """
        raise NotImplementedError

class RealtimeProvider(ABC):
    @abstractmethod
    def set_data_queue(self, queue: Any) -> None:
        """
        Inject a queue to receive realtime data.
        The queue should support a .put(item) method.
        """
        raise NotImplementedError

    @abstractmethod
    def set_event_queue(self, queue: Any) -> None:
        """실시간 수신의 상태·오류 이벤트(StreamEvent)를 받을 큐를 등록한다(.put(item) 지원). 시세·호가·통보를
        받는 set_data_queue와 별개라서, 등록하지 않으면 기존 소비자는 그대로 동작한다. 접속·끊김·재접속·해석 실패
        이벤트는 모든 증권사가 낸다(comm/realtime.py)."""
        raise NotImplementedError

    @abstractmethod
    async def recv_price(self, code: str, status: bool = True, *,
                         exchange: Optional[QuoteExchange] = None) -> None:
        """실시간 체결가 구독(status=False면 해제). exchange로 KRX/NXT/통합을 고르는 것은 KIS, Kiwoom, NH, DB가 지원하며
        (생략 시 통합), 지원하지 않는 증권사(LS)는 None이 아닌 값에 NotImplementedError를 낸다.
        해제는 구독할 때와 같은 exchange로 보내야 한다."""
        raise NotImplementedError

    @abstractmethod
    async def subscribe_price(self, code: str, *, exchange: Optional[QuoteExchange] = None,
                              timeout: float = 8.0) -> SubscriptionResult:
        """체결가를 구독하고 서버의 승인·거절·시간 초과를 기다려 돌려준다. exchange 규칙은 recv_price와 같다."""
        raise NotImplementedError

    @abstractmethod
    async def subscribe_index(self, code: str, *, timeout: float = 8.0) -> SubscriptionResult:
        """지수를 구독하고 승인을 기다린다. NH는 지원하지 않는다."""
        raise NotImplementedError

    @abstractmethod
    async def recv_index(self, code: str, status: bool = True) -> None:
        raise NotImplementedError

    @abstractmethod
    async def recv_orderbook(self, code: str, status: bool = True, *,
                             exchange: Optional[QuoteExchange] = None) -> None:
        """실시간 호가 구독(status=False면 해제). exchange 규칙은 recv_price와 같다."""
        raise NotImplementedError

    @abstractmethod
    async def recv_order_status(self, code: Optional[str] = None, status: bool = True) -> None:
        """계좌 주문·체결통보를 구독한다(status=False면 해제). 수신 이벤트는 Trade로 큐에 적재한다.

        KIS의 code는 HTS ID이며, 생략하면 설정된 기본 HTS ID를 사용한다.
        NH, DB, LS, 키움은 계좌 단위로 구독하므로 code를 생략할 수 있다.
        """
        raise NotImplementedError

    async def recv_trade(self, code: str, status: bool = True) -> None:
        """recv_order_status의 하위 호환 별칭."""
        await self.recv_order_status(code, status)

class AccountProvider(ABC):
    """계좌 조회. 시세와 같은 규칙으로, 조회 실패는 빈 결과가 아니라 예외다."""

    @abstractmethod
    def get_balance(self) -> Optional[Account]:
        raise NotImplementedError

    @abstractmethod
    def get_total_asset(self) -> TotalAsset:
        """계좌의 총자산과 순자산(원). 모든 증권사와 모의투자가 지원한다.

        증권사가 계산한 값을 그대로 준다. 포함하는 자산이 증권사마다 달라 TotalAsset.scope로 구분한다. 순자산을 주지 않는
        증권사(키움, DB)는 net이 None이다. 조회가 실패하거나 총자산이 비면 0으로 채우지 않고 FinestockAPIError를 낸다."""
        raise NotImplementedError

    @abstractmethod
    def get_holds(self) -> List[Hold]:
        raise NotImplementedError

    @abstractmethod
    def get_order_history(self, frdate: str, todate: str, code: str = "",
                          order_flag: Optional[ORDER_FLAG] = None, filled: Optional[bool] = None,
                          order_num: str = "") -> List[OrderRecord]:
        """frdate~todate(YYYYMMDD, 양 끝 포함)의 주문과 누적 체결 내역. 주문 응답이 유실됐을 때
        "접수됐는가/얼마나 체결됐는가/끝났는가"를 확인하는 용도다.

        code/order_flag/order_num으로 거르고, filled=True면 체결, False면 미체결만 받는다(None=전체).
        연속조회는 구현이 끝까지 처리한다. 페이지가 중복·누락되거나 응답 필드가 비어 있으면 빈 값으로
        채우지 않고 FinestockAPIError를 낸다 — 결과가 돌아오면 완전한 목록이다. 증권사 API가 제공하지
        않으면 NotImplementedError. 증권사별 제약은 각 구현의 docstring 참고 —
        LS·Kiwoom·NH는 하루씩 호출해 기간이 31일까지이고, DB증권은 당일만 지원한다."""
        raise NotImplementedError

    @abstractmethod
    def get_realized_pnl(self, frdate: str, todate: str, code: str = "") -> List[RealizedPnl]:
        """frdate~todate(YYYYMMDD, 양 끝 포함)에 매도로 확정된 실현손익. 보유 중인 종목의 평가손익은 get_holds다.

        code로 종목을 거른다(""=전체). 연속조회는 구현이 끝까지 처리하고, 이어받을 수 없거나 필수 필드가 비면
        빈 값으로 채우지 않고 FinestockAPIError, 조회 실패도 예외다. 집계 단위(매매일자별/기간 합산)와 손익의
        수수료·세금 반영 여부는 증권사마다 다르다 — RealizedPnl과 각 구현의 docstring 참고. 증권사 API를
        연동하지 않았거나 모의투자 TR이 없으면 NotImplementedError(현재 Kiwoom, KIS 실전, LS, NH, DB 지원)."""
        raise NotImplementedError

    @abstractmethod
    def get_trade_history(self, frdate: str, todate: str, code: str = "",
                          order_flag: Optional[ORDER_FLAG] = None) -> List[TradeHistory]:
        """결제일이 frdate~todate(YYYYMMDD, 양 끝 포함)인 국내주식 매매내역을 결제일 오름차순으로 받는다. 수수료·세금이 있다.

        **체결일이 아니라 결제일 기준이다.** 매매는 2거래일 뒤에 나오므로 최근 매매는 없고, todate가 오늘 이후면 경고를
        남긴다. 당일 매매는 get_order_history로 본다. 두 결과는 행끼리 짝지을 수 없으니 체결일·종목·매매구분별 합계로 맞춘다.
        기간 분할과 연속조회는 구현이 끝까지 처리하고, 중간에 실패하면 부분 결과를 돌려주지 않고
        FinestockIncompleteHistoryError를 낸다. 빈 목록은 조회가 성공했는데 매매가 없다는 뜻이다.
        order_flag로 거를 때 매수/매도를 알 수 없는 행이 있으면 빼지 않고 FinestockAPIError를 낸다.
        필드의 뜻은 TradeHistory, 증권사별 제약은 각 구현의 docstring 참고. KIS와 키움의 모의투자는 NotImplementedError."""
        raise NotImplementedError

    @abstractmethod
    def get_orderable(self, code: str, price: int, order_type: str = "limit") -> Orderable:
        """code를 price에 살 때의 주문가능금액·수량(매수가능조회). 주문 전에 한도를 확인하는 용도다.

        order_type은 "limit"(기본, price>0 필수), "market"(시장가) 또는 애프터마켓("after_limit", "after_best", "after_first").
        조회 실패는 빈 결과가 아니라 FinestockAPIError(인증 오류는 FinestockAuthError)이고, 응답의 필수 필드가
        비면 0으로 채우지 않고 FinestockAPIError다. 증권사 API가 제공하지 않으면 NotImplementedError(현재 KIS, LS 지원)."""
        raise NotImplementedError

class InfoProvider(ABC):
    @abstractmethod
    def get_stock_list(self, mrkt_tp: str = "0") -> List[Any]:
        raise NotImplementedError

    @abstractmethod
    def get_index_list(self) -> List[Any]:
        raise NotImplementedError

    @abstractmethod
    def get_stock_master(self, *, include_industry: bool = True) -> List[StockMaster]:
        """코스피·코스닥 종목마스터를 정규화해 돌려준다. 시장·코드·이름에 증권 종류와 업종을 확인되는 만큼 붙인다.

        원천이 주지 않거나 확인할 수 없는 값은 None(업종은 빈 튜플)이고 다른 증권사 값으로 채우지 않는다. 보완은
        finestock.supplement_stock_master()로 직접 한다. include_industry=False면 업종 조회를 생략한다(LS·DB는
        업종별 호출이 필요해 오래 걸린다). 중간에 실패하면 부분 결과 대신 FinestockAPIError 계열 예외를 낸다."""
        raise NotImplementedError

class BaseProvider(AuthenticationProvider, MarketDataProvider, TradingProvider, RealtimeProvider, AccountProvider, InfoProvider):
    """
    Composite interface for backward compatibility or full implementation.
    """
    pass
