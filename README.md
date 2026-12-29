# finestock
Korean Stock OpenAPI Package (LS, KIS, Kiwoom, NH, DB증권)
Created by alshin

---

## Table of Contents
1. [설치](#설치)
2. [지원 브로커](#지원-브로커)
   - [증권사별 지원 기능](#증권사별-지원-기능)
   - [증권사별 미지원 기능](#증권사별-미지원-기능)
3. [환경변수 설정 (.env)](#환경변수-설정-env)
4. [아키텍처](#아키텍처)
5. [사용법](#사용법)
6. [테스트](#테스트)
7. [Release Notes](#release-notes)
8. [License](#license)

---

## 설치

PyPI에 배포된 버전을 쓰려면:

```bash
pip install finestock
```

저장소를 직접 클론해서 최신 소스로 개발/테스트하려면(editable install):

```bash
git clone https://github.com/shinalok/finestock.git
cd finestock
pip install -e .
```

런타임 의존성은 `websockets`, `requests`, `loguru`, `pycryptodome`(KIS 체결통보 복호화)입니다(`pyproject.toml` 참고).

---

## 지원 브로커

`APIProvider` enum(`finestock/api_factory.py`)으로 브로커를 선택하고, `mode`로 실전(`"live"`, 기본값) 또는 모의투자(`"virtual"`)를 지정합니다.

| Provider | 브로커 | 지원 환경 |
| --- | --- | --- |
| `APIProvider.LS` | LS증권 | 실전·모의 |
| `APIProvider.KIS` | 한국투자증권 | 실전·모의 |
| `APIProvider.KIWOOM` | 키움증권 | 실전·모의 |
| `APIProvider.NH` | NH투자증권(나무) | 실전·모의 |
| `APIProvider.DB` | DB증권(DB금융투자) | 실전·모의 |

```python
import finestock
from finestock import APIProvider

api = finestock.create_api(APIProvider.LS)
virtual_api = finestock.create_api(APIProvider.LS, mode="virtual")
```

기존 `APIProvider.LSV`, `KISV`, `KIWOOMV`, `NHV`, `DBV`도 호환을 위해 모의투자로 동작합니다. 새 코드에서는 증권사 Provider와 `mode`를 사용하세요.

가격 조회의 기본 기준은 **통합 시세(`UNIFIED`, KRX+NXT)** 입니다. 거래소를 지정하려면 `QuoteExchange`를 사용합니다. `KRX`, `NXT`, `UNIFIED`는 각각 한국거래소, 넥스트레이드, 통합 시세를 뜻하며 결과의 `Price.exchange`에서도 확인할 수 있습니다.

```python
from finestock import APIProvider, QuoteExchange, create_api

api = create_api(APIProvider.KIS)
unified_price = api.get_price("005930")                          # 기본: 통합
krx_price = api.get_price("005930", exchange=QuoteExchange.KRX)
nxt_price = api.get_price("005930", exchange=QuoteExchange.NXT)
```

`get_price`, `get_ohlcv`, `get_ohlcv_min`뿐만 아니라 실시간 시세 구독(`recv_price`, `recv_orderbook`)에서도 `exchange`를 지원합니다(KIS, 키움, NH, DB 지원. LS는 REST만 지원하며 실시간은 `NotImplementedError`). 기존 `exchgubun` 인자(분봉)는 호환성을 위해 유지하지만 `exchange`와 함께 쓸 수 없습니다.

```python
minute_prices = api.get_ohlcv_min("005930", todate="20261002", exchange=QuoteExchange.NXT)
```

증권사별 내부 코드는 LS `K`/`N`/`U`, KIS `J`/`NX`/`UN`, NH `KRX`/`NXT`/`UNT`, 키움은 종목코드 접미사(없음/`_NX`/`_AL`), DB는 `J`/`NJ`/`UJ`와 거래소별 종목코드 접두사(없음/`N-`/`U-`)입니다. DB의 통합(`UJ`) 일봉 종가는 KRX가 아닌 NXT 거래소 종가입니다(DB증권 공식 예제 주석).

#### 정규장 마감 기준 (`regular_close`)

`regular_close=True`를 주면 KRX 정규장 마감 기준으로 조회하며 `exchange`는 KRX로 고정됩니다. NXT·통합과 함께 지정하면 `ValueError`입니다. **증권사 API가 제공하는 경우에만** 동작하고, 그 밖에는 요청을 보내기 전에 `NotImplementedError`를 냅니다.

| 증권사 | `get_price` | `get_ohlcv` / `get_ohlcv_min` |
| --- | --- | --- |
| LS | 지원 — 응답의 KRX정규종가(`krx_mcls_price`)로 `price`/`close`를 채웁니다. 정규종가가 아직 없으면 `None` | 미지원 |
| 한국투자 (`KIS`, `KISV`) | 미지원 — 현재가·시가·고가·저가가 20:00까지의 기준이라 KRX로 조회해도 정규장 종가가 아닙니다 | `get_ohlcv` 지원(KRX 일봉이 정규장 기준), `get_ohlcv_min` 미지원 |
| NH (`NH`, `NHV`) | 지원 — 응답의 정규장 종가(`main_cls_prpr`)로 `price`/`close`를 채웁니다. 아직 없으면 `None` | 미지원 |
| 키움·DB | 미지원 | 미지원 |

KIS의 KRX 일봉은 정규장 기준이지만, LS는 `exchange=KRX`로 조회해도 일봉 종가가 20:00 마감 값입니다(2026-10-16 삼성전자: LS 217,000, KIS 일봉·`krx_mcls_price` 215,500). LS·NH에서 정규장 종가가 필요하면 `get_price(regular_close=True)`를 쓰세요(최근 값 하나만 제공). 키움·DB는 현재가 응답의 기준가(키움 `base_pric`, DB `Sdpr`)가 다음 거래일부터 전일 정규장 종가이지만 같은 날 값은 없어 미지원입니다. KIS는 다음 거래일부터 현재가 응답의 `stck_sdpr`(기준가)가 전일 정규장 종가입니다. LS `get_price(regular_close=True)`의 시가·고가·저가·거래량은 KRX 조회 값 그대로입니다.

```python
price = api.get_price("005930", regular_close=True)   # LS·NH 가능, 나머지는 NotImplementedError
daily = api.get_ohlcv("005930", "20261001", "20261016", regular_close=True)   # KIS만 가능
```

브로커마다 구현된 메서드 범위가 다릅니다. 아래 지원·미지원 기능 표와 각 클래스의 docstring(`finestock/{ls,kis,kiwoom,nh,db}/*.py`)을 참고하세요.

### 증권사별 지원 기능

현재 저장소 코드 기준(2026-12-23)으로 **실제 요청·응답 처리 또는 실시간 구독·수신 코드가 구현된 기능**을 정리했습니다. 실전·모의 서버 검증 완료를 의미하지 않으며, 같은 행의 모의투자 Provider도 서버 제공 범위에 따라 사용이 제한될 수 있습니다.

모든 증권사 계열에 인증(`oauth`, `set_oauth_info`, `set_access_token`), 주식 가격·일봉·분봉·호가 조회(`get_price`, `get_ohlcv`, `get_ohlcv_min`, `get_orderbook`), 잔고·보유종목 조회(`get_balance`, `get_holds`), 주문·취소(`do_order`, `do_order_cancel`)가 구현되어 있습니다. 추가 기능은 다음과 같습니다.

| 증권사 / Provider | 지수 조회 | 주문 정정 | 매수가능 조회 | 종목·지수 목록 | 실시간 수신 |
| --- | --- | --- | --- | --- | --- |
| LS (`LS`, `LSV`) | 일봉·분봉 | `do_order_modify` | `get_orderable` | `get_stock_list`, `get_index_list` | 가격·호가·지수, 계좌 주문·체결 이벤트(`recv_order_status`) |
| 한국투자 (`KIS`, `KISV`) | 일봉·분봉 | `do_order_modify` | `get_orderable` | `get_index_list` | 가격·지수·호가·계좌 통보 구독 (수신 범위는 아래 참고) |
| 키움 (`KIWOOM`, `KIWOOMV`) | 일봉·분봉 | `do_order_modify` | — | `get_stock_list`, `get_index_list` | 가격·호가·지수, 계좌 주문·체결 이벤트(`recv_order_status`) |
| NH (`NH`, `NHV`) | — | `do_order_modify` | — | — | 가격·호가, 계좌 체결 이벤트(`recv_order_status`) |
| DB (`DB`, `DBV`) | 일봉·분봉 | `do_order_modify` | — | `get_index_list` | 가격·호가·지수, 계좌 체결 이벤트(`recv_order_status`) |

여러 종목의 현재가는 KIS·LS·키움·DB에서 `get_prices(["005930", "000660"])`로 한 번에 조회합니다. 1회 최대 건수(KIS·키움 30, LS·DB 50)에 맞춰 자동으로 나눠 호출하고, 증권사가 시세를 주지 않은 종목은 결과에서 빼고 경고 로그에 남깁니다. DB는 거래량·거래대금이 `None`입니다.

종목별 투자자 순매수 `get_investor("005930", "20261201", "20261222")`는 모든 증권사에서 지원합니다. 금액은 원, 수량은 주 단위이며, NH는 수량만 제공해 금액이 `None`입니다. LS·키움·NH는 시작일을 생략하면 최근 약 30거래일을 조회하고, NH는 최근 999거래일까지만 조회됩니다.

지수·업종별 투자자 순매수 `get_index_investor`는 KIS·LS·키움·DB에서 지원합니다. 금액은 원, 수량은 주 단위로 통일했습니다. 원본 정밀도는 금액이 KIS·DB 백만원, LS·키움 억원이고 수량은 모두 천주입니다. 두 조회 모두 외국인은 KIS·LS·키움이 등록·미등록 합계, DB·NH가 등록 외국인 기준이라 조금 다릅니다. 키움은 하루씩 조회하므로 한 번에 31일까지입니다.

지수 일봉·분봉은 각각 `get_index`·`get_index_min`, 실시간 가격·호가·지수는 각각 `recv_price`·`recv_orderbook`·`recv_index`에 대응합니다. 표의 `—`는 미구현이며, 자세한 호출 결과는 아래 미지원 기능 표를 참고하세요.

국내주식 `recv_price`로 수신하는 `Price.volume`은 건별 체결량의 절댓값, `Price.volume_amt`는 누적 거래대금, `Price.acc_volume`은 당일 누적 거래량(주)입니다. 값이 비었거나 정수로 변환되지 않으면 해당 필드는 `None`입니다. 일봉·분봉 조회의 `Price.volume`은 해당 봉의 거래량이며, `Price.volume_amt`는 기존 조회 규격의 거래대금입니다.

주식 분봉은 모든 계열에서 별도 시각 입력 없이 호출할 수 있지만 반환 범위는 다릅니다. KIS는 지정 날짜를 자동 연속조회하여 중복 제거·시간순 정렬하고, LS는 서버의 연속조회 정보를 따라 추가 조회합니다. NH·키움·DB는 현재 한 요청의 결과를 반환하므로 하루치 전체 수집이나 해당 날짜만의 반환을 공통으로 보장하지 않습니다.


### 종목마스터 (`get_stock_master`)

모든 증권사에서 코스피·코스닥 종목을 `StockMaster` 목록으로 조회합니다. 원천이 제공하지 않거나 확인할 수 없는 값은 `None`이며 다른 증권사의 값으로 채우지 않습니다. 기존 `get_stock_list`의 반환 형식은 그대로입니다.

| 증권사 | 인증 | ISIN | 확인되는 증권 종류 | 업종 (`industry_scheme`) |
| --- | --- | --- | --- | --- |
| KIS | 불필요(공개 파일) | 제공 | 보통주·우선주·ETF·ETN·스팩·리츠·기타 | 대·중분류 코드와 이름 (`KIS_INDEX_INDUSTRY`) |
| NH | 불필요(공개 파일) | — | ETF·ETN·리츠·기타 | 대·중분류 코드만 (`NH_INDUSTRY`) |
| 키움 | 필요 | — | ETF·ETN·리츠, 표시된 스팩 | 코드와 이름 (`KIWOOM_INDUSTRY`) |
| LS | 필요 | 제공 | ETF·ETN·스팩·리츠·기타 | 코드와 이름 (`LS_INDUSTRY`) |
| DB | 필요 | 제공 | ETF·ETN | 코드와 이름 (`DB_INDUSTRY`) |

```python
import finestock
from finestock import APIProvider, SecurityType

kis = finestock.create_api(APIProvider.KIS)      # 공개 파일이라 토큰이 필요 없음
stocks = kis.get_stock_master()
common = [s for s in stocks if s.security_type is SecurityType.COMMON]
print(common[0].market, common[0].code, common[0].industry_code, common[0].industry_name)

# 다른 증권사의 빈 증권 종류를 KIS 값으로 보완 (직접 호출할 때만 섞임)
nh = finestock.create_api(APIProvider.NH)
merged = finestock.supplement_stock_master(nh.get_stock_master(), stocks)
```

- LS·DB의 업종은 업종마다 조회하므로 오래 걸립니다(LS는 초당 1건이며, 호출 초과 응답을 받으면 간격을 늘려 재시도합니다). 필요 없으면 `include_industry=False`를 사용하세요.
- 업종 코드는 증권사마다 다릅니다. `industry_scheme`이 같은 것끼리 비교하고, `industry_level`이 있으면 함께 확인하세요.
- 중간에 실패하면 부분 목록 대신 예외를 냅니다. 값을 비운 항목은 경고 로그에 건수와 예시가 남습니다.

### 증권사별 미지원 기능

현재 저장소 코드 기준(2026-12-23)으로, **미지원은 finestock에서 미구현·미연동된 기능**을 뜻합니다. 증권사 API 자체의 제공 여부를 뜻하지 않으며, 표에 없는 기능도 실전·모의 서버 검증이 완료되었다는 의미는 아닙니다. 같은 행의 Provider는 아래 미지원 메서드를 공유합니다.

| 증권사 / Provider | 미지원 기능 및 메서드 | 현재 호출 결과 |
| --- | --- | --- |
| 한국투자 (`KIS`, `KISV`) | 종목 목록 `get_stock_list` (`get_stock_master` 사용) | `NotImplementedError` |
| LS (`LS`, `LSV`) | 코스닥150 투자자 `get_index_investor("KOSDAQ150")` | `NotImplementedError` |
| 키움 (`KIWOOM`, `KIWOOMV`) | 코스피200·코스닥150 투자자 `get_index_investor` | `NotImplementedError` |
| NH (`NH`, `NHV`) | 지수 투자자 순매수 `get_index_investor`<br>멀티 현재가 `get_prices`<br>지수 일봉·분봉 `get_index`, `get_index_min`<br>종목·지수 목록 `get_stock_list`, `get_index_list`<br>실시간 지수 구독 `recv_index` | `NotImplementedError` |
| NH 모의 (`NHV`) | 위 항목에 더해 모든 시세·분봉·일봉·호가·투자자 조회, 실시간 시세. NH 모의 서버가 제공하지 않으므로 시세는 `NH`로 받습니다 | `NotImplementedError` |
| DB (`DB`, `DBV`) | 종목 목록 `get_stock_list` (`get_stock_master` 사용) | `NotImplementedError` |

호출하기 전에 `supports()`로 확인할 수 있습니다. 메서드 단위로만 알려주며, 특정 지수코드나 `regular_close` 같은 인자의 지원 여부는 각 메서드 설명을 봅니다.

```python
if api.supports("get_index"):
    prices = api.get_index("KOSPI", "20261201", "20261222")
```

### 실시간 구독 승인 확인

`recv_price()`는 구독을 보내기만 합니다. 서버가 승인했는지 알아야 하면 `subscribe_price()`를 씁니다.

```python
await api.connect()
receiver = asyncio.create_task(api.run(auto_reconnect=True))

for code in ("005930", "000660"):
    result = await api.subscribe_price(code, timeout=8)
    if not result.ok:
        print(code, result.status, result.broker_code)  # rejected / timeout / disconnected
```

- 소켓 하나에 종목을 계속 더할 수 있습니다. 시세를 받는 중에 불러도 앞 종목은 끊기지 않습니다. 지수는 `subscribe_index()`입니다.
- 승인된 종목만 재접속 때 복원하고, 종목마다 다시 승인을 확인해 `SUBSCRIBED`·`SUBSCRIBE_ERROR` 이벤트로 알립니다.
- **승인이 시세를 보장하지는 않습니다.** KIS·NH·키움과 DB 모의는 없는 종목코드도 승인합니다.
- `result.reconnect_required`가 `True`면 응답을 놓쳐 그 연결로는 더 확인할 수 없습니다. 다시 접속하세요(LS·DB·키움).
- 키움은 같은 앱키로 두 번째 연결을 맺으면 먼저 맺은 연결이 끊깁니다.

### 호출 제한

증권사의 초당 호출 제한은 finestock이 지킵니다. 호출하는 쪽에서 `sleep`을 넣을 필요가 없습니다.

- 같은 앱키로 만든 객체들은 한 줄에 섭니다. 실전과 모의는 따로 셉니다. **한 프로세스 안에서만** 합산하므로, 같은 앱키를 여러 프로그램이 함께 쓰면 한도를 넘을 수 있습니다.
- 주문·정정·취소는 밀린 조회보다 먼저 나갑니다. 주문 한 건이 기다리는 시간은 KIS 실전 최대 약 0.35초, KIS 모의 약 1.15초, NH 모의 약 1.05초입니다. 나머지는 주문 한도나 앱 전체 한도(NH 5건, DB 20건)를 넘길 때만 약 1초 안에서 기다립니다. 주문 여러 건을 한꺼번에 보내면 그만큼 더해집니다.
- 한도 초과로 거부된 조회는 쉬었다가 다시 보냅니다. **거부된 주문은 다시 보내지 않습니다.** 접수되지 않았다고 보장하는 증권사가 없기 때문입니다.
- 여러 스레드에서 동시에 쓸 때는 스레드마다 객체를 따로 만드는 것을 권합니다. 응답 상태와 다음 페이지 정보는 스레드별로 보관하지만, 토큰·계좌 설정과 받아 둔 종목·지수 자료는 객체 하나에 있습니다. 호출하는 동안 토큰이나 계좌를 바꾸지 마세요.

조회가 느릴 때 서버 때문인지 finestock의 대기 때문인지는 `call_stats`로 봅니다. 누적값이므로 호출 전후의 값을 뺍니다.

```python
before = api.call_stats
api.get_order_history("20261224", "20261224")
used = api.call_stats - before
# used.requests         보낸 요청 수(재시도 포함)
# used.request_seconds  서버 응답을 기다린 시간(초)
# used.pace_seconds     호출 한도를 지키려고 기다린 시간(초)
# used.retries, used.retry_seconds  한도 초과로 다시 보낸 횟수와 그 전에 쉰 시간(초)
```

실시간(웹소켓)과 종목마스터 파일 내려받기의 대기는 세지 않습니다.

관련 대체 경로와 구현 제한:

- **계좌 주문·체결통보:** 모든 증권사에서 `await api.recv_order_status()`로 구독하고 `await api.recv_order_status(status=False)`로 해제합니다. KIS는 `code`에 HTS ID를 전달하거나 미리 `api.hts_id`를 설정합니다. 수신한 이벤트는 `Trade`로 데이터 큐에 들어갑니다.
- **호환 별칭:** `recv_trade(code, status=True)`는 `recv_order_status`와 동일하게 동작합니다. 키움의 종목 체결 시세는 `recv_price(code)`로 구독합니다.
- **한국투자 분봉:** `KIS.get_ohlcv_min()`은 주식일별분봉조회로 구현했습니다. `KISV`도 같은 구현을 상속하지만 모의 서버의 해당 API 지원 여부는 검증되지 않았습니다. 아래 사용 예제는 `KIS` 기준입니다.
- **NH:** 지수 조회를 지원하지 않습니다(`NotImplementedError`).
- **주문가능금액:** 모든 증권사의 `get_balance()`가 `Account.cash_orderable`(원)을 채웁니다. 모두 미수 없이 주문할 수 있는 금액이며 키움·NH·DB는 증거금률 100% 기준, LS는 미수불가주문가능금액, KIS는 미수 없는 매수가능금액입니다. KIS·DB는 조회를 한 번 더 하며, 그 조회만 실패하면 경고를 남기고 `None`을 줍니다. `None`은 0원이 아니라 값을 모른다는 뜻입니다.
- **전체자산:** `get_total_asset()`은 모든 증권사와 모의투자에서 `TotalAsset`(`total` 총자산, `net` 순자산, `scope`, `source`)을 줍니다. 단위는 원입니다. 증권사마다 포함하는 자산이 달라 `scope`를 확인하고 비교하세요. `"ALL"`(KIS 실전, NH)은 외화 등 국내주식 밖의 자산까지 합산한 값이고, `"DOMESTIC_STOCK"`(KIS 모의, LS, 키움, DB)은 국내주식 계좌 기준입니다. 키움·DB는 순자산을 주지 않아 `net`이 `None`입니다. KIS 실전도 순자산이 0으로 오면 경고를 남기고 `None`을 줍니다. `None`은 0원이 아니라 값을 모른다는 뜻입니다.
- **LS·DB 당일 실현손익:** `get_realized_pnl()`에 당일 매매가 늦게 반영됩니다(2026-12-24 실계좌: 18:30에도 0건). 기간에 오늘이 있는데 오늘 행이 없으면 경고 로그를 남깁니다. 빈 목록을 손익 0원으로 보지 마세요.
- **NH 실현손익:** `get_realized_pnl()`의 `pnl`은 수수료·세금을 뺀 값이고 `fee`는 둘의 합, `tax`는 `None`입니다. NH가 수수료율을 가정해 계산하므로 실제와 차이가 날 수 있습니다.
- **결제 기준 매매내역:** `get_trade_history("20261201", "20261229")`는 수수료·세금이 있는 매매내역을 **결제일 기준**으로 줍니다. NH·LS·DB와 KIS·키움 실전에서 됩니다. 매매는 2거래일 뒤에 나오므로 최근 매매는 `get_order_history()`로 확인하세요. `fee`와 `tax`는 여러 행의 비용이 한 행에만 적힐 수 있어 체결일·종목·매매구분별로 더해야 합니다. `trade_date`(체결일)는 키움이 원본이고 NH·LS·DB는 일봉이 있는 거래일로 계산한 값입니다(`trade_date_estimated=True`). KIS는 거래 원장이 없어 한 행이 체결일·종목·매매구분별 합계이고, 체결일이 원본, 결제일이 계산값입니다.
- **NH 통합 종가:** NH의 통합(`UNIFIED`) 일봉 종가는 다른 증권사와 다른 날이 있습니다. KRX와 NXT가 모두 20:00까지 거래된 날, NH는 대체로 KRX의 마지막 값을 주기 때문입니다. `exchange=QuoteExchange.KRX`나 `NXT`를 지정하면 LS·키움·DB와 같습니다.
- **DB:** 지수 일봉·분봉은 차트 조회의 시장 구분값 `U`를 사용하는 구현이 있습니다. 계좌 체결통보 해제는 실서버에서 검증되지 않았습니다.

메서드가 존재하거나 `isinstance(api, RealtimeProvider)` 등이 참이어도 개별 기능의 구현을 보장하지 않습니다. 호출 전에 `supports()`나 위 표로 확인하세요.

---

### 한국투자 지수 분봉 조회

인증을 설정한 KIS 인스턴스에서 다음과 같이 호출합니다.

```python
prices = api.get_index_min("0001")  # 코스피 1분봉, Price 목록
prices = api.get_index_min("0001", interval=600, include_past=False)  # 당일 10분봉
prices = api.get_index_min("KOSPI", todate="20261223", interval=300)  # 하루치 5분봉
```

KIS 서버는 최근 102행만 주고 이어받기가 되지 않습니다. 날짜를 지정했는데 그날의 앞부분이 빠지면 `FinestockIncompleteHistoryError`를 냅니다. 당일 1분봉 전체는 같은 객체로 10:40 전에 처음 부르고 그 뒤 100분 안에 한 번씩 부르면 앞서 받은 봉을 이어 붙여 얻습니다. 그렇게 할 수 없으면 당일은 `interval=300` 이상으로 받고, 전일은 장중에 `interval=600` 이상으로 받거나 LS·DB·키움을 쓰세요. 일부만 필요하면 `allow_partial=True`를 줍니다.

`interval`은 초 단위이며 기본값은 60입니다. `include_past=True`는 과거 데이터를
포함하고, `exclude_after_hours=True`는 장마감·시간외를 제외합니다.
`todate`는 한 번의 API 응답에서 해당 날짜만 선택합니다. 임의 과거 날짜 지정 조회와
커서 연속조회는 지원하지 않습니다. 응답 범위보다 오래된 날짜는 `FinestockIncompleteHistoryError`,
휴장일은 빈 목록입니다.
`Price.time`은 체결 시간, `volume`은 체결 거래량, `volume_amt`는 응답의 누적 거래대금입니다.
실전 서버에서 확인했고(2026-12-24), 모의 서버는 이 조회를 제공하지 않습니다.

요청·응답 필드는 [한국투자증권 공식 샘플](https://github.com/koreainvestment/open-trading-api/tree/main/examples_llm/domestic_stock/inquire_time_indexchartprice)을 참고했습니다.

## 환경변수 설정 (.env)

브로커 앱키/시크릿/계좌번호/액세스 토큰은 코드에 직접 하드코딩하지 말고 환경변수로 주입합니다. 저장소 루트의 `.env.example`을 복사해 `.env`로 만들고 실제 값을 채워 넣으세요.

```bash
cp .env.example .env
```

`.env` 파일 내용:

```
APP_KEY=YOUR_APP_KEY
APP_SECRET=YOUR_APP_SECRET
ACCOUNT_NUM=YOUR_ACCOUNT_NUM
ACCOUNT_NUM_SUB=01
ACCESS_TOKEN=
```

`.env`는 `.gitignore`에 의해 커밋되지 않습니다(`.env.example`만 커밋 대상).

> ⚠️ 실제 앱키/시크릿을 스크립트에 직접 문자열로 적어두고 커밋하지 마세요. 한 번이라도 원격 저장소(특히 public)에 올라간 값은 즉시 노출된 것으로 간주하고 발급처(브로커 개발자센터)에서 폐기 후 재발급받아야 합니다.

### 값 로드 방법

**1) python-dotenv로 자동 로드 (권장)**

```bash
pip install python-dotenv
```

스크립트 최상단에서 아래처럼 호출하면 `.env` 값이 `os.environ`에 채워집니다(설치돼 있지 않으면 `ImportError`를 잡아 조용히 건너뛰도록 작성하는 게 일반적입니다).

```python
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import os
app_key = os.environ.get("APP_KEY")
app_secret = os.environ.get("APP_SECRET")
```

**2) 셸에서 직접 환경변수 설정**

```powershell
# PowerShell
$env:APP_KEY = "YOUR_APP_KEY"
$env:APP_SECRET = "YOUR_APP_SECRET"
```

```bash
# bash
export APP_KEY="YOUR_APP_KEY"
export APP_SECRET="YOUR_APP_SECRET"
```

---

## 아키텍처

`finestock`은 **파사드 패턴(Facade Pattern)**과 **인터페이스 분리 원칙(ISP)**을 결합하여 설계되었습니다.

### 1. 통합된 상태 관리 (Facade)
`create_api`로 생성되는 객체는 인증, 시세, 주문, 잔고, 실시간 등 모든 기능을 통합하여 관리합니다. 이를 통해 로그인 세션이나 소켓 연결 상태를 여러 모듈이 공유할 수 있어 사용이 편리합니다.

### 2. 인터페이스를 통한 명확한 사용 (ISP)
하나의 거대한 객체이지만, **타입 힌팅(Type Hinting)**을 통해 필요한 기능만 노출하여 안전하게 사용할 수 있습니다. `finestock/comm/api_interface.py`에 정의된 세그먼트:

- `AuthenticationProvider`: 로그인 및 토큰 관리(`oauth`, `set_oauth_info`, `set_access_token`)
- `MarketDataProvider`: 시세/OHLCV/지수/호가 조회(`get_price`, `get_ohlcv`, `get_ohlcv_min`, `get_index`, `get_orderbook`, ...)
- `TradingProvider`: 주문 실행/취소(`do_order`, `do_order_cancel`)
- `RealtimeProvider`: WebSocket 실시간 구독(`set_data_queue`, `recv_price`, `recv_orderbook`, ...)
- `AccountProvider`: 계좌 잔고/보유종목/전체자산 조회(`get_balance`, `get_holds`, `get_total_asset`)
- `InfoProvider`: 종목/지수 마스터 목록(`get_stock_list`, `get_index_list`, `get_stock_master`)

이 인터페이스들의 합집합(`BaseProvider`)을 모든 브로커 클래스가 구현합니다. 타입 힌팅은 IDE 자동완성을 좁히기 위한 것일 뿐, 런타임 제약은 없습니다.

### 3. 데이터 모델 (`finestock/model/`)
브로커가 반환하는 원시 JSON/TR 응답은 파싱되어 공통 `@dataclass(frozen=True)` 타입(`Price`, `OrderBook`, `Hold`, `Account`, `Order`, `Trade`, `Stock`, `Index`)으로 통일됩니다.

---

## 사용법

### 1. 기본 사용 (Factory & Interface)

```python
import finestock
from finestock import APIProvider
from finestock.comm.api_interface import AuthenticationProvider, MarketDataProvider

# 1. API 객체 생성 (통합 객체)
api = finestock.create_api(APIProvider.LS)

# 2. 인증 (AuthenticationProvider 인터페이스 활용)
if isinstance(api, AuthenticationProvider):
    api.set_oauth_info("YOUR_APP_KEY", "YOUR_APP_SECRET")
    # api.oauth() # 로그인 필요 시 호출

# 3. 데이터 조회 (MarketDataProvider 인터페이스 활용)
if isinstance(api, MarketDataProvider):
    # IDE에서 get_ohlcv 등 시세 관련 메서드만 자동완성됨
    ohlcvs = api.get_ohlcv("005930", frdate="20260101", todate="20260110")
    print(ohlcvs)
```

### 2. 계좌 조회 (AccountProvider)

```python
from finestock.comm.api_interface import AccountProvider

if isinstance(api, AccountProvider):
    account = api.get_balance()
    if account:
        print(account.deposit, len(account.hold))
```

### 3. 실시간 데이터 (Queue Injection)

```python
import queue
from finestock.comm.api_interface import RealtimeProvider

if isinstance(api, RealtimeProvider):
    # 1. 데이터를 받을 큐 생성
    q = queue.Queue()

    # 2. 큐 주입
    api.set_data_queue(q)

    # 3. 데이터 수신 (asyncio 이벤트 루프에서 api.connect()/api.run() 실행 필요)
    #    recv_price / recv_orderbook / recv_order_status 등으로 구독한 뒤
    #    q.get()으로 파싱된 finestock.Price / OrderBook / Trade 객체를 받는다.
```

### 4. 타입 힌팅 활용 (Type Hinting)

IDE에서 각 인터페이스별 메서드만 자동완성되도록 하려면 변수에 타입을 명시할 수 있습니다.

```python
from finestock.comm.api_interface import MarketDataProvider

# api 변수는 모든 기능을 가지고 있지만...
full_api = finestock.create_api(APIProvider.LS)

# MarketDataProvider로 타입을 명시하면 시세 관련 메서드만 자동완성에 노출됩니다.
market_api: MarketDataProvider = full_api

# market_api. (여기서 get_ohlcv 등만 보임)
ohlcvs = market_api.get_ohlcv("005930", frdate="20260101", todate="20260110")
```

---

### 5. 한국투자증권 주식 분봉 조회

인증을 마친 `APIProvider.KIS` 객체에서 날짜만 지정하면 내부에서 연속조회하여 하루치 분봉을 반환합니다.

```python
# api = finestock.create_api(APIProvider.KIS)
# set_oauth_info / oauth 또는 set_access_token으로 실전 인증을 완료한 뒤 호출
prices = api.get_ohlcv_min("005930", todate="20260925")
for price in prices:
    print(price.workday, price.time, price.open, price.high, price.low,
          price.close, price.volume, price.volume_amt)
```

[주식일별분봉조회 공식 문서](https://apiportal.koreainvestment.com/apiservice-apiservice?/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice)와 [한국투자증권 공식 예제](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/inquire_time_dailychartprice/inquire_time_dailychartprice.py)를 기준으로 `FHKST03010230`을 사용합니다. 서버의 요청당 최대 120건 제한에 맞춰 내부에서 조회 시각을 이동하며 해당 날짜의 분봉을 모읍니다. 오늘은 현재까지 서버에서 제공하는 분봉을 반환합니다. 과거 데이터는 서버 보관 범위(공식 예제 기준 최대 1년)에 한정됩니다.

| 인자 | 한국투자 분봉에서의 의미 |
| --- | --- |
| `todate` | 조회 날짜 `YYYYMMDD`. 생략하면 호출 시점의 한국 날짜 |
| `cts_time` | 생략하면 하루 전체 조회. 지정하면 해당 시각(`HHMMSS`)까지 조회 |
| `cts_date` | 지정하면 `todate` 대신 사용할 조회 날짜 |
| `exchgubun` | `K` 또는 `J`: KRX(기본), `NX`: NXT, `UN`: 통합 |
| `pw_data_incu_yn` | 과거 데이터 포함 여부. `N`(기본) 또는 `Y` |
| `fake_tick_incu_yn` | 허봉 포함 여부. 기본 빈 문자열, `Y` 또는 `N` 지정 가능 |
| `tr_cont_key` | 이 API에서는 사용하지 않음. 값을 전달하면 `ValueError` |

결과는 해당 날짜만 남기고 날짜·시각 중복을 제거한 시간 오름차순 `Price` 목록입니다. `workday`·`time`은 각 행의 영업일·체결 시각, `price`·`close`는 현재가, `volume`은 체결 거래량입니다. **`volume_amt`는 API의 누적 거래 대금(`acml_tr_pbmn`)이며 해당 1분만의 거래 대금이 아닙니다.**

빈 응답이나 이전 날짜에 도달하면 연속조회를 종료합니다. 첫 요청의 업무 거절이나 빈 결과는 `[]`, 잘못된 인자는 `ValueError`로 처리합니다. 중간 요청의 업무 거절·반복 응답·잘못된 성공 응답은 `FinestockAPIError`를 발생시켜 불완전한 하루치를 정상 결과로 반환하지 않습니다. 통신 오류는 공통 예외를 그대로 전달합니다. 테스트는 합성 응답 기반이며 실제 서버 호출은 검증하지 않았습니다.

### LS 주문 정정

인증된 LS 객체에서 기존 미체결 주문의 번호와 새 가격·수량을 전달합니다.

```python
# 실제 정정 주문을 전송합니다. order_num은 기존 주문의 주문번호입니다.
modified = api.do_order_modify(order_num, "005930", price=70000, qty=2)
if modified is not None:
    print(modified.order_num, modified.price, modified.qty)
```

- `CSPAT00701`을 사용하며 `price=0`은 시장가, 그 외는 지정가입니다. 주문조건은 없음(`0`)으로 전송합니다.
- `LSV`는 6자리 숫자 주식코드에 `A`를 붙입니다. 이미 지정한 `A`·`J`·`Q` 접두사는 유지합니다.
- 반환되는 `order_num`은 원주문번호가 아닌 응답의 정정 주문번호(`OrdNo`)입니다. 매수·매도 구분은 응답의 `BnsTpCode`를 사용합니다.
- LS 공식 명세에는 성공 코드 목록이 없어 HTTP 200의 양수 `OrdNo`를 접수 근거로 사용합니다. HTTP 거절 또는 주문번호가 없는 거절 응답은 `None`, 잘못된 접수 응답은 `FinestockAPIError`입니다. `Order` 반환은 체결 완료를 의미하지 않습니다.
- 통신 오류와 비정상 응답은 자동 재전송하지 않습니다. 명세 기반 합성 응답으로 테스트했으며 실제 정정 주문은 전송하지 않았습니다.

### KIS 주식 주문 및 KRX 애프터마켓 지원

KIS(`APIProvider.KIS`)의 `do_order`는 정규장 주문 및 KRX 애프터마켓(16:00~20:00) 전용 호가 유형을 지원합니다:
- `order_type="limit"`: 정규장 지정가 (`ORD_DVSN="00"`, `price > 0` 필수)
- `order_type="market"`: 정규장 시장가 (`ORD_DVSN="01"`, 단가 `"0"`)
- `order_type="after_limit"`: KRX 애프터마켓 지정가 (`ORD_DVSN="41"`, `price > 0` 필수)
- `order_type="after_best"`: KRX 애프터마켓 최유리지정가 (`ORD_DVSN="44"`, 단가 `"0"`)
- `order_type="after_first"`: KRX 애프터마켓 최우선지정가 (`ORD_DVSN="47"`, 단가 `"0"`)
- `order_type=None` (기본값): 기존 호환 동작 (`price == 0`이면 시장가, 아니면 지정가)

애프터마켓 시간대에는 정규장 주문구분(`"00"`)이 거절(`APBK3061`)되므로 `after_*` 유형을 지정해야 합니다. `do_order_cancel`, `do_order_modify`, `get_orderable`에서도 `order_type="after_limit"` 등을 지정할 수 있습니다. 단, ETF·ETN은 애프터마켓 거래 대상이 아닙니다. 모의투자(`KisV`)는 애프터마켓 세션을 지원하지 않을 수 있습니다.

### 표준 오류 응답 (ErrorResponse)

증권사마다 오류 필드와 코드가 달라 호출부가 증권사별로 분기하지 않도록, 공통 오류 코드·메시지와 증권사 원본 정보를 하나의 객체로 돌려줍니다. 기존 `oauth()` 반환값은 그대로이며, `request_token()`이 표준 형식으로 감싸 줍니다.

```python
result = api.request_token()          # 예외도 던지지 않고 TokenResult로 반환
if result.ok:
    token = result.token
else:
    error = result.error              # ErrorResponse
    print(error.code)                 # ErrorCode.RATE_LIMITED  (공통 오류 코드)
    print(error.message)              # 공통 메시지
    print(error.broker_code)          # 증권사 오류 코드 (예: EGW00133)
    print(error.broker_message)       # 증권사 오류 메시지
    print(error.http_status)          # HTTP 상태 코드
    print(error.to_dict())            # 원본 응답(raw, 민감 값 마스킹) 포함
```

| 공통 코드 | 의미 |
| --- | --- |
| `AUTH_FAILED` | 앱 키/시크릿 오류 등 인증 실패 |
| `TOKEN_INVALID` / `TOKEN_EXPIRED` | 접근 토큰이 유효하지 않음 / 만료 |
| `RATE_LIMITED` | 호출 횟수 제한 초과 |
| `INVALID_REQUEST` | 잘못된 요청 값 |
| `INSUFFICIENT_FUNDS` | 주문가능금액 부족 |
| `INSUFFICIENT_QUANTITY` | 주문가능수량 초과(보유·미체결 수량 부족) |
| `NOT_PERMITTED` | 계좌·종목 권한 없음(파생ETF 미신청 등) |
| `NETWORK_ERROR` | 연결 실패, 타임아웃 |
| `SERVER_ERROR` | 증권사 서버 오류 (5xx, JSON이 아닌 응답) |
| `UNKNOWN` | 분류하지 못한 오류 (증권사 원본 정보는 그대로 담김) |

분류는 알려진 증권사 오류 코드 → 오류 메시지 키워드 → HTTP 상태 순으로 하며, 현재 코드 표(`finestock/comm/error_response.py`의 `BROKER_ERROR_CODES`)에는 KIS의 확인된 코드만 있습니다. 다른 증권사는 메시지 키워드와 HTTP 상태로 분류하므로 실제 응답으로 확인하는 대로 표에 추가하세요.

## 호출 계약 변경 (개발 버전)

- 키움/키움V 주문·취소는 성공 시 `Order`, HTTP/업무 거절 시 `None`을 반환합니다. 기존 `result['ord_no']`는 `result.order_num`으로 변경하고 `None`을 먼저 확인하세요. 성공 판정은 `return_code`를 사용합니다.
- 비-JSON 응답이나 성공 응답의 주문번호 누락은 `FinestockAPIError`입니다. 접수 여부가 불명확한 오류를 자동 재주문으로 처리하지 마세요.
- `Order`는 접수 결과이며 체결 완료를 뜻하지 않습니다. 키움 취소 결과의 `qty`는 요청 수량입니다(`0`은 잔량 전부 요청). 실제 취소·체결 수량을 확인한 값은 아닙니다. 제공되지 않는 이름·시간은 빈 문자열·`None`입니다.
- LS `get_stock_list(mrkt_tp='0')`는 시장 인자를 받습니다(LS 기준 0 전체, 1 코스피, 2 코스닥). 시장 코드 의미는 증권사마다 다릅니다. LS 종목·지수 목록은 원본 dict 목록을 유지합니다. 단, `get_index_list()`의 업종명(`hname`)은 글자 사이의 자리 맞춤 공백을 제거합니다(`운       송` → `운송`).
- LS 목록형 조회의 암묵적 `None`과 KIS 미지원 지수 목록 반환은 `[]`로 정리했습니다. 빈 결과·업무 실패·미지원 구분과 목록 원소 모델 통일은 후속 작업입니다.
- LS·KIS의 수정된 차트 경로는 `Price.from_values()`로 숫자를 변환합니다. 잘못된 숫자는 `ValueError` 등으로 전달되며 전체 파서 오류의 공통 예외화는 후속 작업입니다.

키움 응답 필드 근거: [키움 공식 REST API 주문 문서](https://github.com/Kiwoom-Securities/Kiwoom-REST-API/blob/main/kiwoom_docs/%EC%A3%BC%EB%AC%B8.md). 이번 응답 테스트는 명세와 기존 코드에 맞춘 합성 데이터이며 실제 계좌 응답을 수집한 것이 아닙니다.

### 한국투자증권 실시간 구독

| 메서드 | TR ID | code 인자 |
| --- | --- | --- |
| `recv_price` | `H0STCNT0` | 종목코드 |
| `recv_index` | `H0UPCNT0` | KIS 업종코드 또는 지수 이름 |
| `recv_orderbook` | `H0STASP0` | 종목코드 |
| `recv_order_status` | 실전 `H0STCNI0`, 모의 `H0STCNI9` | HTS ID |

```python
await api.connect()
await api.recv_price("005930")
await api.recv_index("0001")
await api.recv_orderbook("005930")
await api.recv_order_status("YOUR_HTS_ID")
await api.recv_price("005930", status=False)  # 해제
```

**실서버 테스트 결과(2026-09-28, KIS, 30초):**

| 메서드 | 구독 / 해제 | 수신 건수 |
| --- | --- | --- |
| `recv_price` | 성공 / 성공 | 25 |
| `recv_index` | 성공 / 성공 | 0 |
| `recv_orderbook` | 성공 / 성공 | 148 |
| 계좌 체결통보 | 성공 / 성공 | 0 |

네 TR 모두 구독 응답은 `rt_cd=0, msg_cd=OPSP0000`, 해제 응답은 `rt_cd=0, msg_cd=OPSP0001`이었습니다. 위 건수는 30초 수신 구간 기준이며 해제 응답 대기 중 호가 2건이 추가 수신되었습니다. 건수는 실행 시점에 따라 달라집니다.

현재 `run()`은 국내지수 체결 프레임을 `finestock.IndexPrice`로 변환해 데이터 큐에 넣습니다. `recv_index("KOSPI200")`은 KIS 업종코드 `2001`을 구독하고, 수신 객체에도 `2001`이 들어갑니다. `time`은 브로커가 보낸 시각, `workday`는 프레임을 수신한 한국 날짜입니다. 프레임을 해석하지 못하면 이벤트 큐에 `PARSE_ERROR`가 들어갑니다.

프로토콜 참고: [공식 구독 예제](https://github.com/koreainvestment/open-trading-api/blob/main/examples_user/domestic_stock/domestic_stock_examples_ws.py), [요청 형식 및 해제 구현](https://github.com/koreainvestment/open-trading-api/blob/main/examples_user/kis_auth.py).

## Release Notes

전체 변경 이력은 [CHANGELOG.md](./CHANGELOG.md)를 참고하세요. 최근 주요 변경:

- **7.2.0.0**: 수수료·세금이 있는 결제 기준 매매내역 `get_trade_history()` 추가
- **7.1.0.0**: 실시간 구독이 승인됐는지 알려 주는 `subscribe_price()`·`subscribe_index()` 추가. 로그의 계좌번호 가림을 강화
- **7.0.0.0**: 같은 앱키를 쓰는 객체끼리 호출 한도를 함께 지키고, 주문을 대기 중인 조회보다 먼저 전송. 6.x에서 올릴 때는 CHANGELOG의 Upgrading 항목을 확인하세요
- **6.0.0.0**: 실시간 자동 재연결과 구독 복원을 전 증권사로 확대, 지원 여부를 확인하는 `api.supports()` 추가
- **5.0.0.0**: 여러 종목의 현재가를 한 번에 받는 `get_prices()`, 종목마스터 `get_stock_master()` 추가. Python 3.8 이상 필요
- **4.0.0.0**: 실현손익 `get_realized_pnl()` 추가, 계좌 주문·체결통보 구독을 `recv_order_status()`로 통일. 실시간 시세의 `Price.volume`은 건별 체결량, `Price.acc_volume`은 누적 거래량
- **3.0.0.0**: 주문 취소·정정이 `OrderResult`를 반환하고, 조회 실패를 빈 결과 대신 예외로 전달
- **2.0.0.0**: DB증권 지원, KIS 분봉·실시간 구독, LS 주문 정정 추가

---

## License

별도의 LICENSE 파일은 아직 저장소에 포함되어 있지 않습니다. 라이선스 조건이 필요하다면 저장소 관리자(`shinalok`)에게 문의해 주세요.
