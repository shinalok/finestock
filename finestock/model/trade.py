from dataclasses import dataclass, field
from typing import List, Optional

from finestock.model.flag import TRADE_FLAG, ORDER_FLAG


@dataclass(frozen=True)
class Stock:
    code: str
    name: str # Name
    market: str # Market Name
    is_trading_suspended: bool = False # auditInfo or state mapping?
    is_administrative: bool = False # state mapping?

@dataclass(frozen=True)
class Index:
    code: str
    name: str
    market: str = "0" # marketCode
    group: str = ""

@dataclass(frozen=True)
class Hold:
    code: str
    name: str
    price: int
    qty: int
    total: int
    eval: int

@dataclass(frozen=True)
class Account:
    account_num: str
    account_num_sub: str
    deposit: int
    next_deposit: int
    pay_deposit: int
    hold: List[Hold] = field(default_factory=list)
    # 출금가능금액. 브로커 응답에서 해당 필드를 확인하지 못한 경우 None.
    withdrawable: Optional[int] = None
    cash_orderable: Optional[int] = field(default=None, compare=False)
    holdings_complete: Optional[bool] = field(default=None, compare=False)
    deposit_reported: bool = field(default=True, compare=False)
    # True면 account_num이 증권사가 알려 준 번호, False면 set_account_info로 넣은 값(또는 알 수 없어 None)이다
    account_num_reported: bool = field(default=False, compare=False)

@dataclass(frozen=True)
class Order:
    code: str
    name: str
    price: int
    qty: int
    order_flag: ORDER_FLAG
    order_num: str
    order_time: str = None
    id: str = None
    account_num: str = None
    # KIS 정정/취소(order-rvsecncl) 호출 시 필요한 "한국거래소전송주문조직번호".
    # do_order() 응답에 함께 내려오며, 다른 브로커는 이 개념이 없어 None으로 둔다.
    krx_fwdg_ord_orgno: str = None

@dataclass(frozen=True)
class Trade:
    code: str
    name: str
    trade_flag: TRADE_FLAG
    order_flag: ORDER_FLAG
    price: int
    qty: int
    trade_price: int
    trade_qty: int
    order_num: str
    order_time: str
    # 정정·취소 통보에서 그 주문이 가리키는 원주문번호. 정정·취소는 새 주문번호(order_num)를 받으므로 이 값으로
    # 원주문과 잇는다. 원주문이 없거나 증권사가 주지 않으면 빈 문자열이다(현재 KIS만 채운다).
    orig_order_num: str = ""
    # 체결 통보(TRADE_FLAG.COMPLETE)의 체결 시각(KST, HHMMSS). 날짜는 통보에 없다. 체결이 아닌 통보(접수·정정·취소·
    # 거부)는 빈 문자열이다. trade_time_source가 "BROKER"면 증권사가 통보에 실어 준 값(체결 시각의 증거)이고,
    # "RECEIVED"면 시각이 비었거나 형식이 틀려 finestock이 수신 시각(KST)으로 채운 값이라 체결 시각의 상한으로만
    # 쓴다(KIS는 StreamEventKind.NOTICE_TIME_FALLBACK 이벤트도 보낸다). order_time은 호환용으로 남긴
    # 통보 원본 시각 필드(KIS는 STCK_CNTG_HOUR, NH는 conctime)다.
    trade_time: str = ""
    trade_time_source: str = ""
    account_num: Optional[str] = None
    remaining_qty: Optional[int] = field(default=None, compare=False)
    fill_id: Optional[str] = field(default=None, compare=False)

@dataclass(frozen=True)
class OrderRecord:
    """일별 주문체결 조회(get_order_history)의 주문 한 건. 누적 체결 증거로 쓰는 조회용 모델이다.

    filled_qty/filled_amt는 그 주문의 총체결수량/총체결금액(누적), remain_qty는 잔량이다.
    canceled는 취소 여부, rejected_qty는 거부수량이다. 수수료·세금은 포함하지 않는다(KIS가 이 조회로
    확정 비용을 주는지 확인되지 않았다).
    """
    order_date: str
    order_num: str
    code: str
    name: str
    order_flag: Optional[ORDER_FLAG]
    order_price: int
    order_qty: int
    filled_qty: int
    filled_amt: int
    remain_qty: int
    canceled: bool
    rejected_qty: int
    order_time: str
    orig_order_num: str = ""
    avg_price: Optional[float] = None  # 체결평균가. 체결이 없으면 None
    branch_no: str = ""  # 주문채번지점번호(KIS ord_gno_brno): 정정·취소에 쓰는 값
    canceled_qty: Optional[int] = field(default=None, compare=False)
    cancel_confirmed: Optional[bool] = field(default=None, compare=False)
    cumulative_filled_qty: Optional[int] = field(default=None, compare=False)

