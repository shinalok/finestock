"""Shared order entry points used by the broker adapters."""

from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Optional

from ..api_factory import APIProvider
from ..model.flag import ORDER_FLAG, TRADE_FLAG
from ..order import (
    AmountSource, HistoryStatus, MatchStatus, OrderAccountSnapshot,
    OrderCapabilities, OrderHistory, OrderHistoryEntry, OrderMatch,
    OrderNotice, OrderNumberKind, OrderOutcome, OrderReference, OrderState,
    OrderSubmission,
)
from .error_response import ErrorCode, ErrorResponse, OrderResult
from .errors import FinestockError, FinestockIncompleteHistoryError


ORDER_WRITE = ContextVar("finestock_order_write", default=None)
KST = timezone(timedelta(hours=9))
_PROVIDERS = {
    "Kis": APIProvider.KIS, "LS": APIProvider.LS, "Nh": APIProvider.NH,
    "Kiwoom": APIProvider.KIWOOM, "Db": APIProvider.DB,
}


def _number(value):
    value = "" if value is None else str(value).strip()
    if not value or value.lower() == "none" or (value.isdecimal() and not value.strip("0")):
        return ""
    return value


def _same_number(left, right):
    return bool(left and right) and left.lstrip("0") == right.lstrip("0")


def _today():
    return datetime.now(KST).strftime("%Y%m%d")


def _valid_symbol(code):
    return isinstance(code, str) and len(code) == 6 and code.isascii() and code.isalnum()


