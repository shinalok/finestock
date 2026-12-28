"""Public contract for account-scoped domestic cash orders."""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional, Tuple

from .api_factory import APIProvider
from .comm.error_response import ErrorResponse, OrderResult
from .model.trade import Account, OrderRecord, Orderable, Trade


class OrderOutcome(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"


class OrderNumberKind(str, Enum):
    UNSPECIFIED = "unspecified"
    BROKER = "broker"
    MARKET = "market"
    INTEGRATED = "integrated"


class OrderState(str, Enum):
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    FILL = "fill"
    CANCEL_ACCEPTED = "cancel_accepted"
    CANCELED = "canceled"
    MODIFIED = "modified"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class HistoryStatus(str, Enum):
    COMPLETE = "complete"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    INCOMPLETE = "incomplete"


class MatchStatus(str, Enum):
    MATCHED = "matched"
    NOT_FOUND = "not_found"
    UNCONFIRMED = "unconfirmed"
    AMBIGUOUS = "ambiguous"


class AmountSource(str, Enum):
    BROKER = "broker"
    CALCULATED = "calculated"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class OrderCapabilities:
    provider: APIProvider
    mode: str
    limit_order: bool
    cancel_remaining: bool
    history_scope: str
    notice_scope: Optional[str]
    notice_required: Tuple[str, ...]
    symbol_orderable: bool
    verification: str


@dataclass(frozen=True)
class OrderReference:
    """Persist with dataclasses.asdict() and reconstruct with OrderReference(**data)."""

    provider: str
    mode: str
    account_num: str
    account_num_sub: str
    order_date: str
    code: str
    order_num: str
    number_kind: str
    branch_no: str = ""
    original_order_num: str = ""


@dataclass(frozen=True)
class OrderSubmission:
    outcome: OrderOutcome
    result: OrderResult
    reference: Optional[OrderReference] = None
    original: Optional[OrderReference] = None

    @property
    def ok(self) -> bool:
        return self.outcome == OrderOutcome.ACCEPTED

    @property
    def error(self) -> Optional[ErrorResponse]:
        return self.result.error


@dataclass(frozen=True)
class OrderHistoryEntry:
    record: OrderRecord
    reference: OrderReference
    original: Optional[OrderReference]
    amount_source: AmountSource
    state: OrderState
    filled_quantity: int
    filled_amount: Optional[int]


@dataclass(frozen=True)
class OrderHistory:
    status: HistoryStatus
    records: Tuple[OrderHistoryEntry, ...] = ()
    error: Optional[ErrorResponse] = None


@dataclass(frozen=True)
class OrderMatch:
    status: MatchStatus
    history_status: HistoryStatus
    state: OrderState = OrderState.UNKNOWN
    entry: Optional[OrderHistoryEntry] = None
    related: Tuple[OrderHistoryEntry, ...] = ()
    error: Optional[ErrorResponse] = None


@dataclass(frozen=True)
class OrderNotice:
    state: OrderState
    trade: Trade
    provider: str
    mode: str
    number_kind: OrderNumberKind
    order_num: Optional[str]
    original_order_num: Optional[str]
    broker_time: Optional[str]
    received_at: datetime
    account_num: Optional[str] = None
    cumulative_filled_quantity: Optional[int] = None
    cumulative_filled_amount: Optional[int] = None


@dataclass(frozen=True)
class OrderAccountSnapshot:
    account: Account
    deposit: Optional[int]
    cash_orderable: Optional[int]
    symbol_orderable: Optional[Orderable]
    holdings_complete: Optional[bool]
    received_at: datetime
