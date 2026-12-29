_LS_ = {
    "DOMAIN": "https://openapi.ls-sec.co.kr:8080",
    "DOMAIN_WS": "wss://openapi.ls-sec.co.kr:9443/websocket",
    "OAUTH": "oauth2/token",
    "REVOKE": "oauth2/revoke",
    "CHART": "stock/chart",
    "INDEX": "indtp/chart",
    "ORDERBOOK": "stock/market-data",
    "PRICE": "stock/market-data",
    "ACCOUNT": 	"stock/accno",
    "ORDER": "stock/order",
    "INDEX_LIST": "indtp/market-data",
    "STOCK_LIST": "stock/etc",
    "CONDITION": "stock/item-search",
    "INVESTOR": "stock/frgr-itt",  # t1702 (외인기관종목별동향)
    "INDEX_INVESTOR": "stock/chart",  # t1665 (기간별투자자매매추이)
}
_LS_V_ = {
    **_LS_,
    "DOMAIN_WS":"wss://openapi.ls-sec.co.kr:29443/websocket"
}
_KIS_ = {
    "DOMAIN": "https://openapi.koreainvestment.com:9443",
    "DOMAIN_WS": "ws://ops.koreainvestment.com:21000",
    "OAUTH": "oauth2/tokenP",
    "REVOKE": "oauth2/revokeP",
    "CHART": "uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
    "PRICE": "uapi/domestic-stock/v1/quotations/inquire-price",
    "MULTI_PRICE": "uapi/domestic-stock/v1/quotations/intstock-multprice",  # 관심종목(멀티종목) 시세조회(FHKST11300006)
    "CHART_MIN": "uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice",
    "ACCOUNT": 	"uapi/domestic-stock/v1/trading/inquire-balance",
    "ORDER": "uapi/domestic-stock/v1/trading/order-cash",
    "ORDER_RVSECNCL": "uapi/domestic-stock/v1/trading/order-rvsecncl",  # 주식주문(정정취소)
    "ACCOUNT_ASSET": "uapi/domestic-stock/v1/trading/inquire-account-balance",  # 투자계좌자산현황조회(CTRP6548R, 실전만)
    "INQUIRE_PSBL_ORDER": "uapi/domestic-stock/v1/trading/inquire-psbl-order",  # 매수가능조회(TTTC8908R/VTTC8908R)
    "INQUIRE_PSBL_RVSECNCL": "uapi/domestic-stock/v1/trading/inquire-psbl-rvsecncl",  # 주식정정취소가능주문조회
    "INQUIRE_DAILY_CCLD": "uapi/domestic-stock/v1/trading/inquire-daily-ccld",  # 주식일별주문체결조회
    "INQUIRE_PERIOD_TRADE_PROFIT": "uapi/domestic-stock/v1/trading/inquire-period-trade-profit",  # 기간별매매손익현황조회(TTTC8715R, 실전만)
    "INDEX": "uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice",
    "INDEX_MIN": "uapi/domestic-stock/v1/quotations/inquire-time-indexchartprice",
    "ORDERBOOK": "uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn",
    "STOCK_MASTER": "https://new.real.download.dws.co.kr/common/master",  # 공개 종목마스터 파일(인증 없음)
    "HOLIDAY": "uapi/domestic-stock/v1/quotations/chk-holiday",  # 국내휴장일조회(CTCA0903R, 실전만)
    "INVESTOR": "uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily",  # 주식일별투자자매매동향(FHPTJ04160001)
    "INDEX_INVESTOR": "uapi/domestic-stock/v1/quotations/inquire-investor-daily-by-market",  # 시장별투자자매매동향(FHPTJ04040000)
}
_KIS_V_ = {
    **_KIS_,
    "DOMAIN":"https://openapivts.koreainvestment.com:29443",
    "DOMAIN_WS": "ws://ops.koreainvestment.com:31000",  # 모의투자 웹소켓(공식 kis_devlp.yaml vops). 실전은 21000
}

_KIWOOM_ = {
    "DOMAIN": "https://api.kiwoom.com",
    "DOMAIN_WS": "wss://api.kiwoom.com:10000/api/dostk/websocket",
    "OAUTH": "oauth2/token",
    "REVOKE": "oauth2/revoke",
    "STOCK_CHART": "api/dostk/chart",
    "INDEX_CHART": "api/dostk/chart",
    "STOCK_INFO": "api/dostk/stkinfo",
    "STOCK_ORDERBOOK": "api/dostk/mrkcond",
    "INVESTOR": "api/dostk/stkinfo",  # ka10059 (종목별투자자기관별요청)
    "INDEX_INVESTOR": "api/dostk/sect",  # ka10051 (업종별투자자순매수요청)
    "CHART": "uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
    "ACCOUNT": 	"uapi/domestic-stock/v1/trading/inquire-balance",
    "ORDER": "uapi/domestic-stock/v1/trading/order-cash",
}