class OrderAPI:
    def order_capabilities(self) -> OrderCapabilities:
        """Report SDK paths and their verification level for this adapter and mode."""
        virtual = self.api_type.endswith("V")
        provider = _PROVIDERS.get(self.api_type[:-1] if virtual else self.api_type)
        if provider is None:
            raise NotImplementedError("Unified orders are unavailable for this adapter")
        mode = "virtual" if virtual else "live"
        scope = {APIProvider.KIS: "hts_id", APIProvider.NH: "authenticated_user"}.get(provider, "token_account")
        verification = "adapter_tests"
        if provider == APIProvider.LS and virtual:
            verification = "synthetic_lifecycle"
        return OrderCapabilities(
            provider, mode, True, True,
            {APIProvider.KIS: "kis_3_month_boundary", APIProvider.DB: "today"}.get(provider, "31_days"),
            scope, ("hts_id",) if scope == "hts_id" else (),
            provider in (APIProvider.KIS, APIProvider.LS), verification,
        )

    def _order_answer(self, res, accepted, number, make_order):
        """주문·정정·취소 응답을 접수·거절·결과 불명으로 나눈다. make_order(번호)는 접수된 Order를 만든다.

        성공한 주문을 거절로 알리면 호출자가 다시 보내 중복 주문이 된다. 그래서 성공 코드와 새 주문번호가 둘 다 있을
        때만 접수, 둘 다 없을 때만 거절이다. 하나만 있으면(모르는 성공 코드이거나 번호가 빠진 응답) result_unknown으로
        알린다. 성공 코드는 주문 종류나 실전·모의에 따라 다를 수 있다(2026-12-24 NH에서 확인).
        """
        number = _number(number)
        number = number if number.isascii() and number.isdecimal() else ""
        if accepted and number:
            return OrderResult(order=make_order(number))
        if not accepted and not number:
            return self._order_error(res)
        code = res.get("rsp_cd") or res.get("msg_cd")
        message = res.get("rsp_msg") or res.get("msg1")
        return OrderResult(error=ErrorResponse.of(
            ErrorCode.SERVER_ERROR, provider=self.api_type, http_status=self.last_status_code,
            broker_code=str(code) if code else None, broker_message=str(message).strip() if message else None))

    def _account_scope(self):
        return str(self.account_num or "").strip(), str(self.account_num_sub or "").strip()

    def _reference(self, caps, day, code, number, kind, branch="", original=""):
        return OrderReference(caps.provider.value, caps.mode, *self._account_scope(),
                              day, code, number, kind.value, branch or "", original)

    def _scope_matches(self, reference, caps):
        return (isinstance(reference, OrderReference) and bool(self._account_scope()[0])
                and reference.provider == caps.provider.value and reference.mode == caps.mode
                and (reference.account_num, reference.account_num_sub) == self._account_scope())

    def _not_sent(self, message, original=None):
        error = ErrorResponse.of(ErrorCode.INVALID_REQUEST, provider=self.api_type, broker_message=message)
        return OrderSubmission(OrderOutcome.NOT_SENT, OrderResult(error=error), original=original)

    def submit_limit_order(self, code: str, side: ORDER_FLAG, price: int, qty: int, *,
                           connect_timeout: Optional[float] = None,
                           read_timeout: Optional[float] = None) -> OrderSubmission:
        """Send one domestic KRX limit order with positive integer price and quantity."""
        caps = self.order_capabilities()
        if (not self._account_scope()[0] or not _valid_symbol(code)
                or side not in (ORDER_FLAG.BUY, ORDER_FLAG.SELL)
                or type(price) is not int or price <= 0 or type(qty) is not int or qty <= 0):
            return self._not_sent("A configured account, symbol, side, positive price and quantity are required")
        kwargs = {"order_type": "limit", "max_retries": 0} if caps.provider == APIProvider.KIS else {}
        return self._submit(caps, self.do_order, (self._order_symbol(caps, code), side, price, qty), kwargs,
                            connect_timeout, read_timeout, code=code)

    def cancel_remaining_order(self, reference: OrderReference, qty: int, *,
                               connect_timeout: Optional[float] = None,
                               read_timeout: Optional[float] = None) -> OrderSubmission:
        """Request cancellation of the specified remaining quantity on today's original order."""
        caps = self.order_capabilities()
        kind = OrderNumberKind.MARKET if caps.provider == APIProvider.NH else OrderNumberKind.BROKER
        if (not self._scope_matches(reference, caps) or reference.number_kind != kind
                or reference.original_order_num
                or reference.order_date != _today() or not _number(reference.order_num)
                or not str(reference.order_num).isascii() or not str(reference.order_num).isdecimal()
                or not _valid_symbol(reference.code) or type(qty) is not int or qty <= 0):
            return self._not_sent("A current account's same-day order reference and positive remaining quantity are required",
                                  reference)
        kwargs = {}
        if caps.provider == APIProvider.KIS:
            if not reference.branch_no:
                return self._not_sent("KIS cancellation requires the original routing branch", reference)
            kwargs = dict(krx_fwdg_ord_orgno=reference.branch_no, qty_all_ord_yn="N",
                          order_type="limit", max_retries=0)
        return self._submit(caps, self.do_order_cancel,
                            (reference.order_num, self._order_symbol(caps, reference.code), qty),
                            kwargs, connect_timeout, read_timeout, code=reference.code, original=reference)

    @staticmethod
    def _order_symbol(caps, code):
        return f"A{code}" if caps.provider == APIProvider.LS and caps.mode == "virtual" else code

    def _submit(self, caps, call, args, kwargs, connect_timeout, read_timeout, *, code, original=None):
        try:
            for value in (connect_timeout, read_timeout):
                if value is not None and (isinstance(value, bool) or not isfinite(value) or value <= 0):
                    raise ValueError("timeouts must be finite and positive")
            timeout = self._call_timeout(connect_timeout, read_timeout) or self.DEFAULT_TIMEOUT
        except (TypeError, ValueError, OverflowError):
            return self._not_sent("Timeouts must be finite, positive seconds", original)

        day = _today()
        if original is not None and day != original.order_date:
            return self._not_sent("The original order date has passed", original)
        request = {"api": self, "timeout": timeout, "started": False, "status": None}
        token = ORDER_WRITE.set(request)
        try:
            result = call(*args, **kwargs)
        except (FinestockError, AttributeError, KeyError, ValueError, TypeError, OverflowError) as error:
            result = OrderResult(error=ErrorResponse.from_exception(self.api_type, error))
        finally:
            ORDER_WRITE.reset(token)

        if result.ok:
            returned_account = str(result.order.account_num or "").strip()
            if caps.provider == APIProvider.LS:
                if returned_account and returned_account not in self._order_account_numbers():
                    return self._unknown_submission(original)
                if result.order.code not in (code, f"A{code}"):
                    return self._unknown_submission(original)
            if caps.provider == APIProvider.LS and original is not None:
                number = _number(result.change_order_num)
                if not _same_number(_number(result.order.order_num), original.order_num):
                    return self._unknown_submission(original)
                if _same_number(number, original.order_num):
                    number = ""
            else:
                number = _number(result.order.order_num)
                if not number.isascii() or not number.isdecimal():
                    return self._unknown_submission(original)
            # LS's legacy cancellation can acknowledge the request without returning its child ID.
            kind = OrderNumberKind.MARKET if caps.provider == APIProvider.NH else OrderNumberKind.BROKER
            reference = None
            if number and number.isascii() and number.isdecimal() and day == _today():
                reference = self._reference(caps, day, code, number, kind, result.order.krx_fwdg_ord_orgno,
                                            original.order_num if original else "")
            return OrderSubmission(OrderOutcome.ACCEPTED, result, reference, original)

        error = result.error
        if self._confirmed_rejection(caps, error, original):
            return OrderSubmission(OrderOutcome.REJECTED, result, original=original)
        return self._unknown_submission(original, error)

    def _order_account_numbers(self):
        account, product = self._account_scope()
        return (account, account + product)

    @staticmethod
    def _confirmed_rejection(caps, error, original):
        if (error is None or error.result_unknown or not error.broker_code or not isinstance(error.raw, dict)
                or error.http_status in (408, 425, 429)):
            return False
        raw = error.raw
        if caps.provider == APIProvider.KIS:
            # 주문 원장이 업무상 거절하면 rt_cd 7과 APBK 코드가 온다(2026-12-24 실계좌 APBK1497). 다른 코드의 7은 모른다.
            result = str(raw.get("rt_cd"))
            return result in ("1", "2") or result == "7" and str(error.broker_code).startswith("APBK")
        if caps.provider == APIProvider.KIWOOM:
            code = str(raw.get("return_code"))
            return code.lstrip("-").isdecimal() and int(code) != 0
        code = str(raw.get("rsp_cd", ""))
        if caps.provider == APIProvider.LS and caps.mode == "virtual" and original is not None and code == "00463":
            return False
        if code in ("00000", "00039", "00040", "00156", "00200"):
            return False
        return code.isdecimal() if error.code == ErrorCode.UNKNOWN else bool(code)

    def _unknown_submission(self, original, error=None):
        if error is None:
            error = ErrorResponse.of(ErrorCode.SERVER_ERROR, provider=self.api_type)
        return OrderSubmission(OrderOutcome.UNKNOWN, OrderResult(error=error), original=original)

    def query_order_history(self, frdate, todate, *, code: str = "") -> OrderHistory:
        """Fetch a complete order history or report why it could not be completed."""
        caps = self.order_capabilities()
        start, end = self._history_range(frdate, todate, None)
        if not self._account_scope()[0]:
            error = ErrorResponse.of(ErrorCode.INVALID_REQUEST, provider=self.api_type,
                                     broker_message="Configure the order account before querying history")
            return OrderHistory(HistoryStatus.FAILED, error=error)
        if (caps.history_scope == "31_days" and (end - start).days >= 31
                or caps.history_scope == "today" and (start != end or start.strftime("%Y%m%d") != _today())
                or caps.history_scope == "kis_3_month_boundary"
                and start < self._months_ago(datetime.now(KST).date(), 3) <= end):
            return OrderHistory(HistoryStatus.UNSUPPORTED)
        try:
            rows = self.get_order_history(frdate, todate, code=code)
            first, last = start.strftime("%Y%m%d"), end.strftime("%Y%m%d")
            if any(not first <= row.order_date <= last for row in rows):
                raise FinestockIncompleteHistoryError("Order history contains a row outside the requested period")
            return OrderHistory(HistoryStatus.COMPLETE, self._settle_canceled(
                caps, tuple(self._history_entry(caps, row) for row in rows)))
        except NotImplementedError:
            return OrderHistory(HistoryStatus.UNSUPPORTED)
        except (FinestockIncompleteHistoryError, AttributeError, KeyError, ValueError, TypeError, OverflowError) as error:
            return OrderHistory(HistoryStatus.INCOMPLETE, error=ErrorResponse.from_exception(self.api_type, error))
        except FinestockError as error:
            return OrderHistory(HistoryStatus.FAILED, error=ErrorResponse.from_exception(self.api_type, error))

    @staticmethod
    def _settle_canceled(caps, entries):
        """취소된 원주문의 상태를 CANCELED로 정한다.

        LS·KIS·키움·DB는 취소된 원주문 행에 취소 표시를 하지 않고 잔량만 0으로 만든다(2026-12-24 모의 실측). 잔량이 0인데
        다 체결되지 않았고, 이 주문을 가리키는 행이 모두 취소이며 그 수량의 합이 체결되지 않은 수량과 같으면 취소된
        것이다(나눠서 취소할 수 있다. 2026-12-24 실계좌). 정정이 섞였거나 수량이 다르면 그대로 둔다.
        """
        if caps.provider not in (APIProvider.LS, APIProvider.KIS, APIProvider.KIWOOM, APIProvider.DB):
            return entries
        changes = {}
        for item in entries:
            if item.original:
                key = (item.original.order_date, item.original.code, item.original.order_num.lstrip("0"))
                changes.setdefault(key, []).append(item)
        settled = []
        for entry in entries:
            row, state = entry.record, entry.state
            related = changes.get((entry.reference.order_date, entry.reference.code,
                                   entry.reference.order_num.lstrip("0")), [])
            if (state == OrderState.UNKNOWN and row.remain_qty == 0 and row.order_qty > entry.filled_quantity
                    and all(item.record.canceled and item.state in (OrderState.CANCELED, OrderState.CANCEL_ACCEPTED)
                            for item in related)
                    and OrderAPI._canceled_quantity(caps, entry, related) == row.order_qty - entry.filled_quantity):
                entry = replace(entry, state=OrderState.CANCELED)
            settled.append(entry)
        return tuple(settled)

    @staticmethod
    def _canceled_quantity(caps, entry, related):
        """원주문을 가리키는 취소 주문들이 취소한 수량의 합. 확정할 수 없으면 None."""
        ordered = sum(item.record.order_qty for item in related)
        if caps.provider != APIProvider.LS:
            return ordered
        # LS는 취소 확인과 취소된 수량을 행에 싣는다. 확인되지 않은 취소가 섞이면 정하지 않는다.
        side = entry.record.order_flag
        if side is None or any(item.state != OrderState.CANCELED or item.record.remain_qty or item.filled_quantity
                               or item.record.rejected_qty or item.record.order_flag != side for item in related):
            return None
        canceled = sum(item.record.order_qty if item.record.canceled_qty is None else item.record.canceled_qty
                       for item in related)
        if caps.mode == "virtual" and not canceled and entry.record.canceled_qty == ordered:
            return ordered  # LS 모의는 취소된 수량을 원주문 행에만 싣기도 한다
        return canceled

    def _history_entry(self, caps, row):
        kind = OrderNumberKind.INTEGRATED if caps.provider == APIProvider.NH else OrderNumberKind.BROKER
        source = (AmountSource.BROKER if caps.provider in (APIProvider.KIS, APIProvider.NH)
                  else AmountSource.CALCULATED)
        quantity, amount = row.filled_qty, row.filled_amt
        if row.cumulative_filled_qty is not None and row.cumulative_filled_qty != quantity:
            quantity = row.cumulative_filled_qty
            amount, source = None, AmountSource.UNAVAILABLE
        if (not _number(row.order_num) or not row.code or row.order_qty < 0 or quantity < 0
                or row.remain_qty < 0 or quantity + row.remain_qty > row.order_qty or row.filled_amt < 0):
            raise FinestockIncompleteHistoryError("Invalid order history identifiers or quantities")
        self._parse_date(row.order_date, "order_date")
        ref = self._reference(caps, row.order_date, row.code, row.order_num, kind, row.branch_no,
                              _number(row.orig_order_num))
        original = (self._reference(caps, row.order_date, row.code, row.orig_order_num, kind)
                    if _number(row.orig_order_num) else None)
        state = OrderState.UNKNOWN
        if row.rejected_qty > 0 and row.rejected_qty == row.order_qty and not quantity:
            state = OrderState.REJECTED
        elif row.canceled and original:
            state = (OrderState.CANCELED if row.cancel_confirmed or caps.provider == APIProvider.DB
                     else OrderState.CANCEL_ACCEPTED)
        elif row.order_qty > 0 and quantity == row.order_qty and row.remain_qty == 0:
            state = OrderState.FILLED
        elif row.remain_qty > 0:
            state = OrderState.PARTIALLY_FILLED if quantity else OrderState.ACCEPTED
        elif row.canceled and (caps.provider in (APIProvider.KIS, APIProvider.DB)
                              or row.canceled_qty == row.order_qty - quantity):
            state = OrderState.CANCELED
        return OrderHistoryEntry(row, ref, original, source, state, quantity, amount)

    def reconcile_order(self, reference: Optional[OrderReference]) -> OrderMatch:
        """Match an order by a trusted identifier in complete history for the recorded order day."""
        caps = self.order_capabilities()
        if (not self._scope_matches(reference, caps) or not _number(reference.order_num)
                or not isinstance(reference.order_num, str) or not reference.code):
            return OrderMatch(MatchStatus.UNCONFIRMED, HistoryStatus.UNSUPPORTED)
        history = self.query_order_history(reference.order_date, reference.order_date, code=reference.code)
        if history.status != HistoryStatus.COMPLETE:
            return OrderMatch(MatchStatus.UNCONFIRMED, history.status, error=history.error)
        expected_kind = OrderNumberKind.INTEGRATED if caps.provider == APIProvider.NH else OrderNumberKind.BROKER
        if reference.number_kind != expected_kind:
            return OrderMatch(MatchStatus.UNCONFIRMED, history.status)

        matches = tuple(entry for entry in history.records if entry.reference.code == reference.code
                        and entry.reference.order_date == reference.order_date
                        and _same_number(entry.reference.order_num, reference.order_num)
                        and (not reference.original_order_num or entry.original is not None
                             and _same_number(entry.original.order_num, reference.original_order_num)))
        if reference.branch_no and caps.provider == APIProvider.KIS:
            candidates = matches
            matches = tuple(entry for entry in matches if entry.reference.branch_no == reference.branch_no)
            if candidates and not matches:
                return OrderMatch(MatchStatus.UNCONFIRMED, history.status)
        if len(matches) > 1:
            return OrderMatch(MatchStatus.AMBIGUOUS, history.status)
        if not matches:
            return OrderMatch(MatchStatus.NOT_FOUND, history.status)

        entry = matches[0]
        related = tuple(item for item in history.records if item.original and item is not entry
                        and item.original.code == entry.reference.code
                        and item.original.order_date == entry.reference.order_date
                        and _same_number(item.original.order_num, reference.order_num))
        return OrderMatch(MatchStatus.MATCHED, history.status, entry.state, entry, related)

    def query_order_account(self, *, code: Optional[str] = None,
                            price: Optional[int] = None) -> OrderAccountSnapshot:
        """Read account cash and holdings, optionally with a symbol-specific orderable quote."""
        caps = self.order_capabilities()
        if (code is None) != (price is None):
            raise ValueError("code and positive price must be supplied together")
        orderable = None
        if code is not None:
            if not _valid_symbol(code) or type(price) is not int or price <= 0:
                raise ValueError("code and positive integer price are required")
            if not caps.symbol_orderable:
                raise NotImplementedError("Symbol-specific orderable cash is unavailable on this adapter")
        account = self.get_balance()
        if account is None:
            raise FinestockError("Account query did not return an account")
        if (caps.provider == APIProvider.LS and self._account_scope()[0]
                and str(account.account_num) + str(account.account_num_sub) not in self._order_account_numbers()):
            raise FinestockError("LS account response does not match the configured order account")
        complete = account.holdings_complete
        if caps.provider == APIProvider.KIWOOM:
            account = replace(account, hold=self.get_holds(), holdings_complete=True)
            complete = True
        if code is not None:
            orderable = self.get_orderable(code, price)
        return OrderAccountSnapshot(account, account.deposit if account.deposit_reported else None,
                                    account.cash_orderable, orderable, complete, datetime.now(timezone.utc))

    def set_order_notice_queue(self, queue):
        """Set an optional queue.Queue-compatible destination for normalized OrderNotice objects."""
        self.order_notice_queue = queue

    async def subscribe_order_notices(self, *, hts_id: Optional[str] = None, status: bool = True) -> None:
        """Subscribe or unsubscribe using the account or user scope reported by order_capabilities()."""
        caps = self.order_capabilities()
        if caps.notice_scope is None:
            raise NotImplementedError("Order notice subscription is unavailable on this adapter")
        if caps.notice_scope == "hts_id":
            if hts_id is None:
                hts_id = self.hts_id
            if not isinstance(hts_id, str) or not hts_id.strip():
                raise ValueError("hts_id is required")
            await self.recv_order_status(hts_id.strip(), status)
        elif caps.provider in (APIProvider.LS, APIProvider.DB, APIProvider.NH):
            await self._subscribe_account_notices(status)
        else:
            await self.recv_order_status(status=status)

    def _publish_order_notice(self, trade, *, state=None, received_at=None, account_num=None,
                              cumulative_filled_quantity=None, cumulative_filled_amount=None):
        queue = getattr(self, "order_notice_queue", None)
        if queue is None:
            return
        caps = self.order_capabilities()
        if state is None:
            state = {
                TRADE_FLAG.ORDER: OrderState.ACCEPTED, TRADE_FLAG.REJECT: OrderState.REJECTED,
                TRADE_FLAG.MODIFY: OrderState.MODIFIED, TRADE_FLAG.CANCEL: OrderState.CANCELED,
                TRADE_FLAG.COMPLETE: OrderState.FILL,
            }.get(trade.trade_flag, OrderState.UNKNOWN)
        if state == OrderState.FILL:
            filled = cumulative_filled_quantity if cumulative_filled_quantity is not None else trade.trade_qty
            if filled <= 0:
                state = OrderState.UNKNOWN
            elif trade.remaining_qty == 0:
                state = OrderState.FILLED
            elif trade.remaining_qty is not None and trade.remaining_qty > 0:
                state = OrderState.PARTIALLY_FILLED
            elif filled == trade.qty:
                state = OrderState.FILLED
        broker_time = trade.trade_time if trade.trade_time_source == "BROKER" else trade.order_time
        if trade.trade_time_source == "RECEIVED" or not str(broker_time or "").strip(" 0:"):
            broker_time = None
        if trade.trade_flag != TRADE_FLAG.COMPLETE:
            trade = replace(trade, trade_qty=0, trade_price=0, fill_id=None)
        number_kind = (OrderNumberKind.UNSPECIFIED if caps.provider == APIProvider.NH else OrderNumberKind.BROKER)
        queue.put(OrderNotice(
            state, trade, caps.provider.value, caps.mode, number_kind,
            _number(trade.order_num) or None, _number(trade.orig_order_num) or None,
            broker_time or None, received_at or datetime.now(timezone.utc), account_num or trade.account_num,
            cumulative_filled_quantity, cumulative_filled_amount,
        ))
