"""결제 기준 매매내역(get_trade_history)의 공통 처리. API 클래스가 상속해 쓴다.

증권사는 _trade_history_rows(start, end, first)로 원본 행을, _trade_history_record(row)로 TradeHistory를 만든다.
"""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta

from loguru import logger

from finestock.model import ORDER_FLAG, TradeHistory
from .errors import FinestockAPIError, FinestockError, FinestockIncompleteHistoryError
from .support import unsupported


class TradeHistoryAPI:
    _SETTLEMENT_DAYS = 2  # 국내주식 결제는 체결일의 2거래일 뒤다. 결제 주기가 바뀌면 여기만 고친다
    _TRADING_DAY_CODES = ("005930", "069500")  # 거래일을 읽을 종목. 한쪽이 거래정지여도 빠지지 않게 둘을 합친다
    _TRADE_HISTORY_CHUNK_DAYS = 365  # 한 번에 조회할 달력 일수

    @unsupported
    def get_trade_history(self, frdate, todate, code="", order_flag=None):
        """매매내역 조회를 연동하지 않은 증권사의 기본 동작. 지원하는 증권사가 오버라이드한다."""
        raise NotImplementedError(f"{self.api_type}.get_trade_history is not supported yet")

    def _collect_trade_history(self, frdate, todate, code, order_flag):
        """기간을 나눠 끝까지 받고, 검사하고, 거르고, 체결일을 채운다."""
        start, end = self._history_range(frdate, todate, order_flag)
        records, cursor = [], start
        while cursor <= end:
            last = min(cursor + timedelta(days=self._TRADE_HISTORY_CHUNK_DAYS - 1), end)
            first, last_text = cursor.strftime("%Y%m%d"), last.strftime("%Y%m%d")
            for row in self._trade_history_rows(first, last_text, cursor == start):
                record = self._trade_history_record(row)
                if not first <= record.settle_date <= last_text:
                    raise FinestockIncompleteHistoryError(
                        f"{self.api_type} trade history returned a row outside the requested dates")
                records.append(record)
            cursor = last + timedelta(days=1)
        numbered = Counter((r.settle_date, r.trade_no) for r in records if r.trade_no)
        if any(count > 1 for count in numbered.values()):
            raise FinestockIncompleteHistoryError(
                f"{self.api_type} trade history returned the same trade number twice (page overlap)")
        # 거래번호가 없으면 중복 수신인지 별개의 매매인지 가릴 수 없다. 지우지 않고 알리기만 한다.
        repeated = sum(count - 1 for count in Counter(r for r in records if not r.trade_no).values())
        if repeated:
            self._trade_history_warning(f"모든 값이 같은 행이 {repeated}개 더 있습니다. 중복 수신인지 확인이 필요합니다")
        if end >= datetime.now(self._KST).date():
            self._trade_history_warning("결제가 끝난 매매만 나옵니다. 최근 2거래일의 매매는 get_order_history()로 확인하세요")

        if code:
            records = [r for r in records if r.code == code]
        unknown = sum(r.order_flag is None for r in records)
        if unknown and order_flag is not None:
            raise FinestockAPIError(
                f"{self.api_type} trade history has {unknown} rows whose side is unknown; query without order_flag")
        if unknown:
            self._trade_history_warning(f"매수·매도를 알 수 없는 행이 {unknown}개 있습니다(order_flag=None)")
        if order_flag is not None:
            records = [r for r in records if r.order_flag == order_flag]
        records.sort(key=lambda r: r.settle_date)  # 안정 정렬이라 같은 날의 순서는 증권사가 준 대로다
        return self._fill_trade_dates(self._blank_unsettled(records))

    def _trade_history_warning(self, message):
        logger.warning(f"[{self.api_type}.get_trade_history] {message}")

    def _blank_unsettled(self, records):
        """수량과 단가가 있는데 거래금액이 0이면 아직 정산 전이다(LS 실전, 결제 당일 2026-12-29). 0원으로 읽히지 않게 비운다."""
        pending = [not r.amount and bool(r.qty and r.price) for r in records]
        if any(pending):
            self._trade_history_warning(f"금액이 아직 0인 행이 {sum(pending)}개 있습니다. 금액·수수료·세금을 None으로 둡니다")
        return [replace(r, amount=None, fee=None, tax=None, after_deposit=None, interest=None, overdue_fee=None)
                if wait else r for r, wait in zip(records, pending)]

    def _fill_trade_dates(self, records):
        """체결일이 빈 행을 계산해 채운다. 계산할 수 없으면 None으로 두고 경고한다."""
        missing = sorted({r.settle_date for r in records if not r.trade_date})
        if not missing:
            return records
        days = self._trading_days(missing[0], missing[-1])
        today = datetime.now(self._KST).strftime("%Y%m%d")
        dates = {}
        for settle in missing:
            before = [day for day in days if day < settle]
            # 결제일이 거래일 목록에 없으면 목록에 빠진 날이 있다는 뜻이라 세지 않는다. 오늘 일봉은 아직 없을 수 있다.
            if len(before) >= self._SETTLEMENT_DAYS and (settle in days or settle == today):
                dates[settle] = before[-self._SETTLEMENT_DAYS]
        failed = [settle for settle in missing if settle not in dates]
        if failed:
            self._trade_history_warning(f"거래일을 확인하지 못해 결제일 {len(failed)}일치의 체결일을 비워 둡니다(trade_date=None)")
        return [r if r.trade_date or r.settle_date not in dates
                else replace(r, trade_date=dates[r.settle_date], trade_date_estimated=True) for r in records]

    def _trading_days(self, first, last):
        """장이 열린 날(YYYYMMDD) 목록. 일봉이 있는 날이라 연휴·임시공휴일·연말 휴장일이 빠져 있다. 못 구하면 빈 목록이다."""
        if not self.supports("get_ohlcv"):  # NH 모의는 시세가 없다
            return []
        try:
            return self._read_trading_days(first, last)
        except FinestockError as error:
            self._trade_history_warning(f"거래일 확인용 일봉 조회 실패({type(error).__name__})")
            return []

    def _read_trading_days(self, first, last):
        """first의 30일 전부터 last까지 장이 열린 날. 가장 긴 연휴가 있어도 first 앞의 2거래일이 들어온다.

        한 종목만으로는 거래정지일을 가리지 못하므로 한쪽이라도 조회에 실패하면 예외다.
        """
        start = (datetime.strptime(first, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d")
        return sorted({str(price.workday)[:8] for code in self._TRADING_DAY_CODES
                       for price in self.get_ohlcv(code, start, last)})

    def _trade_history_pages(self, send, flag_header, key_header, first):
        """연속조회 공통 반복. send(page, 이어받기 헤더)는 (응답, 행 목록, 다음 페이지 여부)를 돌려준다.

        첫 구간의 첫 페이지 실패는 원래 예외 그대로, 그 뒤의 실패는 FinestockIncompleteHistoryError다.
        """
        rows, seen, extra = [], set(), {}
        for page in range(self._HISTORY_MAX_PAGES):
            with self._history_page(page if first else page + 1):
                response, block, more = send(page, extra)
            if not isinstance(block, list) or not all(isinstance(row, dict) for row in block):
                raise FinestockIncompleteHistoryError(f"Invalid {self.api_type} trade history block")
            rows.extend(block)
            if not more:
                return rows
            key = str(response.headers.get(key_header) or "").strip()
            if not key or key in seen:
                raise FinestockIncompleteHistoryError(
                    f"{self.api_type} get_trade_history: server announced more pages but gave no new continuation key")
            seen.add(key)
            extra = {flag_header: "Y", key_header: key}
        raise FinestockIncompleteHistoryError(
            f"{self.api_type} get_trade_history: more than {self._HISTORY_MAX_PAGES} pages; refusing to truncate")

    def _make_trade_history(self, row, *, settle, code, name, side, trade_type, qty, price, amount, fee, tax,
                            deposit="", balance="", interest="", overdue="", currency="", trade_no="", trade_date=None):
        """행에서 이름으로 읽어 TradeHistory를 만든다. 인자는 필드 이름이고 trade_date만 값이다."""
        def number(key, required=False):
            try:
                return self._pnl_number(row, key, required=required, label=f"{self.api_type} trade history") if key else None
            except FinestockIncompleteHistoryError:
                raise
            except FinestockAPIError as error:
                raise FinestockIncompleteHistoryError(str(error)) from None

        text = lambda key: str(row.get(key) or "").strip()
        day, item = text(settle), text(code)
        if len(item) == 7 and item[0] in "AJQ":  # A 주식 / J ELW / Q ETN
            item = item[1:]
        if len(day) != 8 or not day.isdigit() or not item:
            raise FinestockIncompleteHistoryError(f"{self.api_type} trade history response is missing {code} or {settle}")
        kind = text(side)
        buy, sell = "매수" in kind, "매도" in kind
        return TradeHistory(
            settle_date=day, code=item, name=text(name),
            order_flag=None if buy == sell else ORDER_FLAG.BUY if buy else ORDER_FLAG.SELL,
            trade_type=text(trade_type), qty=number(qty, True), price=number(price, True), amount=number(amount, True),
            trade_date=trade_date, fee=number(fee), tax=number(tax), currency=text(currency),
            after_deposit=number(deposit), after_qty=number(balance), interest=number(interest),
            overdue_fee=number(overdue), trade_no=text(trade_no))

    def _without_cancelled(self, rows, key):
        """취소로 표시된 행을 뺀다. LS·DB는 "정상"이나 빈 값, "취소"나 1이다."""
        kept = [row for row in rows if str(row.get(key) or "").strip() != "1" and "취소" not in str(row.get(key) or "")]
        if len(kept) != len(rows):
            self._trade_history_warning(f"취소된 거래 {len(rows) - len(kept)}행을 뺐습니다")
        return kept