_KIWOOM_V_ = {
    **_KIWOOM_,
    "DOMAIN": "https://mockapi.kiwoom.com",
    "DOMAIN_WS": "wss://mockapi.kiwoom.com:10000/api/dostk/websocket",
}

_NH_ = {
    "DOMAIN": "https://api.nhplug.com:8443",
    "DOMAIN_WS": "wss://api.nhplug.com:7070/websocket",
    "OAUTH_DOMAIN": "https://api.nhplug.com:8443",
    "OAUTH": "oauth2/token",
    "ACCOUNT_LIST": "n2/acctinfo",
    "ORDER_CASH_BUY": "krstock/order/v1/cashBuy",
    "ORDER_CASH_SELL": "krstock/order/v1/cashSell",
    "ORDER_CANCEL": "krstock/order/v1/cancel",
    "ORDER_MODIFY": "krstock/order/v1/modify",
    "BALANCE": "krstock/inquiry/v1/balance",
    "ASSET_STATUS": "krstock/inquiry/v1/assetStatus",  # 투자계좌자산현황조회
    "ORDER_HISTORY": "krstock/inquiry/v1/dailyOrderExecution",
    "TRADE_HISTORY": "common/inquiry/v1/totalTransaction",  # 종합거래내역(HTS 8203)
    "TRADING_PNL": "common/inquiry/v1/tradingPnl",  # 종목별실현손익현황조회. krstock 쪽 주소는 2026-12-20에 없어졌다
    "STOCK_MASTER": "https://www.nhplug.com/instruments",  # 공개 종목마스터 파일(인증 없음)
    "PRICE": "krstock/quote/v1/currentPrice",
    "CHART": "krstock/quote/v1/period",
    "INVESTOR": "krstock/quote/v1/currentInvestor",  # 주식현재가 투자자(수량만 제공)
}
_NH_V_ = {
    **_NH_,
    "DOMAIN": "https://moapi.nhplug.com:8443",
    "DOMAIN_WS": "wss://moapi.nhplug.com:17070/websocket",
}

_DB_ = {
    "DOMAIN": "https://openapi.dbsec.co.kr:8443",
    "DOMAIN_WS": "wss://openapi.dbsec.co.kr:7070/websocket",
    "OAUTH": "oauth2/token",
    "ORDER": "api/v1/trading/kr-stock/order",
    "ORDER_MODIFY": "api/v1/trading/kr-stock/order-revision",
    "ORDER_CANCEL": "api/v1/trading/kr-stock/order-cancel",
    "ORDER_HISTORY": "api/v1/trading/kr-stock/inquiry/transaction-history",
    "REALIZED_PNL": "api/v1/trading/kr-stock/inquiry/stock-ernrate",  # 주식 실현손익조회(CSPAQ07800)
    "TRADING_HISTORY": "api/v1/trading/kr-stock/inquiry/trading-history",  # 계좌거래내역 조회(CDPCQ04700)
    "BALANCE": "api/v1/trading/kr-stock/inquiry/balance",
    "DEPOSIT": "api/v1/trading/kr-stock/inquiry/acnt-deposit",
    "ORDERABLE": "api/v1/trading/kr-stock/inquiry/able-orderqty",  # 주식주문가능수량조회(CSPBQ00100)
    "PRICE": "api/v1/quote/kr-stock/inquiry/price",
    "MULTI_PRICE": "api/v1/quote/kr-stock/inquiry/multiprice",  # 국내주식 멀티현재가조회(MULTIPRICE)
    "STOCK_LIST": "api/v1/quote/kr-stock/inquiry/stock-ticker",  # 주식종목 조회(JCODES)
    "INDUSTRY_LIST": "api/v1/quote/kr-stock/inquiry/industry-cls",  # 업종분류코드 조회(USTOCKCOND)
    "INDUSTRY_MEMBERS": "api/v1/quote/kr-stock/inquiry/industry-components",  # 업종구성종목 조회(USTOCKCONDLIST)
    "ORDERBOOK": "api/v1/quote/kr-stock/inquiry/orderbook",
    "CHART": "api/v1/quote/kr-chart/day",
    "CHART_MIN": "api/v1/quote/kr-chart/min",
    "INVESTOR": "api/v1/quote/kr-stock/inquiry/daily-investor",
    "INDEX_INVESTOR": "api/v1/quote/kr-stock/inquiry/daily-investor-u",
}
_DB_V_ = {
    **_DB_,
    "DOMAIN_WS": "wss://openapi.dbsec.co.kr:17070/websocket",
}

_API_PATH_ = {
    "LS": {**_LS_},
    "LSV": {**_LS_V_},
    "Kis": {**_KIS_},
    "KisV": {**_KIS_V_},
    "Kiwoom": {**_KIWOOM_},
    "KiwoomV": {**_KIWOOM_V_},
    "Nh": {**_NH_},
    "NhV": {**_NH_V_},
    "Db": {**_DB_},
    "DbV": {**_DB_V_},
}
