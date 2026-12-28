"""지수 분봉의 마감 데이터 정리(KIS·DB·키움 공통)."""
import dataclasses
import re
from datetime import datetime, timedelta

from loguru import logger

_CLOSE_TIMES = ("163000", "153000")  # 수능일처럼 1시간 밀린 날을 먼저 본다
_MERGE_MINUTES = 10


def _is_clock_time(value):
    return bool(re.fullmatch(r"([01][0-9]|2[0-3])[0-5][0-9][0-5][0-9]", str(value or "")))


def _shift(hhmmss, minutes):
    return (datetime.strptime(hhmmss, "%H%M%S") + timedelta(minutes=minutes)).strftime("%H%M%S")


def _closing_time(bars):
    """마감 봉 시각. 종가 단일가 동안(마감 전 5분)은 거래가 없다는 점으로 찾는다. 없으면 None."""
    traded = {b.time for b in bars if b.volume}
    present = {b.time for b in bars}
    for candidate in _CLOSE_TIMES:
        if candidate in present and not any(_shift(candidate, -k) in traded for k in range(1, 6)):
            return candidate
    return None


def merge_closing_bars(bars, *, cumulative_amount=False, source=""):
    """지수 분봉을 시간순으로 정렬하고, 마감 뒤에 따로 오는 행을 마감 봉(15:30)에 합친다.

    KIS·DB는 마감 데이터를 15:30 봉, 15:31~15:32 봉, 그리고 시각이 888888·999999인 행으로 나눠 준다(공식 설명은
    찾지 못했다). 키움은 15:31~15:33 봉으로 나눠 준다. 버리면 거래량 대부분과 공식 종가가 사라진다. 2026-12-22~23 코스피·코스닥에서 이들을 합친 값이
    LS t8409의 15:30 봉과 일치했다: 시가는 마감 봉, 종가는 마지막 행, 고가·저가는 전체 범위, 거래량은 합계.
    cumulative_amount=True(KIS)면 거래대금이 당일 누적값이라 더하지 않고 가장 큰 값을 쓴다.
    """
    by_day = {}
    for bar in bars:
        by_day.setdefault(bar.workday, []).append(bar)
    result = []
    for day in sorted(by_day):
        rows = sorted(by_day[day], key=lambda b: b.time or "")  # 888888·999999는 숫자로도 맨 뒤다
        clock = [b for b in rows if _is_clock_time(b.time)]
        markers = [b for b in rows if not _is_clock_time(b.time)]
        close = _closing_time(clock)
        if close is None:
            if markers and clock:
                # 1시간봉처럼 15:30 봉이 없으면 마지막 봉이 마감을 포함한다.
                logger.warning(f"[{source}] {day}: 마감 봉을 찾지 못해 마감 데이터를 마지막 봉({clock[-1].time})에 합칩니다")
                close = clock[-1].time
            elif markers:
                logger.warning(f"[{source}] {day}: 시각이 있는 봉이 없어 마감 데이터 {len(markers)}행을 뺍니다")
        if close is None:
            result.extend(clock)
            continue
        # 종가 단일가 동안(15:20대) 거래 없이 직전 지수만 되풀이하는 봉은 뺀다. KIS·DB만 준다.
        auction = _shift(close, -_MERGE_MINUTES)
        clock = [b for b in clock if b.volume or not auction <= b.time < close]
        cutoff = _shift(close, _MERGE_MINUTES)
        tail = [b for b in clock if close < b.time < cutoff] + markers
        base = next(b for b in clock if b.time == close)
        if tail:
            group = [base] + tail
            amounts = [b.volume_amt for b in group if b.volume_amt is not None]
            base = dataclasses.replace(
                base, price=tail[-1].price, close=tail[-1].close, high=max(b.high for b in group),
                low=min(b.low for b in group), volume=sum(b.volume or 0 for b in group),
                volume_amt=(max if cumulative_amount else sum)(amounts) if amounts else None)
        result.extend([b for b in clock if b.time < close] + [base] + [b for b in clock if b.time >= cutoff])
    return result
