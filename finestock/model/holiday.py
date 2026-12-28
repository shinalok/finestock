from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class HolidayInfo:
    """국내 휴장일(개장일) 조회 결과의 하루치. 증권사와 무관한 표준 모델이다."""
    date: date
    weekday_code: str          # 증권사 원본 요일 구분 코드(KIS wday_dvsn_cd: 01=일 … 07=토)
    is_business_day: bool      # 영업일 여부
    is_trading_day: bool       # 거래일 여부
    is_open: bool              # 개장일 여부 — 증시 개장 판단은 이 값만 신뢰한다
    is_settlement_day: bool    # 결제일 여부
