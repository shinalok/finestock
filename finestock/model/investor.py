from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class InvestorFlow:
    """일별 투자자 매매동향(순매수).

    - 금액 단위는 항상 **원(KRW)** 정수이다 (증권사별 천원/백만원 단위 차이를 finestock이 흡수).
      증권사가 금액을 주지 않으면(NH 종목별 조회) None이다. 수량에 가격을 곱해 추정하지 않는다.
    - 수량 단위는 **주(int)**이다 (제공되지 않는 경우 None).
    - 외국인은 KIS·LS·키움이 등록·미등록 외국인 합계, DB·NH가 등록 외국인이다.
    - 부호: 순매수 = 매수 - 매도. 양수는 순매수, 음수는 순매도.
    - workday: YYYYMMDD 형식 문자열.
    - provisional: 장중 또는 장 마감 직후의 잠정치 여부(증권사 제공 시 bool, 미제공 시 None).
    """

    workday: str
    code: str
    foreign_net_amt: Optional[int]
    institution_net_amt: Optional[int]
    individual_net_amt: Optional[int]
    foreign_net_qty: Optional[int] = None
    institution_net_qty: Optional[int] = None
    individual_net_qty: Optional[int] = None
    foreign_buy_amt: Optional[int] = None
    foreign_sell_amt: Optional[int] = None
    institution_buy_amt: Optional[int] = None
    institution_sell_amt: Optional[int] = None
    individual_buy_amt: Optional[int] = None
    individual_sell_amt: Optional[int] = None
    foreign_buy_qty: Optional[int] = None
    foreign_sell_qty: Optional[int] = None
    institution_buy_qty: Optional[int] = None
    institution_sell_qty: Optional[int] = None
    individual_buy_qty: Optional[int] = None
    individual_sell_qty: Optional[int] = None
    provisional: Optional[bool] = None

    @property
    def date(self) -> str:
        """소비자 편의용 일자 문자열 (workday와 동일, YYYYMMDD)."""
        return self.workday

    @property
    def foreign(self) -> Optional[int]:
        """외국인 순매수 금액 (원)."""
        return self.foreign_net_amt

    @property
    def institution(self) -> Optional[int]:
        """기관 순매수 금액 (원)."""
        return self.institution_net_amt

    @property
    def individual(self) -> Optional[int]:
        """개인 순매수 금액 (원)."""
        return self.individual_net_amt

    def to_dict(self) -> Dict[str, Any]:
        """소비자 서브프로세스/JSON 직렬화를 위한 딕셔너리 변환."""
        return {
            "workday": self.workday,
            "date": self.workday,
            "code": self.code,
            "foreign": self.foreign_net_amt,
            "institution": self.institution_net_amt,
            "individual": self.individual_net_amt,
            "foreign_net_amt": self.foreign_net_amt,
            "institution_net_amt": self.institution_net_amt,
            "individual_net_amt": self.individual_net_amt,
            "foreign_net_qty": self.foreign_net_qty,
            "institution_net_qty": self.institution_net_qty,
            "individual_net_qty": self.individual_net_qty,
            "foreign_buy_amt": self.foreign_buy_amt,
            "foreign_sell_amt": self.foreign_sell_amt,
            "institution_buy_amt": self.institution_buy_amt,
            "institution_sell_amt": self.institution_sell_amt,
            "individual_buy_amt": self.individual_buy_amt,
            "individual_sell_amt": self.individual_sell_amt,
            "foreign_buy_qty": self.foreign_buy_qty,
            "foreign_sell_qty": self.foreign_sell_qty,
            "institution_buy_qty": self.institution_buy_qty,
            "institution_sell_qty": self.institution_sell_qty,
            "individual_buy_qty": self.individual_buy_qty,
            "individual_sell_qty": self.individual_sell_qty,
            "provisional": self.provisional,
        }
