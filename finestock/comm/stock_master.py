"""종목마스터(get_stock_master)의 증권사 공통 처리와 공개 마스터 파일 파서.

원칙: 원천이 말해 주지 않은 값은 None으로 두고, 구조가 예상과 다르면 틀린 값을 만들지 않고 예외를 낸다.
다른 증권사의 값은 supplement_stock_master()를 직접 부를 때만 섞인다.
"""
import io
import re
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import requests
from loguru import logger

from finestock._version import __version__
from finestock.model.stock_master import SecurityType, StockIndustry, StockMaster
from .errors import FinestockAPIError, FinestockNetworkError

KOSPI, KOSDAQ = "KOSPI", "KOSDAQ"
_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{10}")


def now_kst():
    return datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")


def warn_items(provider, message, items):
    """값을 비워 둔 항목을 한 줄로 모아 알린다. 종목마다 찍으면 수천 줄이 된다."""
    items = list(items)
    if items:
        sample = ", ".join(str(item) for item in items[:5])
        logger.warning(f"[{provider}.get_stock_master] {message}: {len(items)}건 (예: {sample})")


def download_public(url):
    """인증 없는 공개 파일을 받는다. API 키가 실리지 않도록 API 공통 헤더를 쓰지 않는다."""
    try:
        response = requests.get(url, headers={"User-Agent": f"finestock/{__version__}"}, timeout=(5, 30))
    except requests.exceptions.RequestException as error:
        raise FinestockNetworkError(f"GET {url} failed: {error}") from error
    if response.status_code != 200 or not response.content:
        raise FinestockAPIError(f"GET {url} returned no usable file (status={response.status_code})",
                                status_code=response.status_code)
    return response.content


