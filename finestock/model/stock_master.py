from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple


class SecurityType(str, Enum):
    """원천의 구분값으로 확인된 증권 종류. 확인할 수 없으면 이 값 대신 None을 쓴다."""
    COMMON = "common"        # 보통주
    PREFERRED = "preferred"  # 우선주
    ETF = "etf"
    ETN = "etn"
    SPAC = "spac"            # 기업인수목적회사(스팩)
    REIT = "reit"            # 부동산투자회사(리츠)
    OTHER = "other"          # DR·외국주권·수익증권 등 위 여섯 가지가 아님이 확인된 유형. 상세는 security_type_raw


@dataclass(frozen=True)
class StockIndustry:
    """업종 분류 한 단계. 증권사마다 코드 체계가 다르므로 scheme이 같은 것끼리만 비교한다."""
    scheme: str                  # 코드 체계 (예: KIS_INDEX_INDUSTRY)
    code: str                    # 원문 코드(선행 0 보존)
    name: Optional[str] = None   # 같은 원천에서 이름을 확인하지 못하면 None
    level: Optional[str] = None  # large/medium/small. 원천이 단계를 주지 않으면 None
    source: Optional[str] = None


@dataclass(frozen=True)
class StockMaster:
    """종목마스터 한 행. 원천이 주지 않거나 확인할 수 없는 값은 None(업종은 빈 튜플)이다."""
    code: str                    # 해당 증권사의 단축코드 원문. 영문자·선행 0 보존(KIS의 ETN은 Q500067 형태)
    name: str
    provider: str                # 조회한 API 클래스 이름 (예: Kis, KiwoomV)
    source: str                  # 원천 파일·TR (예: KIS:kospi_code.mst)
    observed_at: str             # 수집 시각(KST, ISO 8601)
    source_url: Optional[str] = None
    market: Optional[str] = None  # 상장시장 KOSPI/KOSDAQ
    isin: Optional[str] = None
    security_type: Optional[SecurityType] = None
    security_type_raw: Optional[str] = None     # 판정에 쓴 원본 구분값
    security_type_source: Optional[str] = None  # security_type을 확인한 원천
    industries: Tuple[StockIndustry, ...] = ()  # 체계별로 넓은 분류 → 좁은 분류 순

    def industry(self, scheme: Optional[str] = None) -> Optional[StockIndustry]:
        """지정한 체계의 가장 좁은 분류. scheme을 생략하면 첫 번째(조회한 증권사 자체) 체계를 쓴다."""
        if scheme is None:
            scheme = self.industries[0].scheme if self.industries else None
        matched = [item for item in self.industries if item.scheme == scheme]
        return matched[-1] if matched else None

    def _industry_value(self, name):
        item = self.industry()
        return getattr(item, name) if item is not None else None

    @property
    def industry_scheme(self) -> Optional[str]:
        return self._industry_value("scheme")

    @property
    def industry_code(self) -> Optional[str]:
        return self._industry_value("code")

    @property
    def industry_name(self) -> Optional[str]:
        return self._industry_value("name")

    @property
    def industry_level(self) -> Optional[str]:
        return self._industry_value("level")

    @property
    def industry_source(self) -> Optional[str]:
        return self._industry_value("source")


__all__ = ['SecurityType', 'StockIndustry', 'StockMaster']