@dataclass(frozen=True)
class Orderable:
    """매수가능 조회(get_orderable) 결과. 주문 전에 "이 가격에 몇 주까지 살 수 있나"를 확인하는 용도다.

    orderable_amt/orderable_qty는 미수 없이(현금·대용·재사용 범위에서) 살 수 있는 금액·수량이라 주문 한도로 쓸
    값이다. cash는 주문가능현금, max_amt/max_qty는 미수(신용) 사용까지 허용한 최대치로 서버가 주지 않으면 None이다.
    price는 가능수량을 계산한 단가(요청 단가)다.
    """
    code: str
    price: int
    cash: int
    orderable_amt: int
    orderable_qty: int
    max_amt: Optional[int] = None
    max_qty: Optional[int] = None

@dataclass(frozen=True)
class RealizedPnl:
    """기간별 실현손익(get_realized_pnl)의 한 행. 매도로 확정된 손익이다(보유 중인 종목의 평가손익은 Hold).

    증권사마다 집계 단위가 달라 date가 ""이면 그 증권사가 기간 전체를 종목별로 합산해 준 행이다(NH).
    그 밖에는 매매일자(YYYYMMDD)별 행이다. pnl이 수수료·세금을 반영한 값인지도 증권사마다 다르다
    (각 구현의 docstring 참고). 증권사가 주지 않는 값은 0이 아니라 None이다.
    """
    date: str
    code: str
    name: str
    pnl: int
    sell_qty: Optional[int] = None
    buy_price: Optional[float] = None  # 매입(평균)단가
    sell_price: Optional[float] = None  # 매도(평균)단가
    sell_amt: Optional[int] = None
    pnl_rate: Optional[float] = None  # 손익률(%)
    fee: Optional[int] = None
    tax: Optional[int] = None

@dataclass(frozen=True)
class TotalAsset:
    """계좌 전체자산(get_total_asset). 금액은 원이고 조회한 시점의 증권사 계산값이다.

    증권사마다 포함하는 자산이 다르므로 scope를 확인하고 비교한다.
    - "ALL": 해외주식·외화 등 국내주식 밖의 자산까지 증권사가 합산한 값(KIS 실전, NH)
    - "DOMESTIC_STOCK": 국내주식 계좌의 예수금과 평가액 기준(KIS 모의, LS, 키움, DB)
    net은 대출 등을 뺀 순자산이다. 증권사가 주지 않거나 믿을 수 없는 값이면 0이 아니라 None이다.
    """
    total: int
    net: Optional[int]
    scope: str
    source: str  # total을 읽은 증권사 원본 필드(예: "CTRP6548R.tot_asst_amt")

@dataclass(frozen=True)
class TradeHistory:
    """결제가 끝난 매매내역(get_trade_history)의 한 행. 증권사 거래 원장의 행이라 주문이나 체결 한 건과 같지 않을 수 있다.

    settle_date는 결제일(원천의 거래일자)이고 trade_date는 체결일이다. 체결일을 주지 않는 증권사는 결제일에서 2거래일을
    거슬러 계산하고 trade_date_estimated를 True로 둔다. 계산할 수 없으면 None이다. KIS는 반대로 체결일만 주므로 결제일을
    계산하고 settle_date_estimated를 True로 둔다. KIS의 한 행은 체결일·종목·매매구분별 합계이고 price는 평균단가다.
    fee와 tax는 행별 비용이 아니다. 여러 행의 비용이 한 행에만 적힐 수 있으므로 체결일·종목·매매구분별로 더해서 쓴다.
    증권사가 주지 않거나 아직 정산하지 않은 값은 0이 아니라 None이다. 금액은 증권사가 준 값 그대로이고 반올림하지 않는다.
    """
    settle_date: str  # YYYYMMDD
    code: str  # 국내주식 6자리(접두어 A/J/Q는 뗀다)
    name: str
    order_flag: Optional[ORDER_FLAG]  # 매수/매도를 알 수 없으면 None
    trade_type: str  # 증권사의 적요 원문. 신용거래 여부 등이 들어 있다
    qty: float
    price: float
    amount: Optional[float]
    trade_date: Optional[str] = None  # YYYYMMDD
    trade_date_estimated: bool = False
    settle_date_estimated: bool = False
    fee: Optional[float] = None
    tax: Optional[float] = None
    currency: str = ""  # 증권사가 비워 주면 ""(NH·LS·DB 실전). KRW로 채우지 않는다
    after_deposit: Optional[float] = None  # 거래 후 예수금
    after_qty: Optional[float] = None  # 거래 후 잔고수량
    interest: Optional[float] = None
    overdue_fee: Optional[float] = None  # 연체료
    trade_no: str = ""  # settle_date와 함께 행을 구분하는 거래번호. NH는 주지 않아 ""

__all__ = ['TotalAsset', 'TradeHistory', 'Hold', 'Account', 'Order', 'Trade', 'Stock', 'Index', 'OrderRecord', 'Orderable', 'RealizedPnl']