def lower_rows(rows, required, optional, provider, what):
    """응답 행의 필드 이름을 소문자로 맞춘다. 필수 필드가 비면 예외, 선택 필드가 모든 행에 없으면 경고."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise FinestockAPIError(f"{provider} {what} returned an invalid list")
    result = [{str(key).lower(): value for key, value in row.items()} for row in rows]
    for row in result:
        for key in required:
            if not text(row, key):
                raise FinestockAPIError(f"{provider} {what} has a row without {key}")
    absent = [key for key in optional if result and not any(key in row for row in result)]
    if absent:
        warn_items(provider, f"{what} 응답에 없는 필드라 해당 값을 비웁니다", absent)
    return result


def text(row, key):
    value = row.get(key)
    return "" if value is None else str(value).strip()


def valid_isin(value):
    return value if _ISIN.fullmatch(value or "") else None


def merge_records(records, provider):
    """같은 종목(ISIN, 없으면 시장+코드)을 한 행으로 합친다. 빈 값만 채우고, 종류가 서로 다르면 None으로 둔다."""
    merged, types_conflict = {}, []
    codes = {}
    for record in records:
        key = record.isin or (record.market, record.code)
        if codes.setdefault((record.market, record.code), key) != key:
            raise FinestockAPIError(f"{provider} stock master has conflicting rows for code {record.code}")
        old = merged.get(key)
        if old is None:
            merged[key] = record
            continue
        if old.code != record.code:
            raise FinestockAPIError(f"{provider} stock master maps {key} to both {old.code} and {record.code}")
        if old.security_type and record.security_type and old.security_type != record.security_type:
            types_conflict.append(record.code)
            merged[key] = replace(old, security_type=None, security_type_source=None)
        elif record.security_type and not old.security_type and record.code not in types_conflict:
            merged[key] = replace(old, security_type=record.security_type, market=old.market or record.market,
                                  security_type_raw=record.security_type_raw,
                                  security_type_source=record.security_type_source)
    warn_items(provider, "중복 행의 증권 종류가 서로 달라 미확인 처리", types_conflict)
    if not merged:
        raise FinestockAPIError(f"{provider} stock master is empty")
    return list(merged.values())


# --- 업종 사전·구성종목(LS, DB) -----------------------------------------------
# 사전에는 규모·대표지수·테마가 섞여 있어 산업 업종 이름만 고른다. 2026-12-23 KIS idxcode.mst와 키움 ka10099의
# 비공백 업종명에서 확인한 이름이며, 구분 기호(·,/ 등)는 증권사마다 달라 빼고 비교한다.
_COMMON_INDUSTRIES = {
    "음식료담배", "섬유의류", "종이목재", "화학", "제약", "비금속", "금속", "기계장비", "전기전자", "의료정밀기기",
    "운송장비부품", "유통", "건설", "운송창고", "통신", "금융", "일반서비스", "제조", "IT서비스", "오락문화",
}
INDUSTRY_NAMES = {
    KOSPI: frozenset(_COMMON_INDUSTRIES | {"전기가스", "증권", "보험", "부동산"}),
    KOSDAQ: frozenset(_COMMON_INDUSTRIES | {"출판매체복제", "기타제조"}),
}
# 구성종목이 상위·하위 업종에 함께 나오는 정상적인 겹침. 이 밖의 겹침은 모호한 것으로 본다.
_CHILDREN = {
    "제조": frozenset({"음식료담배", "섬유의류", "종이목재", "화학", "제약", "비금속", "금속", "기계장비", "전기전자",
                     "의료정밀기기", "운송장비부품", "출판매체복제", "기타제조"}),
    "금융": frozenset({"증권", "보험"}),
}


def industry_key(name):
    return re.sub(r"[\W_]+", "", name or "").upper()


def select_industry_codes(entries, codes, market, provider):
    """(코드, 이름) 사전에서 확인된 산업 업종 코드만 고른다. 하나도 없으면 사전 구조가 달라진 것이므로 예외."""
    names = {}
    for code, name in entries:
        if code in codes:
            names.setdefault(code, set()).add(name)
    if not names:
        raise FinestockAPIError(f"{provider} industry dictionary has no known {market} industry")
    warn_items(provider, f"{market} 업종 사전에서 찾지 못한 업종", sorted(set(codes) - set(names)))
    warn_items(provider, f"{market} 업종코드에 이름이 여러 개라 제외",
               sorted(code for code, found in names.items() if len(found) > 1))
    return [(code, next(iter(found))) for code, found in names.items() if len(found) == 1]


def select_industries(entries, market, provider):
    """(코드, 이름) 사전에서 산업 업종 이름만 고른다. 하나도 없으면 사전 구조가 달라진 것이므로 예외."""
    by_name = {}
    for code, name in entries:
        if industry_key(name) in INDUSTRY_NAMES[market]:
            by_name.setdefault(industry_key(name), {})[code] = name
    if not by_name:
        raise FinestockAPIError(f"{provider} industry dictionary has no known {market} industry")
    warn_items(provider, f"{market} 업종 사전에서 찾지 못한 업종", sorted(INDUSTRY_NAMES[market] - set(by_name)))
    warn_items(provider, f"{market} 업종 이름에 코드가 여러 개라 제외",
               sorted(key for key, codes in by_name.items() if len(codes) > 1))
    return [next(iter(codes.items())) for codes in by_name.values() if len(codes) == 1]


def children_by_name(industries):
    """[(코드, 이름)]에서 {상위 업종코드: 하위 업종코드 집합}을 만든다."""
    return {code: {child for child, label in industries if industry_key(label) in _CHILDREN[industry_key(name)]}
            for code, name in industries if industry_key(name) in _CHILDREN}


def attach_members(records, memberships, children, scheme, source, provider):
    """[(시장, 업종코드, 업종명, 구성종목 코드들)]을 마스터에 붙인다. 모호한 다중 소속은 비워 둔다.

    children은 {상위 업종코드: 하위 업종코드 집합}이다. 상위·하위에 함께 나오는 것만 정상적인 겹침으로 본다.
    """
    by_code = {}
    for market, code, name, members in memberships:
        for member in members:
            by_code.setdefault(member, []).append((market, code, name))
    result, ambiguous, mismatched = [], [], []
    for record in records:
        found = by_code.pop(record.code, [])
        if any(market != record.market for market, _, _ in found):
            mismatched.append(record.code)
        elif found:
            # 상위 업종이 먼저 오게 정렬한다.
            found.sort(key=lambda item: item[1] not in children)
            if len(found) == 1 or (len(found) == 2 and found[1][1] in children.get(found[0][1], ())):
                record = replace(record, industries=tuple(
                    StockIndustry(scheme, code, name, source=source) for _, code, name in found))
            else:
                ambiguous.append(record.code)
        result.append(record)
    warn_items(provider, "여러 업종에 속해 업종 미확인 처리", ambiguous)
    warn_items(provider, "업종과 종목의 시장이 달라 업종 미확인 처리", mismatched)
    warn_items(provider, "업종 구성종목이 종목마스터에 없음", by_code)
    return result


# --- KIS 공개 마스터 ------------------------------------------------------------
# 고정폭 바이트 레코드. 앞 61바이트는 단축코드 9 + 표준코드 12 + 한글명 40, 뒤는 시장별로 길이가 다르다.
# 위치는 koreainvestment/open-trading-api의 공식 파서 필드 폭을 더한 값이고 2026-12-23 배포본으로 대조했다.
KIS_SCHEME = "KIS_INDEX_INDUSTRY"
_KIS_LAYOUT = {  # 시장: (파일 이름, 후행부 길이, SPAC 위치, 우선주 위치, 업종 사전의 idx_div)
    KOSPI: ("kospi_code.mst", 227, 29, 158, "0"),
    KOSDAQ: ("kosdaq_code.mst", 221, 24, 153, "1"),
}
_KIS_HEAD = 61
_KIS_GROUPS = {
    "EF": SecurityType.ETF, "FE": SecurityType.ETF, "EN": SecurityType.ETN, "RT": SecurityType.REIT,
    # 투자회사, 선박투자, 인프라투융자, DR, ELW, 신주인수권증권/증서, 수익증권, 외국주권
    **{group: SecurityType.OTHER for group in ("MF", "SC", "IF", "DR", "EW", "SW", "SR", "BC", "FS")},
}


def _kis_lines(content, member, length):
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            data = archive.read(member)
    except (zipfile.BadZipFile, KeyError) as error:
        raise FinestockAPIError(f"KIS master {member} is not a readable ZIP: {error}") from error
    lines = [line.rstrip(b"\r") for line in data.split(b"\n") if line.strip()]
    if not lines or any(len(line) != length for line in lines):
        raise FinestockAPIError(f"KIS master {member} does not match the {length}-byte record layout")
    return lines


def _decode(value, what):
    try:
        return value.decode("cp949").strip()
    except UnicodeDecodeError as error:
        raise FinestockAPIError(f"{what} has undecodable text: {error}") from error


def parse_kis_industries(content):
    """idxcode.mst.zip -> {(idx_div, 코드): 이름}. 같은 키의 이름이 다르면 모호하므로 None."""
    result = {}
    for line in _kis_lines(content, "idxcode.mst", 45):
        key = (_decode(line[:1], "idxcode.mst"), _decode(line[1:5], "idxcode.mst"))
        name = _decode(line[5:], "idxcode.mst")
        result[key] = name if result.get(key, name) == name else None
    return result


def _kis_type(group, preferred, spac):
    if group == "ST":
        # SPAC도 우선주 구분이 0이라 SPAC을 먼저 본다.
        if spac == "Y":
            return SecurityType.SPAC
        if spac == "N":
            return {"0": SecurityType.COMMON, "1": SecurityType.PREFERRED, "2": SecurityType.PREFERRED}.get(preferred)
        return None
    return None if spac == "Y" else _KIS_GROUPS.get(group)


def parse_kis_master(content, market, provider, url, observed_at, industries=None):
    """KIS 시장별 마스터 ZIP을 읽는다. industries(parse_kis_industries 결과)를 주면 업종도 붙인다."""
    member, tail_size, spac_at, preferred_at, division = _KIS_LAYOUT[market]
    source = f"KIS:{member}"
    records, unnamed, untyped = [], set(), []
    for line in _kis_lines(content, member, _KIS_HEAD + tail_size):
        head, tail = line[:_KIS_HEAD], line[_KIS_HEAD:]
        code, isin, name = (_decode(head[a:b], member) for a, b in ((0, 9), (9, 21), (21, _KIS_HEAD)))
        group, preferred, spac = (_decode(tail[a:b], member) for a, b in (
            (0, 2), (preferred_at, preferred_at + 1), (spac_at, spac_at + 1)))
        if not code or not name or not re.fullmatch(r"[A-Z]{2}", group):
            raise FinestockAPIError(f"KIS master {member} has an invalid record (code={code!r}, group={group!r})")
        kind = _kis_type(group, preferred, spac)
        if kind is None:
            untyped.append(f"{code}({group}/{preferred}/{spac})")
        levels = []
        if industries is not None:
            for level, start in (("large", 3), ("medium", 7), ("small", 11)):
                value = _decode(tail[start:start + 4], member)
                if value and value != "0000":
                    label = industries.get((division, value))
                    if not label:
                        unnamed.add(value)
                    levels.append(StockIndustry(KIS_SCHEME, value, label or None, level, "KIS:idxcode.mst"))
        records.append(StockMaster(
            code, name, provider, source, observed_at, url, market, valid_isin(isin), kind,
            f"{group}/{preferred}/{spac}", source if kind else None, tuple(levels)))
    warn_items(provider, f"{market} 증권 종류를 확인하지 못함(그룹/우선주/SPAC)", untyped)
    warn_items(provider, f"{market} 업종 사전에 이름이 없는 코드", sorted(unnamed))
    return records


# --- NH 공개 마스터 -------------------------------------------------------------
NH_SCHEME = "NH_INDUSTRY"
_NH_FIELDS = ("sCode", "sMarket", "sKorName", "sUpCodeL", "sUpCodeM", "sUpCodeS", "gVenture")


def parse_nh_layout(content):
    """대응 헤더(.h)의 구조체에서 (레코드 길이, {필드: (시작, 끝)})를 읽는다. 개정돼도 위치를 따라간다."""
    try:
        header = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        header = _decode(content, "m_new_stock.h")
    record = re.search(r"@record\s+(\d+)", header)
    struct = re.search(r"typedef\s+struct\s*\{(.*?)\}\s*NEW_STOCK\s*;", header, re.S)
    offsets, position = {}, 0
    for name, size in re.findall(r"^\s*char\s+(\w+)\[(\d+)\]\s*;", struct.group(1) if struct else "", re.M):
        offsets[name] = (position, position + int(size))
        position += int(size)
    if not record or position != int(record.group(1)) or any(name not in offsets for name in _NH_FIELDS):
        raise FinestockAPIError("NH master header m_new_stock.h does not describe a usable record layout")
    return position, offsets


def _nh_type(market, venture):
    # gVenture는 시장별로 뜻이 다르다. 코스닥 값은 소속부라 종류가 아니고, 코스피 0(일반)은 우선주도 포함한다.
    if market == "A":
        return SecurityType.ETN if venture == "E" else None
    if market == "1":
        return {"8": SecurityType.ETF, "6": SecurityType.REIT, "5": SecurityType.OTHER, "9": SecurityType.OTHER,
                "A": SecurityType.OTHER}.get(venture)
    return None


def parse_nh_master(content, header, provider, url, observed_at, include_industry=True):
    size, offsets = parse_nh_layout(header)
    if not content or len(content) % size:
        raise FinestockAPIError(f"NH master size {len(content)} is not a multiple of the {size}-byte record")
    source = "NH:m_new_stock.mst"
    records, unknown_market = [], []
    for start in range(0, len(content), size):
        raw = content[start:start + size]
        if raw[-1:] != b"\n":
            raise FinestockAPIError("NH master record boundary is broken")
        field = {name: raw[offsets[name][0]:offsets[name][1]] for name in _NH_FIELDS}
        # 종목명 첫 바이트는 지수 편입 표시(* 코스피200, # 코스닥150, 그 외 공백)다.
        label = field["sKorName"][1:] if field["sKorName"][:1] in b" *#" else field["sKorName"]
        code, name, market, venture = (_decode(value, source) for value in (
            field["sCode"], label, field["sMarket"], field["gVenture"]))
        if not code or not name:
            raise FinestockAPIError("NH master has a record without a code or a name")
        listed = {"1": KOSPI, "4": KOSDAQ, "A": KOSPI}.get(market)
        if listed is None:
            unknown_market.append(f"{code}({market})")
        kind = _nh_type(market, venture)
        levels = []
        if include_industry:
            for level, key in (("large", "sUpCodeL"), ("medium", "sUpCodeM"), ("small", "sUpCodeS")):
                value = _decode(field[key], source)
                if value and value != "000000":
                    levels.append(StockIndustry(NH_SCHEME, value, None, level, source))
        records.append(StockMaster(code, name, provider, source, observed_at, url, listed, None, kind,
                                   f"{market}/{venture}", source if kind else None, tuple(levels)))
    warn_items(provider, "알 수 없는 시장 구분값", unknown_market)
    return records


# --- 명시적 보완 ----------------------------------------------------------------
def _match_key(record):
    # KIS의 ETN 단축코드에만 Q가 붙는다(Q500067 = 500067).
    code = record.code
    if record.security_type is SecurityType.ETN and re.fullmatch(r"Q[0-9A-Z]{6}", code):
        code = code[1:]
    return record.market, code


def supplement_stock_master(base, supplement, *, fields=("security_type",)):
    """base의 빈 값을 다른 증권사의 마스터로 보완한 새 목록을 돌려준다. 행을 늘리거나 기존 값을 바꾸지 않는다.

    ISIN으로 먼저 잇고, 한쪽에 ISIN이 없을 때만 시장+단축코드로 잇는다. 후보가 둘 이상이면 비워 둔다.
    fields에 "security_type"과 "industry"를 고른다. security_type은 None인 행만 채우고 security_type_source에
    보완한 원천을 남긴다. industry는 supplement의 체계를 industries 뒤에 덧붙이므로 stock.industry(scheme)로 고른다.
    """
    fields = {fields} if isinstance(fields, str) else set(fields)
    if not fields or fields - {"security_type", "industry"}:
        raise ValueError("fields must contain 'security_type' and/or 'industry'")
    by_isin, by_code = {}, {}
    for record in supplement:
        if record.isin:
            by_isin.setdefault(record.isin, []).append(record)
        if record.market:
            by_code.setdefault(_match_key(record), []).append(record)
    result, ambiguous, conflicts, unmatched = [], [], [], []
    for record in base:
        found = by_isin.get(record.isin, []) if record.isin else []
        if not found and record.market:
            found = [item for item in by_code.get(_match_key(record), []) if not (record.isin and item.isin)]
        if len(found) != 1:
            (ambiguous if found else unmatched).append(record.code)
            result.append(record)
            continue
        other, changes = found[0], {}
        if "security_type" in fields and other.security_type:
            if record.security_type is None:
                changes.update(security_type=other.security_type, security_type_raw=other.security_type_raw,
                               security_type_source=other.security_type_source)
            elif record.security_type != other.security_type:
                conflicts.append(record.code)
        if "industry" in fields:
            known = {item.scheme for item in record.industries}
            changes["industries"] = record.industries + tuple(
                item for item in other.industries if item.scheme not in known)
        result.append(replace(record, **changes))
    warn_items("supplement", "보완할 종목 후보가 여러 개라 그대로 둠", ambiguous)
    warn_items("supplement", "두 원천의 증권 종류가 달라 기존 값을 유지", conflicts)
    warn_items("supplement", "보완 원천에 없는 종목", unmatched)
    return result
