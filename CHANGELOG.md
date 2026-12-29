# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
New releases use `major.minor.patch.revision`: the first three components follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) compatibility rules,
and the fourth component is reserved for compatible hotfixes.



## [Unreleased]

## [7.2.1.0] - 2026-12-29

### Upgrading from 7.2
- Custom concrete subclasses of `AccountProvider` that do not inherit a `get_total_asset()` implementation must implement the new method. Raise `NotImplementedError` if your provider has no total asset query.

### Added
- `get_total_asset()` returns the account's total and net assets in won as `TotalAsset`, on every broker, live and mock.
  - `scope` tells what the total covers: `"ALL"` (KIS live, NH) includes assets outside domestic stocks, such as foreign currency; `"DOMESTIC_STOCK"` (KIS mock, LS, Kiwoom, DB) covers the domestic stock account. Compare totals only within the same scope.
  - `net` is `None` on Kiwoom and DB, which do not report it. It is also `None`, with a warning, when KIS live reports 0 for an account that has assets, and when LS holdings take more than one page.
  - A missing or malformed total raises `FinestockAPIError` instead of returning 0.

## [7.2.0.0] - 2026-12-29

### Upgrading from 7.x
- Custom concrete subclasses of `AccountProvider` that do not inherit a `get_trade_history()` implementation must implement the new method. Raise `NotImplementedError` if your provider has no settled trade history API.

### Added
- `get_trade_history(frdate, todate, code="", order_flag=None)` returns settled domestic stock trades with fees and taxes as `TradeHistory`, on NH, LS and DB (live and mock) and KIS and Kiwoom (live only). Long ranges are split and every page is followed; a failure part-way raises `FinestockIncompleteHistoryError`.
  - The dates are **settlement dates**, two trading days after the trade, so the latest trades are missing. Use `get_order_history()` for those.
  - `trade_date` comes from the broker on Kiwoom. On the others it is counted back over days that have a daily bar and `trade_date_estimated` is `True`; it is `None` with a warning when it cannot be determined (always on the NH mock server, which has no quotes).
  - `fee` and `tax` are not per-row costs: the broker may put the cost of several rows on one row. Add them up by trade date, symbol and side.
  - LS live reports zero amounts on the settlement day. These come back as `None`, not 0.
  - KIS has no ledger API, so its rows are totals per trade date, symbol and side, built from the order history and the period profit query. `trade_date` is the broker's and `settle_date` is counted (`settle_date_estimated=True`). A trade missing from the cost data has `fee=None` and `tax=None` with a warning. Only zero fees have been seen on the live account so far.
  - The KIS and Kiwoom mock servers raise `NotImplementedError`.

## [7.1.0.0] - 2026-12-28

### Added
- `await api.subscribe_price(code, exchange=..., timeout=8)` and `subscribe_index(code)` subscribe to one symbol and return a `SubscriptionResult`: `ACCEPTED`, `REJECTED`, `TIMEOUT` or `DISCONNECTED`, with the broker's code. They work before and during `run()`, and quotes that arrive meanwhile are delivered as usual. On LS, Kiwoom and DB a missed answer sets `reconnect_required`, because their answers cannot always be told apart. An approval does not mean quotes will come: KIS, NH, Kiwoom and the DB mock server also approve codes that do not exist.
- `StreamEventKind.SUBSCRIBED` reports an approved quote subscription, also for `recv_price()`, `recv_index()` and `recv_orderbook()`. It and `SUBSCRIBE_ERROR` carry the symbol in `key` when it is certain.
- After a reconnect, symbols subscribed with `subscribe_*()` are confirmed one by one. A refused one is dropped and reported. One without an answer in three connections in a row is dropped too; these reconnects do not count toward `max_reconnects`. Refusals about the session or the send rate do not drop a symbol.
- Kiwoom and DB `get_balance()` return the account number the broker reports when none was set with `set_account_info()`; `Account.account_num_reported` is `True` then. It takes one more query per token. DB finds it only if the account had a transaction in the last 12 months, so mock accounts usually have none.
- `StreamEventKind.SESSION_REPLACED` when Kiwoom closes the connection because the same app key connected elsewhere.

### Changed
- `run(auto_reconnect=True)` stops with `GIVE_UP` instead of reconnecting after Kiwoom replaced the session. Two programs with the same app key used to disconnect each other forever. The mock server gives no reason, so this works on live only.
- DB `get_order_history()` sends one index query a day to make sure the market is open today.

### Fixed
- DB `get_order_history()` raises `FinestockIncompleteHistoryError` on a holiday after 10:05 as well, instead of returning the last trading day's orders as today's.
- DB quote subscriptions answered with 10016 (server connection pending) are requested again. The symbol used to be lost when several were subscribed right after connecting.

### Security
- Debug logs mask account numbers, account names and passwords by the shape of the field name instead of a fixed list. NH (`act_no`, `acct_no`), Kiwoom (`acctNo`, `acnt_no`) and some DB and LS fields used to be written as they were. Logs written by earlier versions with NH accounts may contain account numbers.

## [7.0.0.0] - 2026-12-25

### Upgrading from 6.x
- No public method, argument or result type changed. Check these points because the timing and errors did:
  - Keep one API object per thread. Objects with the same app key wait for each other.
  - Allow for longer waits when an LS or DB query is refused: the error can arrive 14 seconds (LS) or 7 seconds (DB) later, plus the requests themselves.
  - Handle `FinestockIncompleteHistoryError` from DB `get_order_history()`; `query_order_history()` returns `INCOMPLETE`.
  - Code that wraps the private `Kis._throttle` must pass its arguments through. `_pace_request` and Kiwoom's `_tr_limits` are gone.

### Added
- Orders, cancels and modifications go ahead of queries that are waiting for the call limit. With 20 KIS queries waiting, an order used to leave after about 7 seconds and now leaves within one interval (0.35 s live, 1.15 s mock).

### Changed
- API objects with the same app key share one queue on every broker, not only KIS. Live and mock are counted separately. Programs that query through several objects with one app key can become slower, because they no longer exceed the limit together. Separate processes are still not counted together.
- Kiwoom live queries follow the limit published for each TR: `kt00001`, `kt00007` and `kt00018` 1 per second (since 2026-11-12), `ka10004`, `ka10080`, `ka10081`, `ka20005` and `ka20006` 3 per second (temporary, since 2026-12-09), others 5 per second. Different TRs no longer wait for each other.
- When a query is refused for exceeding a limit, the other queries under the same limit wait too. LS and DB now retry every query after such a refusal, as the other brokers did, so the error arrives later (LS after 2, 4 and 8 seconds, DB after 1, 2 and 4 seconds).
- LS, Kiwoom, NH live and DB orders wait only when they would exceed their own limit (for example, a fourth LS cancel within one second). They used to be sent and refused, which leaves the result unknown. Refused orders are still never resent.
- DB requests also respect the limit of 20 per second for the whole app.
- KIS `EGW00215` (the ledger limit shared by all KIS customers) no longer makes unrelated queries wait.

### Fixed
- DB `get_order_history()` no longer reports an earlier day's orders as today's when it can tell. The broker returns the last trading day's orders on holidays and early in the morning, without a date. If an order was processed later than the current time, `FinestockIncompleteHistoryError` is raised; before 09:00 a warning is logged. A list without fills, or one read on a holiday afternoon, still cannot be told apart.
- DB `get_order_history()` takes today's date in Korean time, not in the time zone of the PC.
- `last_status_code` and the NH continuation key are kept per thread, so parallel calls on one object no longer mix them up.

## [6.1.1.0] - 2026-12-25

### Changed
- LS and Kiwoom `Account.cash_orderable` now report the amount that can be ordered without a receivable, like the other brokers: LS reads `RcvblUablOrdAbleAmt` instead of `MnyOrdAbleAmt`, and Kiwoom reads `100stk_ord_alow_amt` instead of `ord_alow_amt`. The value can be smaller or larger than before. If the field is missing it is `None` with a warning. Kiwoom `pay_deposit` is unchanged.

## [6.1.0.0] - 2026-12-25

### Added
- KIS `get_balance()` fills `Account.cash_orderable` with the amount that can be bought without a receivable (`nrcvb_buy_amt`). It needs one more query (TTTC8908R / VTTC8908R); if only that query fails, the balance is still returned with `cash_orderable=None` and a warning. `get_holds()` does not send it.
- NH and DB `get_balance()` fill `Account.cash_orderable` with the cash available at a 100% margin rate. NH reads it from the same balance response. DB needs one more query (CSPBQ00100); if only that query fails, the balance is still returned with `cash_orderable=None` and a warning. DB `get_holds()` does not send the extra query.

### Fixed
- LS and DB `get_realized_pnl()` log a warning when the period includes today but no row for today came back. Both brokers post today's trades late, so an empty result does not mean nothing was sold.

## [6.0.0.1] - 2026-12-24

### Added
- `api.call_stats` reports, on every broker, how many requests were sent and how long finestock waited: `requests`, `request_seconds`, `pace_seconds`, `retries`, `retry_seconds`. The values are cumulative, so subtract the value read before a call from the one read after it. A slow query can now be told apart from a slow server without the log.
- `tools/probe_nhv_rate.py` measures how closely spaced queries the NH mock server accepts. It sends queries only.

### Changed
- `NhV` spaces queries one second apart per API instead of across all APIs, because the mock server counts each API separately. A balance query followed by an order history query no longer waits. Orders still keep the interval from every other call. Live `Nh` is unchanged.

### Fixed
- NH `IGW42902` (app call limit exceeded) is classified as `RATE_LIMITED` instead of `UNKNOWN`, and `IGW40030` (invalid request) as `INVALID_REQUEST` instead of `AUTH_FAILED`.

## [6.0.0.0] - 2026-12-24

### Added
- `tools/check_orders.py` places, modifies, cancels and fills one-share orders on the mock servers and checks notices and reconciliation. It refuses live accounts.
- A subscription the server refuses is reported on every broker as a `SUBSCRIBE_ERROR` event and an error log with the broker's code and message. Only KIS did this before; elsewhere quotes just never arrived. LS hangs up after refusing, so a channel that was never approved is not restored on reconnect.
- `api.supports("get_index")` tells whether a broker implements a method.
- `run(auto_reconnect=True, max_reconnects=..., reconnect_backoff=..., heartbeat_timeout=...)`, subscription restore and `GAP` events work on every broker, not only KIS. Kiwoom restores subscriptions after the server accepts the login.
- `dropped_frames`, and `CONNECTED`/`DISCONNECTED` events, on every broker. KIS has `disconnect()`. An event consumer on LS, Kiwoom, NH or DB now sees `CONNECTED` first, so check `event.kind` rather than taking the first event as the subscription result.

### Changed
- NH `get_realized_pnl()` uses the API that replaced the one NH removed on 2026-12-20; every call had failed since. `pnl` is now net of fees and tax (it used to be before tax), `fee` holds both and `tax` is `None`. It also works on `NhV`.
- KIS `get_index_min(todate=...)` joins the bars the same object received earlier that day. Calling it before 10:40 and then at least every 100 minutes gives the whole day of 1-minute bars, which the server does not provide. A gap is still an error.
- `NhV` raises `NotImplementedError` for quotes, charts, investor flows and realtime quotes, because the NH mock server provides none of them. Orders, balances, order history, realized profit and order notices work. Use `APIProvider.NH` for quotes.
- Minute bars have the same rows on every broker. Minutes without trades are left out (LS and NH filled them with the last price), KRX pre-open volume (DB's 08:30 bars) is added to the 09:00 bar, and index bars that only repeat the last value during the closing auction are left out (KIS and DB). LS and NH still put a trade at exactly 10:00:00 in the 09:59 bar while KIS, Kiwoom and DB put it in the 10:00 bar, so individual bars differ slightly between the two groups.
- Kiwoom queries respect the per-TR limit (`ka10080`: 3 per second) on top of the overall limit. A query refused for exceeding a limit waits 1, 2 and 4 seconds before it is retried, and the limit named in the refusal is applied from then on. Orders are not resent.
- KIS `get_index_min(todate=...)` raises `FinestockIncompleteHistoryError` when the server's 102-row response does not cover the whole day, instead of returning part of it. Use `interval=300` or more, or pass `allow_partial=True`.
- KIS requests follow the limits announced for 2026-04-20: 0.35 s apart on live keys and 1.15 s on mock keys, shared by every API object with the same app key in a process. Queries refused with `EGW00201` wait 1, 2 and 4 seconds before retrying. Token and approval-key requests are limited to one per second.
- Kiwoom `get_index_min()` merges the 15:31-15:33 closing bars into the 15:30 bar, like the other brokers, and accepts `KOSPI`-style names.
- LS queries raise `FinestockAPIError` with the broker's message when a success code comes without its data block, instead of `KeyError`, `None` or `[]`. This includes `get_news_list()`, `get_condition_list()` and `get_condition_price()`.
- A Kiwoom order notice whose side is missing or unknown has `order_flag=ORDER_FLAG.VIEW` and logs a warning. It used to be reported as a buy. Rejected orders have `TRADE_FLAG.REJECT`, and confirmed cancels and modifications have `CANCEL` and `MODIFY`; all three used to be `ORDER`.
- Unsupported calls that printed a message and returned `[]` now raise `NotImplementedError`: `get_stock_list` on KIS, NH and DB, and `get_index`, `get_index_min` and `get_index_list` on NH.
- Kiwoom `get_price()` raises `FinestockAPIError` when the current price is missing or malformed instead of returning 0. `get_prices()` leaves such a stock out and logs a warning.
- Broker objects no longer write a debug log when they are garbage-collected. Doing so could raise a deadlock error inside loguru.
- Messages that went to standard output through `print` go to the log.
- Each broker module is split into `market`, `master`, `order`, `account` and `realtime` files. Class names and import paths are unchanged.
- `websockets` must be 10.4 or newer and below 18.
- Queries on LS, Kiwoom, NH and DB wait for the broker's documented per-second limit, as KIS already did. The limit applies per API object and is safe across threads. Orders are never delayed on these brokers. LS daily and minute charts (`t8451`, `t8452`) now page once per second, the documented limit, instead of every 0.3 seconds.
- `request_token()` returns an error when the broker rejects a reissue. It used to report success with the previous token. The previous token stays set on the API object.
- Kiwoom `connect()` raises when the connection fails, like the other brokers. It used to log the error and return.
- LS, DB, NH and Kiwoom `run()` keep receiving after a frame that cannot be parsed and report it as a `PARSE_ERROR` event (`NOTICE_ERROR` for order notices).
- Any connection closed by the server, including a normal close, is reported as `DISCONNECTED`. A close the caller asked for with `stop()` or `disconnect()` is not.
- `run()` raises `RuntimeError` before `connect()`. It belongs to the connection it started with: after calling `connect()` again, call `run()` again.
- Kiwoom chart queries raise `FinestockAPIError` when rows arrive but none can be parsed.

### Fixed
- KIS `get_orderbook()` returned the total quantities as text.
- DB `get_balance()` and `get_holds()` left out shares bought today and kept shares sold today, because the quantity was the settled one (`BalQty`). It is now the traded one (`BalQty0`).
- KIS `get_order_history()`, `query_order_history()` and `reconcile_order()` always failed on live accounts, where `cncl_yn` is blank on every row. Cancel orders are now recognised by the order kind.
- LS live accounts reported a canceled order as `UNKNOWN`, and counted the canceled quantity of the cancel order as filled in `query_order_history()`.
- DB order notices could arrive without the fill channel. The server sometimes answers `10016` ("waiting for the server connection") to a notice subscription; it is now sent again, up to 5 times, instead of being treated as a refusal. The two notice channels are subscribed one after the other, so subscribing takes up to 3 seconds.
- `submit_limit_order()` reports a KIS ledger refusal (`rt_cd` 7 with an `APBK` code) as `REJECTED` instead of `UNKNOWN`.
- KIS queries refused with `EGW00215` are retried like `EGW00201`. Orders are not resent.
- Orders canceled in several parts, and LS orders canceled after a modification, are reported as `CANCELED` instead of `UNKNOWN`. `query_order_history()` on LS now agrees with `reconcile_order()`.
- LS order notices and order book totals carried prices and quantities as text. They are now `int` like on the other brokers, and a fill without a price or quantity is a `NOTICE_ERROR`.
- NH queries refused because the server is busy (`IGW42901`, `IGW42903`) are retried after 1, 2 and 4 seconds, like KIS and Kiwoom. Orders are not resent.
- NH reports a sell without holdings as `NO_HOLDING` or `INSUFFICIENT_QUANTITY`, depending on the broker's code, instead of `UNKNOWN`.
- Selling more than is held is reported as `INSUFFICIENT_QUANTITY` on live LS, DB and Kiwoom accounts instead of `UNKNOWN`.
- `tools/check_live.py` checks KIS index bars at 10 minutes. During market hours the server's 102 rows do not cover the previous day even at 5 minutes.
- `tools/check_orders.py` also counts leftover shares from the order history, and sells the share it bought even when the balance does not show it.
- LS `get_orderable()` always failed on live accounts, which require the `A` prefix on the stock code.
- LS `get_order_history()` and `get_realized_pnl()` follow every page. A day with more than 20 orders failed because the server marks an unfinished answer with a different success code (`00704` on the mock server). Queries refused with `IGW00201` are retried after 2, 4, 8 and 16 seconds; the live server refuses multi-day queries even at one request per second.
- `do_order()` and `do_order_cancel()` on LS, and all order calls on DB and KIS, no longer call an answer a rejection when it carries a new order number, or an acceptance when the number is missing. Both are reported as result unknown (`error.result_unknown`), so an accepted order is not sent twice.
- DB mock rejections that share the code `M100` are classified by their message, and `submit_limit_order()` reports them as `REJECTED` instead of `UNKNOWN`.
- DB no longer writes the whole response of a failed order to the error log.
- NH order notices reported confirmed modifications and cancellations as fills, with a filled quantity. The `d2` channel carries all three and tells them apart by `ucgb`. They are now `MODIFIED` and `CANCELED`, an unknown kind is never a fill, and sell receipts are `ACCEPTED` instead of `UNKNOWN`. The same applies to `Trade` objects on the data queue.
- NH reported accepted sell, modify and cancel orders as rejected, which invited a duplicate order. The server uses a different success code for each kind of order (`00047`, `00164`, `00192`; confirmed on the live and mock servers). An order number that comes with an unknown code is reported as result unknown, never as a rejection.
- Kiwoom `do_order_modify()` was always refused because the request used the wrong field names. The modify TR has no order type, so changing to a market order raises `NotImplementedError`.
- `reconcile_order()` and `query_order_history()` report canceled KIS, Kiwoom and DB orders as `CANCELED` instead of `UNKNOWN`.
- `NhV` keeps to one request per second, the most the mock server reliably accepts. Orders wait their turn there; live NH orders are still never delayed.
- DB put an order book with every price at 0 on the data queue whenever an order book subscription was approved, and reported a `PARSE_ERROR` for an approved price subscription.
- KIS `get_ohlcv_min()` returned an empty list for stocks not traded on NXT, such as most ETFs, with the default unified exchange. It now uses the KRX chart for them.
- LS mock `get_realized_pnl()` returns an empty list instead of raising when there is nothing to report.
- KIS `get_ohlcv()` and `get_index()` return the whole requested range. The server sends only the latest 100 stock rows or 50 index rows, and earlier rows were dropped without notice. NH `get_ohlcv()` does the same beyond 900 rows.
- KIS and DB `get_index_min()` merge closing data into the 15:30 bar. The brokers send it as extra rows whose time is `888888` or `999999`, which held most of the closing volume and the official close. KIS bars are now oldest-first. Both accept `KOSPI`-style names.
- Kiwoom `get_ohlcv()` and `get_index()` follow continuation pages until `frdate`. The server sends at most 600 rows at once and earlier rows were dropped without notice.
- Kiwoom `get_balance()` no longer writes the account balance to the INFO log.
- Network errors no longer expose the URL query string, which carried the account number on KIS, in logs, exception messages or tracebacks.
- Kiwoom `get_index_min()` always returned an empty list. It now returns bars with the trading day and time; `volume_amt` is `None` because the TR does not report it. Checked against the live server on 2026-12-24.
- Kiwoom `get_orderbook()` dropped levels whose price carried a minus sign.
- LS `get_index_min()` works again. LS removed the TR it used (`t8418`) and answers it with a success code; the method now uses `t8409`. It returns only the requested day, labels bars by start time like the other minute charts, accepts `KOSPI`-style names, and raises `FinestockAPIError` when the response has no data block. A second page used to continue with the daily chart.
- LS and DB `disconnect()` failed with websockets 14 and later.
- Kiwoom kept the previous token's expiry after issuing a new token.

## [5.0.0.0] - 2026-12-23

### Added
- `get_prices(codes)` returns current prices for many stocks in batches on KIS, LS, Kiwoom and DB. Codes the broker has no quote for are left out and logged as a warning. DB does not report volume.
- `get_index_list()` works on KIS (bundled list, `refresh=True` downloads the current one) and DB. `KOSDAQ150` and `KOSPI200` index names are accepted on LS, Kiwoom and DB.
- `get_stock_master()` returns normalized KOSPI/KOSDAQ listings (`StockMaster`) with market, ISIN, security type and industry where the broker's own source confirms them. Unconfirmed values are `None`; `supplement_stock_master()` combines two brokers' lists explicitly.

### Changed
- LS `get_index_list()` removes the padding spaces inside industry names (`운       송` becomes `운송`). Other index names keep their spacing.
- LS `get_multiple_ohlcv()` is now an alias of `get_prices()`. Codes must have six characters; other lengths raise `ValueError` because they shift every following code in the request.
- Python 3.8 or newer is required. The KIS module already used 3.8 syntax, so 3.7 installs could not import it.

### Removed
- `APIProvider.EBEST` and `finestock.ebest`. eBEST Investment & Securities is now LS Securities; use `APIProvider.LS` with keys issued by LS.

### Fixed
- LS `get_index()` uses `t8429`, the current daily index chart TR, and stops with `FinestockIncompleteHistoryError` when the continuation date does not advance.
- `get_index_investor()` works on LS (`t1665`) and Kiwoom (`ka10051`), which previously rejected every request. Both return KRX figures. Kiwoom accepts up to 31 days per call. Unsupported indexes (LS `KOSDAQ150`, Kiwoom `KOSPI200` and `KOSDAQ150`) raise `NotImplementedError`.
- `get_index_investor()` returns amounts in won and quantities in shares on every supported broker. KIS and DB previously returned quantities in thousands of shares, so their quantity values are now 1,000 times larger.
- `get_investor()` works on LS (`t1702`), Kiwoom (`ka10059`) and NH (`currentInvestor`), which previously rejected every request. NH reports quantities only, so its amounts are `None` and `InvestorFlow` amount fields are now optional.
- KIS `get_investor()` and `get_index_investor()` return the whole requested range. The server sends 30 (stock) or 300 (index) trading days at a time without announcing more, so longer ranges were silently cut.
- `IGW00201` from LS and DB is classified as `RATE_LIMITED`.

## [4.3.1.1] - 2026-12-23

### Fixed
- Order error classification maps live-verified insufficient-funds rejection codes to `ErrorCode.INSUFFICIENT_FUNDS`: KIS virtual (`40250000`), NH live (`17857`), LS live (`08677`), and Kiwoom live (`return_code=20` with embedded code `855056`). Also verified DB live (`2752`) and LS virtual cancel `00463` (`OrgOrdNo` included) against live/virtual servers.

## [4.3.1.0] - 2026-12-23

### Fixed
- LS virtual `do_order_cancel()` recognizes observed `00463` cancellation replies when `CSPAT00801OutBlock1` and `CSPAT00801OutBlock2` are present and `OrgOrdNo` matches the original order number; `OrderAPI` leaves incomplete or mismatched `00463` virtual cancel replies as `OrderOutcome.UNKNOWN` instead of `REJECTED`.
- Order error classification maps insufficient-funds rejections to `ErrorCode.INSUFFICIENT_FUNDS` for virtual brokers (`NhV` `14250`, `LSV` `01425`, `KiwoomV` `20`/`RC4025`, `DbV` `M100` mock funds message) and live brokers (`Db` `2752`, and explicit funds-rejection messages on `Nh`, `LS`, and `Kiwoom` with HTTP 200 and a non-zero numeric error code).

## [4.3.0.0] - 2026-12-21

### Added
- DB `recv_index()` subscribes to `U00` and dispatches regular index ticks as `IndexPrice`, using the broker-reported trade date. Expected-index frames are skipped. Missing or unknown index classifications produce `PARSE_ERROR`. `KOSPI200` and `KOSDAQ150` resolve to `3001` and `2203`. Not yet verified against a live account.

### Fixed
- KIS dispatches domestic index WebSocket ticks as `IndexPrice`, reports malformed index frames, and resolves KOSPI 200 as `2001` when querying or subscribing to index prices.
- KIS investor flow queries retain `2001` as a KOSDAQ alias and accept `KOSPI200` for KOSPI 200.
- LS (`IJ_`) and Kiwoom (`0J`) dispatch index ticks as `IndexPrice` with per-tick volume in `volume` and cumulative volume in `acc_volume`. They resolve index names before subscribing and report malformed frames as `PARSE_ERROR`. LS no longer stops its receiver on a malformed index frame.
- Kiwoom resolves `201` and `KOSPI200` to KOSPI 200 instead of KOSDAQ (`101`). This also changes `get_index("201")`.
- Kiwoom realtime unsubscription (`status=False`) for prices, order books, and indexes sends `REMOVE`. It previously sent `REG` with `refresh=0`, which re-registered the item.
- NH `recv_index()` raises `NotImplementedError` because NH PLUG has no domestic index realtime channel.
- Kiwoom's realtime receiver exits on abnormal WebSocket closure so a caller can reconnect and resubscribe.

## [4.2.1.1] - 2026-12-11

### Fixed
- NH live and virtual domestic stock balances use the broker's remaining quantity so account holdings reflect recent executions. A full sale preserves zero, and a missing or invalid quantity fails the balance query.

## [4.2.1.0] - 2026-12-02

### Fixed
- DB account snapshots follow `CSPAQ03420` continuation pages and report complete holdings only after a valid terminal page. A confirmed empty account is distinct from missing or incomplete pages.
- NH integrated-order reconciliation exposes cancellation confirmation when the original order has zero remaining shares and its filled and canceled quantities account for the full order.

## [4.2.0.0] - 2026-12-02

### Added
- Common DB order notices subscribe to `IS0` and `IS1` and expose original and execution IDs, remaining quantity, and confirmed outcomes when present. NH common notices also subscribe to `d3` for order receipts. KIS publishes a public readiness event after receiving the notice subscription acknowledgement and decryption data.
- Kiwoom common order notices expose broker-reported cumulative quantity and amount separately from per-execution values.
- NH publishes `ORDER_NOTICE_READY` after both `d2` and `d3` acknowledgements and reports subscription errors and timeouts.

### Fixed
- Kiwoom virtual REST calls and OAuth use the official mock host.
- LS virtual account reads recognize the observed terminal empty-order replies from `t0425` and `CSPAQ13700`, and the final holdings page from `t0424` when its continuation flag is `0` and its cursor is empty. Verified against the LS virtual server.
- LS virtual `CSPAQ13700` accepts the observed `00136` reply when it contains a nonempty order list. A stored mock order reference was reconciled as filled against the virtual server.
- LS virtual reconciliation recognizes a confirmed cancel when the child reports zero canceled quantity and the original and child quantities establish that all shares left unfilled were canceled.
- NH cash buys recognize `00048` when a valid market order number is present. A reply without a usable order number leaves the submission outcome unknown.

## [4.1.0.0] - 2026-11-30

### Added
- KIS, LS, NH, Kiwoom and DB expose common limit orders, remaining-quantity cancellation, persistent order references,
  REST reconciliation, account snapshots and normalized order notices. Order and cancellation writes send at most once,
  with explicit outcomes for acceptance, rejection, local validation failure and unknown results.
- Synthetic LS virtual coverage verifies acceptance, partial fills, remaining-quantity cancellation and reconciliation
  after restoring the order reference. Broker simulator order responses are pending separate verification.

## [4.0.0.0] - 2026-11-23

### Added
- `get_realized_pnl(frdate, todate, code="")` and the `RealizedPnl` model: realized (sold) profit and loss for a period.
  Kiwoom (`ka10073`), KIS live (`TTTC8715R`), LS (`CDPCQ04700` trade history, sell rows only), NH (`tradingPnl`, period
  total per stock so `date` is `""`) and DB (`CSPAQ07800`) are supported; KIS mock (`KisV`) raises `NotImplementedError`. Verified against live accounts
  (read-only, 2026-11-19): Kiwoom, KIS and NH return rows and match the specs (Kiwoom and KIS `pnl` is net of fees and
  taxes; NH `pnl` is before the sell tax and `buy_price` is the book cost per share). LS and DB returned "no data" for the
  checked accounts, so their row mapping is still verified from the specs and mocked responses only.
- NH domestic stock execution notices (`d2`) are now delivered as `Trade` events with the broker's execution time and account number.
- `Price.acc_volume` exposes accumulated share volume on realtime domestic stock prices from KIS, Kiwoom, LS, NH and DB.

### Changed
- **Kiwoom `get_holds()` now uses `kt00018` (계좌평가잔고내역요청) and returns the same `Hold` fields as the other
  brokers**: `total` is the purchase amount and `eval` is the market value (`current price x qty`). Before, it used
  `kt00004` and put the market value (net of estimated costs) in `total` and the profit/loss in `eval`. Callers that
  read Kiwoom's `eval` as profit/loss must use `eval - total` instead. It also follows continuation pages, merges
  lines of the same stock (cash/credit), and raises `FinestockAPIError` for missing fields instead of filling 0.
- **Realtime account notices** use `recv_order_status(code=None, status=True)` on all providers. KIS accepts an HTS ID as `code` or uses `api.hts_id`.
  `recv_trade` now delegates to `recv_order_status`. Kiwoom callers that used `recv_trade(code)` for market ticks should use `recv_price(code)`.
  Custom `RealtimeProvider` implementations must implement `recv_order_status`.
- **Realtime domestic stock volume** uses `Price.volume` for the absolute per-execution share volume. Kiwoom, NH and DB callers that previously read
  accumulated shares from that field should switch to `Price.acc_volume`. `Price.volume_amt` holds accumulated traded value in the broker's response units.
  A missing or unparseable realtime volume or traded value is represented by `None`.

### Fixed
- Kiwoom account notice unsubscription sends `REMOVE` for channel `00` in its subscription group.

### Tests
- Mock WebSocket tests cover all five brokers from subscription to queued `Price` data, including distinct execution volume, accumulated share volume and traded value.

## [3.3.2.0] - 2026-11-10

### Fixed
- `Kis.get_investor` / `Kis.get_index_investor` KIS 실계정 실호출 검증 결과 긴급 패치:
  - **종목별 필수 파라미터 누락 보완**: 종목별(`FHPTJ04160001`) 요청 시 `FID_ORG_ADJ_PRC=""`, `FID_ETC_CLS_CODE=""` 누락으로 인한 KIS 서버 에러(`OPSQ2001`, `rt_cd != 0`)를 해결.
  - **종목별 응답 데이터 키 파싱 교정**: KIS 종목별 실응답 최상위 키 구조(`output1`: 요약 dict, `output2`: 일별 30행 list)에 맞추어 `output` 대신 `output2`를 우선 파싱하도록 수정.
  - **시장별 필수 파라미터 누락 보완**: 시장별(`FHPTJ04040000`) 요청 시 누락되었던 `FID_INPUT_ISCD_1`, `FID_INPUT_DATE_2`, `FID_INPUT_ISCD_2` 파라미터를 추가하고 코스피(`KSP`/`0001`), 코스닥(`KSQ`/`1001`) 구분 인자를 자동 주입.
  - **금액 단위 실측 환산 계수 교정 (천원 -> 백만원)**: 삼성전자(`005930`) 및 시장 수급 실호출 대조 결과, KIS 응답 거래대금(`*_pbmn`) 단위가 천원이 아닌 백만원 단위임을 확인하고 승수를 `* 1,000`에서 `* 1,000,000`으로 교정(표준 원 KRW 정수 변환).

## [3.3.1.0] - 2026-11-10

### Fixed
- `Kis.get_investor` / `Kis.get_index_investor` KIS 수급 API 재요청 3건 수정:
  - **코드 매핑 충돌 해결**: `Kis._resolve_index_code`에서 KIS 고유 코스닥 코드 `"1001"`이 코스피(`0001`)로 잘못 매핑되던 오류를 수정하여 `"1001"`이 코스닥으로 유지되도록 교정.
  - **금액 단위 환산**: KIS Open API(`FHPTJ04160001`, `FHPTJ04040000`)의 거래대금 필드(`*_pbmn`)가 천원 단위임을 반영하여 `* 1,000` 승수를 적용, 표준 **원(KRW)** 정수로 자동 환산.
  - **기간 완전성 및 연속조회**: 한 페이지(약 30거래일)를 초과하는 `frdate` 요청 시 `_fetch_pages`를 통해 `tr_cont` 및 `CTX_AREA_FK100/NK100` 키로 끝까지 연속조회하고, 중간 실패 시 잘린 결과를 반환하지 않고 `FinestockAPIError`를 발생시켜 계약 무결성 보장.

## [3.3.0.0] - 2026-11-09

### Added
- `MarketDataProvider.get_investor(code, frdate, todate)`와 `get_index_investor(code, frdate, todate)` 및 모델 `InvestorFlow`:
  - 종목별 및 시장·업종별 일별 외국인·기관·개인 순매수(금액[원], 수량[주])를 날짜 오름차순으로 조회한다.
  - 단위 통일: 금액은 항상 **원(KRW)** 정수로 표준화(증권사별 천원/백만원/억원 단위를 finestock 내부에서 자동 환산).
  - 부호 규칙: `순매수 = 매수 - 매도` (양수 순매수, 음수 순매도).
  - 시장 코드 자동 흡수: 코스피(`0001`/`1001`/`KOSPI`), 코스닥(`1001`/`2001`/`KOSDAQ`) 등 브로커간 코드 체계 차이를 finestock이 자동 흡수(`_resolve_index_code`).
  - Provider 지원:
    - `Kis` / `KisV`: 종목별(`FHPTJ04160001`), 시장별(`FHPTJ04040000`)
    - `Db` / `DbV`: 종목별(`/daily-investor`, 천원->원), 시장별(`/daily-investor-u`, 백만원->원)
    - `Kiwoom` / `KiwoomV`: 종목별(`ka10059`, 백만원->원), 시장별(`ka10051`, 억원->원)
    - `LS` / `LSV`: 종목별(`t1717`, 백만원->원), 시장별(`t1601`, 백만원->원)
    - `Nh` / `NhV`: 종목별(`/krstock/quote/v1/investor`), 시장별(`NotImplementedError`)
- `get_index` 지수 시세 활용 및 시장 코드 정규화:
  - `get_index` 조회 시 장중 당일(`todate`) 마지막 행의 `close`는 실시간 현재가로 반영되며, 직전 행의 `close`를 참조하여 전일 대비 및 등락률을 산출할 수 있다.
  - `get_index`에도 `_resolve_index_code`를 적용하여 코스피/코스닥 코드를 브로커 구분 없이 유연하게 호출할 수 있다.
- `Kis.do_order` / `KisV.do_order`에 KRX 애프터마켓(16:00~20:00) 전용 `order_type` 추가:
  - `"after_limit"`: KRX 애프터마켓 지정가 (`ORD_DVSN="41"`, `price > 0` 필수, 단가 `str(price)`)
  - `"after_best"`: KRX 애프터마켓 최유리지정가 (`ORD_DVSN="44"`, 단가 `"0"`)
  - `"after_first"`: KRX 애프터마켓 최우선지정가 (`ORD_DVSN="47"`, 단가 `"0"`)
  - KIS Developers 포털 주식주문(현금) API 명세 기준으로 코드를 확정했다. 기존 `None`/`"limit"`/`"market"` 동작은 유지된다.
- `ErrorCode.INVALID_REQUEST`: KIS 실계좌 애프터마켓 주문 거절 코드 `APBK3061`("[애프터마켓] 애프터 지정가/최유리/최우선 주문만 가능합니다.")을 분류한다(`result_unknown=False`).
- `Kis.do_order_cancel`, `Kis.do_order_modify`, `Kis.get_orderable`: 키워드 인자 `order_type`을 지원하여 정정/취소 및 매수가능조회 시에도 애프터마켓 호가 유형(`"after_limit"` 등)을 직접 지정할 수 있다.
- `Kiwoom`/`KiwoomV`, `Nh`/`NhV`에 `do_order_modify` 구현: 키움(`kt10002`), NH(`krstock/order/v1/modify`) 주식정정주문을 연동하고, `LS`·`Db`의 `do_order_modify`에도 `order_type`(`"limit"`/`"market"`) 옵션을 추가했다.
- `LS.get_orderable` / `LSV.get_orderable`: LS증권(구 이베스트) 현물계좌증거금률별주문가능수량조회(`CSPBQ00200`)를 연동하여 `Orderable`을 반환하는 매수가능조회를 구현했다 (`limit`/`market` 호가 유형 지원).
- 실시간 시세 구독(`recv_price`, `recv_orderbook`)의 거래소 선택(`exchange`) 확장:
  - `Kiwoom`/`KiwoomV`: 종목코드 접미사(`005930`: KRX, `005930_NX`: NXT, `005930_AL`: 통합)를 REG 요청에 자동 매핑하고 수신 데이터의 `exchange` 속성을 파싱하도록 지원.
  - `Nh`/`NhV`: 거래소별 TR 코드(KRX `oc`/`ob`, NXT `nc`/`nb`, 통합 `mc`/`mb`)를 매핑하고 수신 데이터의 `exchange` 속성을 파싱하도록 지원. REST `get_orderbook`에도 `exchange` 인자 호환 지원.
  - `Db`/`DbV`: TR 키 접두사 및 시장구분코드(KRX `"J "`, NXT `"NJN-"`, 통합 `"UJU-"`)를 매핑하고 수신 데이터의 `exchange` 속성을 파싱하도록 지원.
  - (LS/EBest는 실시간 웹소켓 TR 체계 분리로 인해 `_reject_exchange` / `NotImplementedError` 유지)

### Notes
- KRX 규정상 ETF·ETN은 애프터마켓 거래 대상이 아니므로 일반 주식만 주문 가능하다.
- KIS 모의투자(`KisV`)는 애프터마켓 세션(16:00~20:00)을 제공하지 않아 장종료 오류(`40580000`)로 거절될 수 있다.
- 조사 근거와 세부 내용은 `doc/KIS_AFTER_MARKET_ORDER_FINDINGS.md`에 기록했다.

## [3.2.1.0] - 2026-10-30

### Fixed
- `KisV`(모의)의 요청 사이 최소 간격 `_MIN_REQUEST_INTERVAL`을 1.0초로 올리고 `Kis`(실전)는 3.1.0.0의 0.3초로 되돌렸다(3.2.0.0은 둘 다 0.6초였다). 모의에서는 0.6초 대기로도 조회 직후의 정정·매도가 EGW00201로 실패했다. 이 간격은 조회·주문을 가리지 않고 같은 인스턴스의 모든 KIS REST 요청이 공유하므로 모의에서 연속 조회는 느려진다(30건 조회 약 30초). 공식 한도 문서는 확인하지 못했다: 웹 자료는 실전 초당 20건 안팎, 모의는 자료마다 1~5건으로 다르다. 주문·정정·취소는 `throttle=False`로 이 대기를 끌 수 있다.

### Notes
- REST `get_order_history`로는 체결 시각을 알 수 없다(KIS 모의 실측, 2026-10-30 정규장, 069500 1주). 호가에 걸어 둔 매수 주문의 응답 시각은 `ord_tmd`=`infm_tmd`=133943이었고, 체결은 그 뒤 15초 이상 지나(13:39:58에는 `tot_ccld_qty`=0, 13:40:04에 1) 일어났지만 체결 뒤에도 `infm_tmd`는 133943 그대로였다(10초 뒤 재조회도 같다). 정정으로 체결시킨 경우도 정정 주문의 `ord_tmd`와 `infm_tmd`가 같았다(133717). `stpm_efct_occr_dtmd`는 계속 빈 값이다. 따라서 `infm_tmd`는 체결 시각이 아니라 주문(접수) 시각이고 `OrderRecord`에 따로 노출하지 않는다. 체결 건별 조회 TR은 찾지 못했다. 체결 시각의 근거는 체결통보(`Trade.trade_time`)뿐이다. 부분체결(1주 주문이라 만들지 못함)은 확인하지 못했다.
- 모의 체결통보 WebSocket(`ops.koreainvestment.com:31000`)은 같은 시각에 접속이 간헐적으로 거부됐다(핸드셰이크 직후 연결 종료: 한 번은 접속·접수 통보 수신, 이어진 여러 시도는 실패). 그래서 지연 체결 통보의 `fields[11]`이 체결 시각과 같은지는 이번에도 **확인하지 못했다**. 접수 통보의 값(133437)은 `ord_tmd`와 같았다.
- 호출 간격 실측(모의, 주문 1주+취소 쌍을 `throttle=False`로 간격마다 5쌍): 0.3초에서 EGW00201 1회(10회 중), 0.5초·0.6초·1.0초는 각각 10/10 성공. 다만 기본 0.6초 대기로 `do_order_modify`와 `do_order`를 조회 직후 보냈을 때 EGW00201이 두 번 났고(조회가 끼면 한도에 영향을 줄 수 있다), 호출 사이에 1.5초를 두었을 때는 실패가 없었다. 같은 앱키를 다른 프로세스가 쓰고 있었는지는 알 수 없다.

## [3.2.0.0] - 2026-10-30

### Changed
- `Kis`/`KisV`의 요청 사이 최소 간격 `_MIN_REQUEST_INTERVAL`을 0.3초에서 0.6초로 올렸다. KIS 모의에서 변이 호출(`do_order`, `do_order_cancel`)을 직전 호출 0.3초 이내에 보내면 EGW00201(HTTP 500, `result_unknown=True`)이 났다(소비자 실측: 0.3초 1/2 성공, 0.6초·1.0초 각 4/4 성공). 변이는 재시도하지 않아 접수 여부가 불명이 되므로 기본 간격을 늘렸다. 실전의 한도는 확인하지 못했다. `throttle=False`로 이 대기를 끌 수 있다.

### Notes
- KIS 모의(`KisV`)는 NXT 주문을 받지 않는다: `excg_id_dvsn_cd="NXT"` 주문은 `41050000` "모의투자에서 대체거래소 서비스를 제공하지 않습니다."로 거부되고(2026-10-29 실측), NXT 현재가(`NX`)도 0.0이다. 모의 실측은 KRX 정규장 시간(09:00~15:30)에만 할 수 있다.

### Added
- `Trade.trade_time`(체결 시각, KST HHMMSS)과 `Trade.trade_time_source`(`"BROKER"`/`"RECEIVED"`): KIS 체결통보(`TRADE_FLAG.COMPLETE`)의 `fields[11]`(STCK_CNTG_HOUR)을 노출한다. 시각이 비었거나 HHMMSS가 아니면 수신 시각(KST)으로 채우고 `"RECEIVED"`로 표시하며 새 이벤트 `StreamEventKind.NOTICE_TIME_FALLBACK`을 낸다(`dropped_frames`는 늘리지 않는다). 체결이 아닌 통보는 두 필드가 빈 문자열이다. `order_time`은 그대로 두며 KIS에서는 주문 시각이 아니라 이 통보 시각 필드다. 통보에는 날짜가 없다. 모의 실통보 한 건(주문 직후 체결)의 위치·형식만 확인했고, 지연·부분 체결에서 값이 체결 시각과 같은지는 **실측하지 못했다**. REST `get_order_history`의 `order_time`(`ord_tmd`)은 주문 시각이며 REST로 체결 시각을 얻을 수 있다는 근거는 아직 없다.

## [3.1.0.0] - 2026-10-29

### Added
- `AccountProvider.get_orderable(code, price, order_type="limit")`와 모델 `Orderable`: 매수가능조회(`inquire-psbl-order`, 실전 `TTTC8908R`/모의 `VTTC8908R`, 공식 `koreainvestment/open-trading-api` `inquire_psbl_order` 예제 기준)로 주문가능현금·미수 없는 매수금액·수량(`orderable_amt`/`orderable_qty`, 주문 한도로 쓸 값)과 최대매수금액·수량을 돌려준다. KIS/KisV만 지원하고 다른 증권사는 `NotImplementedError`다. 조회 실패·필수 필드 누락·`limit`인데 price<=0은 빈 결과가 아니라 예외다. 모의 서버가 이 TR을 제공하는지는 **아직 실측하지 못했다**(`get_order_status`의 TR처럼 모의에 없을 수 있다).
- KIS/KisV `do_order`/`do_order_cancel`/`do_order_modify`에 키워드 전용 인자 `connect_timeout`·`read_timeout`(호출별 제한 초, 생략하면 `DEFAULT_TIMEOUT` (3, 10), 하나만 주면 나머지는 기본값, 0 이하는 `ValueError`)와 `throttle`(기본 True)을 추가했다. `throttle=False`면 직전 요청과 0.3초 간격을 맞추려고 자지 않는다(그 대신 EGW00201은 호출자가 간격으로 피한다). 연결 실패·TLS 오류·읽기 타임아웃·5xx는 계속 모두 `result_unknown=True`다(요청이 전송됐는지 예외 타입만으로 확정할 수 없다). 이 동작을 테스트로 고정했다.
- `ErrorCode.NO_HOLDING`·`ErrorCode.NO_OPEN_QUANTITY`·`ErrorCode.NOT_TRADABLE`: KIS 모의투자 장중 주문으로 확인한 `40240000`(보유 없는 매도)·`40330000`(정정/취소할 수량 없음)·`40070000`(매매불가 종목: 모의 서버에 시세가 없는 코드 주문)을 분류한다. 셋 다 `result_unknown=False`이고 이전에는 `UNKNOWN`이었다(`UNKNOWN`으로 분기하던 코드는 영향을 받는다). 같은 방법으로 확인한 `40030000`(호가단위 오류)·`40270000`(상/하한가 오류)도 `INVALID_REQUEST`로 분류한다(`result_unknown=False`).
- 토큰 만료 시각: `TokenResult.expires_at`과 `get_token_expires_at()`은 발급 응답의 `expires_in`(초)을 발급 직후 시각에 더한 유닉스 시간이다. 응답에 `expires_in`이 없으면 `None`이다(기본 `oauth()`를 쓰는 LS/EBest/KIS 계열만 채운다. KIS 실응답에 이 필드가 오는지는 실측하지 못했다). `set_access_token(token, expires_at=None)`으로 보관해 둔 만료 시각을 되돌려 넣을 수 있고, 주지 않으면 이전 만료 시각을 비운다.
- `get_order_history`를 LS/EBest/LSV(`CSPAQ13700`), Kiwoom/KiwoomV(`kt00007`), NH/NhV(`dailyOrderExecution`), DB/DbV(`CSPAQ04800`)에도 연동했다. 기존처럼 연속조회를 끝까지 따라가고, 페이지 중복·이어받기 실패·필수 필드 누락·조회 실패는 `FinestockAPIError`다. 응답 필드 대응은 공식 문서 기준이며 **실계정 응답으로는 확인하지 못했다**(KIS는 모의 실응답으로 확인).
  - LS·Kiwoom·NH는 TR이 주문일 하루만 받아서 주말을 뺀 날짜마다 호출한다(기간 31일까지, 넘으면 `ValueError`).
  - DB증권은 날짜 입력이 없는 TR이라 **당일만** 지원한다. frdate/todate가 오늘이 아니면 `NotImplementedError`다.
  - NH의 `order_num`은 통합주문번호(`itg_orr_no`)로, `do_order`가 돌려주는 시장주문번호(`mkt_orr_no`)와 같다는 근거가 없다. 주문 응답과는 종목·수량·가격으로 대조한다.
  - 서버가 주지 않는 값은 빈 문자열이다: NH·DB의 `order_time`, DB의 `name`. `rejected_qty`는 KIS 외에는 항상 0이다.

## [3.0.0.0] - 2026-10-28

### Breaking
**2.x에서 올릴 때 확인할 것**
1. 조회 호출(`get_price`, `get_ohlcv`, `get_balance`, `get_order_status` 등)을 `None`/`[]` 검사로 실패 처리하던 곳은 `try/except finestock.FinestockError`로 바꾼다. 인증 오류는 `FinestockAuthError`, 분류된 오류는 `exc.error`(`ErrorResponse`)에 있다.
2. `do_order_cancel`/`do_order_modify`의 반환을 `if result.ok:`로 판단하고 `result.order`/`result.error`를 쓴다. `result.error.result_unknown`이 True면 재전송하지 말고 `get_order_history`로 확인한다.
3. 코드에서 `TRADE_FLAG.CANCLE`을 `TRADE_FLAG.CANCEL`로 바꾼다(별칭 없음). 체결통보 처리에는 `TRADE_FLAG.REJECT`(주문 거부)를 추가한다.
4. 주문·취소·정정이 호출 제한 응답에도 재전송되지 않는다. 필요하면 `max_retries`를 직접 지정한다.
5. `pycryptodome>=3.15`가 필수 의존성이 되었다. 해시 잠금을 쓰면 잠금을 다시 만든다.
6. `Trade`에 마지막 필드 `orig_order_num`이 생겼다(기본값이 있어 기존 호출은 유지된다).

- `TRADE_FLAG.CANCLE`(철자 오류)를 `TRADE_FLAG.CANCEL`로 바꿨다. 별칭은 남기지 않으므로 `CANCLE`을 쓰던 코드는 `AttributeError`가 난다. 값(3)은 그대로다. 소스에서 `TRADE_FLAG.CANCLE`을 찾아 `TRADE_FLAG.CANCEL`로 바꾸면 된다.
- `do_order_cancel`/`do_order_modify`가 모든 증권사에서 `Optional[Order]`가 아니라 `OrderResult`를 돌려준다(`.ok`, `.order`, `.error`). 실패하면 `None`이 아니라 표준 오류가 담기며, 네트워크 오류·timeout·해석할 수 없는 응답도 예외 대신 오류로 돌려준다(LS 정정 포함). `error.result_unknown`이 True(네트워크 오류, 서버 오류 응답, 호출 제한)이면 처리 여부를 알 수 없으니 다시 보내기 전에 주문 내역을 조회해 확인한다. 이전 코드의 `if order:` 검사는 항상 참이 되므로 `result.ok`로 바꿔야 한다.
- 정정을 지원하지 않는 증권사(Kiwoom, NH)의 `do_order_modify`는 `None`을 돌려주지 않고 `NotImplementedError`를 낸다.
- KIS 취소·정정에서 `krx_fwdg_ord_orgno`가 비어 있으면 `None` 대신 `ValueError`를 낸다.
- `TRADE_FLAG.REJECT`를 추가했다. KIS 체결통보의 주문 거부(`RFUS_YN=1`)가 로그만 남기고 버려지던 것을 `REJECT` `Trade`로 큐에 전달한다(`trade_price`·`trade_qty`는 0). `TRADE_FLAG` 멤버를 모두 열거하는 코드는 새 값을 처리해야 한다.

- 조회 실패를 빈 결과로 바꾸지 않는다. LS·KIS·Kiwoom·NH·DB의 시세·잔고·보유종목·미체결 조회(`get_price`, `get_ohlcv`, `get_ohlcv_min`, `get_index`, `get_index_min`, `get_orderbook`, `get_balance`, `get_holds`, `get_order_status`, `get_stock_list`, `get_index_list` 등)는 증권사가 거부하거나 HTTP 오류·해석할 수 없는 응답이면 `[]`/`None` 대신 `FinestockAPIError`(인증 오류는 `FinestockAuthError`)를 낸다. 연속조회 중간 페이지의 실패도 앞부분만 돌려주지 않고 예외다. 빈 결과는 조회가 성공했는데 데이터가 없을 때만 돌려준다. 예외는 `get_price(regular_close=True)`에서 정규장 종가가 아직 없을 때의 `None`이다. 호출부의 `if not result:` 검사는 실패를 놓치게 되므로 예외 처리로 바꿔야 한다.
- 조회 실패 예외(`FinestockAPIError`)에 분류된 `ErrorResponse`가 `error` 속성으로 실린다. `ErrorResponse.from_exception()`이 이를 그대로 돌려주므로, 예외로 바뀐 실패도 `TOKEN_EXPIRED`·`RATE_LIMITED` 같은 공통 코드를 잃지 않는다(이전에는 모든 `FinestockAPIError`가 `SERVER_ERROR`로 분류됐다).
- Kiwoom `get_balance`가 계좌 응답 원본을 콘솔에 `print`하던 것을 없앴다.

### Added
- `Trade.orig_order_num`(기본 `""`) 추가. 정정·취소 통보는 새 주문번호를 받으므로 이 필드로 원주문과 잇는다. KIS는 원주문이 없을 때 `"0000000000"`을 주는데, 통보와 `get_order_history` 모두 이를 `""`로 정규화한다. 현재 KIS 체결통보만 채운다(LS는 기존대로 `order_num`에 원주문번호가 들어가고, 그 밖의 증권사는 빈 값).
- `ErrorCode.INSUFFICIENT_FUNDS`/`INSUFFICIENT_QUANTITY`/`NOT_PERMITTED` 추가. KIS 실계좌 주문에서 확인한 `APBK0952`(주문가능금액 초과)·`APBK0400`(주문가능수량 초과)·`APBK1497`(파생ETF 미신청 계좌)을 각각 분류한다. `ErrorResponse`에 증권사 코드·메시지가 그대로 남고, KIS 주문·정정취소 실패 로그도 `공통코드: 메시지 [증권사코드] 원본메시지` 형식이다.
- KIS 실시간 수신의 상태·오류 이벤트. `set_event_queue()`(`RealtimeProvider`에 추가, 시세 큐와 별개이며 등록하지 않으면 기존 동작 그대로)로 등록한 큐에 `StreamEvent`(`StreamEventKind`: CONNECTED, DISCONNECTED, HEARTBEAT_TIMEOUT, RECONNECTING, RECONNECT_FAILED, GIVE_UP, RESUBSCRIBED, GAP, PARSE_ERROR, NOTICE_ERROR, SUBSCRIBE_ERROR)가 들어간다. 해석하지 못해 버린 시세 프레임(PARSE_ERROR), 복호화·해석하지 못한 체결통보(NOTICE_ERROR, 주문 증거 유실 가능)와 거부된 구독은 로그뿐 아니라 이벤트로 알리고 `Kis.dropped_frames`로 센다. 레코드 건수와 필드 수가 맞지 않는 프레임도 PARSE_ERROR다. 다른 증권사는 `set_event_queue()`를 받지만 이벤트를 내지 않는다.
- `Kis.run(auto_reconnect=False, max_reconnects=5, reconnect_backoff=1.0, heartbeat_timeout=None)`: `auto_reconnect=True`이면 끊겼을 때 백오프(최대 60초)로 재접속하고 approval_key를 다시 받아 구독을 복원한 뒤, 끊긴 구간을 `GAP` 이벤트(`gap_start`~`gap_end`, KST)로 알린다 — 그 구간의 체결·호가는 호출자가 REST로 보충한다. 포기하면 `GIVE_UP`. `heartbeat_timeout`(초)은 그 시간 동안 아무 프레임(PINGPONG 포함)이 없으면 `HEARTBEAT_TIMEOUT` 후 끊긴 것으로 처리한다(기본은 끔).
- `ErrorResponse.result_unknown`: 요청이 처리됐는지 알 수 없는 오류(네트워크 오류, 서버 오류 응답, 호출 제한)인지 알려 준다.

### Fixed
- `KisV`(모의투자)의 웹소켓이 실전 포트(21000)로 접속하던 것을 모의 포트(31000, 공식 `kis_devlp.yaml`의 `vops`)로 바로잡았다. KIS 웹소켓은 실전·모의 모두 `ws://`(평문)만 제공한다.
- KIS 실시간 체결가의 `workday`가 비어 있으면 오늘 날짜로 대신하지 않고 파싱 실패로 처리한다(거래일과 달력일이 다를 수 있다).
- KIS/KisV의 `print` 출력(생성자 메시지, 주문·정정취소·잔고 응답 원본)을 없앴다. 응답은 민감 필드를 가린 `logger.debug`로만 남는다.
- KIS 모의투자(`KisV`) 체결통보를 버리던 문제를 고쳤다. 모의 서버는 공식 열 목록(26개)에서 `FILLER`·`CRDT_CLS`·`CRDT_LOAN_DATE`가 빠진 23개 필드를 보내는데, 26개 미만이면 `NOTICE_ERROR`로 버렸다. 종목명·주문가를 끝에서부터 읽어 23/26필드를 모두 받는다. 접수·정정·취소 통보처럼 주문가 필드가 비어 있으면 `CNTG_UNPR`을 주문가로 쓴다. 매수/매도(02/01), 정정취소(0/1/2), 접수/체결(1/2) 값은 모의 서버 실제 통보로 확인했다.
- KIS가 HTTP 500으로 내려보내는 확정 거절(`EGW02007` 모의 앱키 아님, `EGW02006`·`OPSQ0002` 모의 서버에 없는 TR)이 `SERVER_ERROR`/`result_unknown=True`로 분류되던 것을 각각 `AUTH_FAILED`/`INVALID_REQUEST`, `result_unknown=False`로 바로잡았다.

### Changed
- KIS `do_order`/`do_order_cancel`/`do_order_modify`는 호출 제한(EGW00201) 응답에도 다시 보내지 않는다(`max_retries=0` 기본). 조회는 지금처럼 최대 3회 재시도한다. 필요하면 `max_retries`로 켠다. 네트워크 오류·timeout은 어느 경우에도 재전송하지 않는다.
- 주문 호출이 제한에 걸렸을 때의 오류 메시지는 "다시 시도하세요"가 아니라 "접수 여부가 확정되지 않았으니 주문 내역을 조회해 확인하라"로 안내한다.
- `pycryptodome` 하한을 `>=3.15`로 명시했다.

### Added
- `AccountProvider.get_order_history(frdate, todate, code, order_flag, filled, order_num)`와 모델 `OrderRecord`: 기간의 주문과 누적 체결(총체결수량·금액, 잔량, 취소·거부, 체결평균가, 주문채번지점)을 조회한다. KIS만 지원하고(`inquire-daily-ccld`, 실전 `TTTC0081R`/`CTSC9215R`, 모의 `VTTC0081R`/`VTSC9215R`) 다른 증권사는 `NotImplementedError`다. 연속조회를 끝까지 따라가며, 페이지 중복·이어받기 실패·필수 필드 누락·조회 실패는 빈 값이나 빈 목록이 아니라 `FinestockAPIError`다. 기간이 3개월 이내/이전에 걸치면 `ValueError`(TR이 갈린다). 응답 필드명은 공식 예제의 컬럼 라벨 기준이며 실응답으로 확인하지 못했다.
- KIS `get_balance`가 보유 종목이 한 페이지를 넘으면 연속조회로 모두 모은다. 종목 중복·이어받기 실패는 `FinestockAPIError`다. 첫 페이지 조회 실패는 기존처럼 `None`이다.
- KIS `do_order(order_type=...)`: `"limit"`은 `price>0`이 아니면 `ValueError`, `"market"`은 가격을 무시하고 시장가로 보낸다. 생략하면 기존 동작(가격 0이면 시장가)이다.

## [2.4.0.0] - 2026-10-27

### Added
- KIS 실시간 체결가·호가 수신. `Kis.run()`/`stop()`이 웹소켓 프레임을 파싱해 `Price`(체결가)·`OrderBook`(10단계 호가)을 `set_data_queue()`의 큐에 넣는다. 서버의 `PINGPONG`에는 그대로 되돌려 응답한다. 체결통보(암호화)는 아직 처리하지 않는다.
- `RealtimeProvider.recv_price`/`recv_orderbook`에 키워드 전용 `exchange` 인자 추가. KIS는 통합(`H0UNCNT0`/`H0UNASP0`, 생략 시), KRX(`H0STCNT0`/`H0STASP0`), NXT(`H0NXCNT0`/`H0NXASP0`)를 고른다. 거래소 선택을 지원하지 않는 LS·Kiwoom·NH·DB는 None이 아닌 값에 `NotImplementedError`를 낸다.
- KIS 체결통보 수신. `recv_trade`로 구독하면 `run()`이 구독 응답의 key/iv로 AES-256-CBC 암호문을 복호화해 `Trade`로 큐에 넣는다(체결·접수·정정·취소. 거부 통보는 경고 로그만 남기고 넣지 않는다). 복호화에 쓰는 `pycryptodome`을 필수 의존성(`dependencies`, `requirements.txt`)에 추가했다. 환경에서 빠져 있으면 `recv_trade` 구독 전에 `FinestockAPIError`를 낸다.
- `OrderBook.exchange` 필드 추가(기본 None). KIS 실시간 호가는 어느 거래소(KRX/NXT/통합)에서 온 것인지 채운다.

### Changed
- KIS `recv_price`/`recv_orderbook`은 `exchange`를 생략하면 KRX가 아니라 통합(`H0UNCNT0`/`H0UNASP0`)을 구독한다. KRX만 받던 호출은 `exchange=QuoteExchange.KRX`를 넘겨야 한다.

## [2.3.1.2] - 2026-10-27

### Fixed
- `get_ohlcv_min` on days when the market runs an hour late (the CSAT day, e.g. 2025-11-13: open 10:00, closing auction 16:30): the regular-close handling added in 2.3.1.0 assumed the closing-auction bar is always 15:30. On those days KRX bars from 15:31 to 15:59 are ordinary continuous-trading minutes, but they were merged into the 15:30 bar (its volume ballooned), LS/NH relabeled the real 16:30 auction bar to 16:29, and the 16:35 (Kiwoom) / 16:40~16:59 (DB) after-close trades stayed separate. The closing-auction bar is now found per day from the data: the latest of 15:30 / 16:30 that has no bar in the five minutes before it (no continuous trading right before the auction). Verified 2025-11-13 Samsung KRX: LS, Kiwoom and DB all give 16:30 volume 6,599,847 and keep 29 bars between 15:31 and 15:59. A day without any closing-auction bar is left untouched (nothing is merged or invented). Regular days are unchanged. Known gap: DB unified bars for 2025-11-13 are stamped at :30 seconds (e.g. 10:00:30), so no closing bar is detected and nothing is merged there.

## [2.3.1.1] - 2026-10-27

### Changed
- `get_ohlcv_min` returns **only the `todate` session on every broker**. Kiwoom/KiwoomV (900 rows), NH/NhV (900) and DB/DbV (2000) used to append earlier trading days after the requested one, with the oldest day cut off mid-session (e.g. Kiwoom 2026-10-23 from 16:32). LS and KIS already returned a single day. Code that read the earlier days out of these calls must request each `todate` separately. `get_index_min` is unchanged.

## [2.3.1.0] - 2026-10-27

### Added
- `MarketDataProvider.get_holidays(first, last) -> List[HolidayInfo]`: domestic market calendar (개장일/영업일/거래일/결제일 per date, ascending, trimmed to `first`~`last`). New standard model `finestock.HolidayInfo` and `finestock.FinestockAuthError` (subclass of `FinestockAPIError`, raised for auth/token failures).
  - Supported by KIS only (`CTCA0903R`, `chk-holiday`, live). Pagination is handled internally: each page (~24 days) continues from the last `bass_dt` + 1 day. `is_open` (`opnd_yn`) is the only reliable open-market flag (Sundays showed `tr_day_yn=Y, opnd_yn=N`). KIS serves roughly 6 months ahead, so a later `last` returns the dates available.
  - Failures raise `FinestockAPIError` with a fixed message (no response body); an empty first page also raises instead of returning `[]`.
  - KisV (the API is live-only), LS/EBest/LSV, Kiwoom/KiwoomV, NH/NhV and DB/DbV raise `NotImplementedError`: no holiday/calendar TR exists in their API specs in `doc/`.

### Fixed
- `get_ohlcv_min` now returns the whole `todate` session on every broker. Verified 2026-10-26, Samsung (005930): LS unified/NXT 691 bars from 08:01 and KRX 621 from 09:01; DB unified 691 from 08:00; KIS 691/621/690 from 08:00/09:00/08:00.
  - LS/EBest/LSV: the server returns only the latest bars (unified 500 of 691, KRX 391 of 621) and sends no continuation key (`tr_cont: N`, empty `cts_*`), so the morning was silently missing. The call now continues recursively from the first bar's date/time until the day start (08:01) or no earlier bar is returned.
  - DB/DbV: `dataCnt=0` meant the server default of 400 bars (13:01~ only). Stock and index minute charts now request the maximum 2000 (`todate` plus earlier trading days in front).
  - KIS/KisV: the server repeats the day's first bar when asked for a time before the day start, which raised `pagination did not advance` on every full day. A repeat of only the earliest collected bar now ends pagination; other repeated pages still raise.
  - Kiwoom and NH were checked and need no change (one 900-row page covers a full day).

### Changed
- **Minute and daily charts are now returned oldest-first on every broker.** Kiwoom/KiwoomV, NH/NhV and DB/DbV `get_ohlcv_min` (and Kiwoom/DB `get_index_min`), and Kiwoom/KiwoomV, DB/DbV and KIS/KisV `get_ohlcv`/`get_index` were newest-first. Code that took `bars[0]` as the latest bar or reversed the list must be adjusted.
- **`get_ohlcv_min` bar times are now bar *start* times on every broker** (first bar 08:00 unified / 09:00 KRX, last bar 19:59). LS/EBest/LSV and NH/NhV used bar *end* times (08:01 ... 20:00), so their `time` values move one minute earlier. The closing-auction bar stays at 15:30 (it trades at 15:30:00, so it is 15:30 under either convention). Index minute charts are unchanged.
- **`get_ohlcv_min` merges after-close trades into the 15:30 bar** so the regular session always ends with the 15:30 bar. Brokers reported the same 15:40~15:59 closing-price (시간외 종가) trades differently: inside the 15:30 bar (LS/NH), as one 15:35 bar (Kiwoom) or as 15:40~15:59 minute bars (DB). KRX merges bars after 15:30 and before 16:00; NXT/unified merge only bars before 15:40, because NXT's after-market starts at 15:40. Open and close keep the 15:30 bar's values, high/low widen, volume and amount add up. Verified 2026-10-26, Samsung KRX: the 15:30 volume is 1,347,665 on LS, Kiwoom and DB (NH 1,347,664). KIS has no such trades (1,346,511). Unified: Kiwoom 1,347,680 vs 1,346,511 elsewhere (Kiwoom reports 1,169 shares at 15:35 that others do not).

## [2.3.0.0] - 2026-10-27

### Added
- `adjusted: Optional[bool] = None` (keyword-only) on `MarketDataProvider.get_ohlcv` and `get_ohlcv_min`: `True` requests adjusted prices (수정주가), `False` raw prices (원주가), `None` keeps each broker's default. Supported by Kiwoom/KiwoomV (`upd_stkpc_tp`) and KIS/KisV `get_ohlcv` (`fid_org_adj_prc`; default adjusted). Every other broker/method (LS/EBest/LSV, NH/NhV, DB/DbV, and KIS `get_ohlcv_min`) raises `NotImplementedError` for a non-`None` value instead of silently ignoring it. Kiwoom applies only corporate actions on or before `base_dt` (`todate`), so pass a `todate` after the event to see adjusted history (229200 on 2026-04-28: 20,415 raw, 20,391 adjusted with `todate=20260430`; KIS `get_ohlcv` gives 20,415 / 20,389).

### Changed
- Kiwoom/KiwoomV `get_ohlcv` (daily) now returns **adjusted prices by default** (`upd_stkpc_tp=1`), matching KIS, LS, NH and DB daily charts, which are all adjusted. It used to be raw. Pass `adjusted=False` for the previous raw prices. Kiwoom `get_ohlcv_min` stays raw by default (LS minute charts are raw too; NH and DB minute charts are adjusted), so minute defaults still differ by broker: set `adjusted` explicitly when you need one basis. Verified 2026-09-29 (458730, ex-date 9/29, 9/28 close): Kiwoom raw 14,440 / adjusted 14,405, LS minute 14,440 (daily 14,405), NH minute 14,404 (adjusted regardless of `todate`).

## [2.2.3.0] - 2026-10-27

### Fixed
- Kiwoom/KiwoomV `get_ohlcv_min` (`ka10080`) raised `ValueError` on every call and returned an empty `workday`. It now splits `cntr_tm` into `workday` (YYYYMMDD) and a 6-digit `time` (HHMMSS), strips the +/- sign from prices, skips empty placeholder rows, and sets `volume_amt` to 0 (the response has no amount field).

## [2.2.2.0] - 2026-10-23

### Added
- `Account.withdrawable` (출금가능금액, `Optional[int]`, default `None`). Populated for LS/EBest/LSV (`MnyoutAbleAmt`) and Kiwoom (`pymn_alow_amt`), NH (`drn_pbl_amt`), DB (`WthdwAbleAmt`) and KIS/KisV (`dnca_tot_amt`, same value as `deposit`).

## [2.2.1.0] - 2026-10-20

### Added
- NH `get_price(regular_close=True)` returns `price`/`close` from the response's `main_cls_prpr` (regular-session close; confirmed against Yahoo for 2026-10-20) and `None` while it is empty or 0. NH `get_ohlcv` and `get_ohlcv_min` still raise `NotImplementedError`.

### Changed
- KIS `get_ohlcv` now accepts `regular_close=True` (queries the KRX `J` market; KIS's KRX daily bars use regular-session values, e.g. 2026-10-16 Samsung close 215,500 = next day's `stck_sdpr`). KIS `get_price` and `get_ohlcv_min` still raise: KIS's current price/OHLC are on a through-20:00 basis even for `J`. LS `get_ohlcv` still raises: LS daily bars with `exchange=KRX` carry the 20:00 closing price (217,000 vs regular 215,500 for the same day), as does `t8410`.

## [2.2.0.0] - 2026-10-18

### Added
- `QuoteExchange` (`KRX`, `NXT`, `UNIFIED`) and an `exchange` argument on `get_price`/`get_ohlcv`/`get_ohlcv_min` for every broker. `Price.exchange` always records the exchange actually queried. KIS `get_ohlcv` no longer prints raw response rows.
- `regular_close=True` on `get_price`/`get_ohlcv`/`get_ohlcv_min` requests values as of the KRX regular-session close and forces `exchange=KRX` (combining it with NXT/UNIFIED raises `ValueError`). It is supported only where the broker API offers it: LS `get_price` returns `price`/`close` from the response's `krx_mcls_price` (KRX 정규종가) and `None` while that value is empty or 0 (open/high/low/volume are the KRX query values, and whether they include extended-hours trading is unverified). Every other call (LS daily/minute charts, and all KIS, Kiwoom, DB and NH price/chart calls) raises `NotImplementedError` before any request is sent.
- Interactive OAuth example with Provider selection and provider-prefixed `.env` credentials; missing credentials are reported before creating a broker API or sending a request.
- Standard error response: `ErrorResponse` carries a broker-independent `ErrorCode` and common message, plus the broker's HTTP status, error code, error message and redacted raw response. `api.request_token()` runs `oauth()` and returns a `TokenResult` (`token` or `error`), converting network/API exceptions too. Known KIS error codes are mapped; other brokers fall back to message keywords and HTTP status, and unmapped cases are `UNKNOWN` with the broker's details preserved. `oauth()` return values are unchanged (compatible addition).

### Changed
- **Default quote basis is now unified (`UNIFIED`)**: omitting `exchange` queries the integrated KRX+NXT quote for `get_price`, `get_ohlcv` and `get_ohlcv_min` (KRX before for KIS, Kiwoom, DB and LS; NH was already unified). Pass `exchange=QuoteExchange.KRX` for the previous basis.
- LS daily charts use the integrated chart TR `t8451` (`exchgubun` K/N/U, same fields as `t8410`), so LS daily charts now support NXT/UNIFIED. Not yet verified against the live or mock server.
- KIS `get_price` always uses the current-price inquiry (`FHKST01010100`); without `exchange` it previously derived the price from the daily chart. Not yet verified against the mock server for the integrated code.
- `get_ohlcv_min`'s `exchgubun` now defaults to `None` (legacy string codes such as `K`/`N`/`U`/`J`/`NX`/`UN` still work, but cannot be combined with `exchange`). NH `get_price`/`get_ohlcv` `market_cd` and DB `get_price` `market_div_code` also default to `None`; NH `market_cd` no longer coexists with `exchange`, and DB `market_div_code` values other than `J`/`NJ`/`UJ` (ETN `EN`, ELW `W`) are passed through unchanged.
- KIS `get_ohlcv_min` accepts `exchange` and `regular_close` positionally, matching the `MarketDataProvider` interface; `pw_data_incu_yn` and `fake_tick_incu_yn` stay keyword-only.
- **`do_order` returns `OrderResult` on every broker** (LS/EBest/LSV, KIS/KisV, Kiwoom/KiwoomV, NH/NhV, DB/DbV) instead of `Order` or `None`: `.order` holds the `Order` on success, `.error` a standard `ErrorResponse` on failure, and `.ok` tells which. Network/API exceptions during an order are converted into `.error`. `do_order_cancel`/`do_order_modify` are unchanged.
- DB integrated (`UJ`) daily charts report the NXT close rather than the KRX close (per DB securities' own example notes); use `exchange=QuoteExchange.KRX` for KRX closes.

### Fixed
- DB daily/minute charts read the volume from `CntgVol` or `AcmlVol` (the documented field is `CntgVol`, but the real daily chart response carries `AcmlVol`, which equals the day's volume), fixing a `KeyError` on daily charts.

### Migration
- Replace `order = api.do_order(...)` / `if order is None` with `result = api.do_order(...)`; use `result.order` (success) or `result.error` (failure) after checking `result.ok`.
- Code that relied on the old KRX default for `get_price`/`get_ohlcv`/`get_ohlcv_min` should pass `exchange=QuoteExchange.KRX`; `Price.exchange` is no longer `None` for default calls.

## [2.1.0.0] - 2026-10-02

### Added
- Select live or virtual trading with `create_api(provider, mode="live" | "virtual")`; legacy `*V` providers remain supported.

## [2.0.0.0] - 2026-10-01

### Added
- DB/DBV broker implementations and factory routing; stock/index lists and realtime subscription methods remain unimplemented. Live and mock server behavior requires separate verification.
- Local release preparation and PyPI publication tools, with isolated package checks and artifact/commit verification.
- KIS WebSocket subscription/unsubscription requests for prices, indices, order books and account notices; KisV uses H0STCNI9. Account subscriptions take an HTS ID. Includes offline request tests; reception, decryption and queue delivery remain caller-managed.
- LS/LSV/EBest order modification via CSPAT00701, returning the acknowledged new order number and side; includes mock stock-code prefixes and offline request/rejection tests.
- KIS `get_ohlcv_min` uses the date/time-based minute chart endpoint (`FHKST03010230`), automatically collecting the requested day across pages and returning deduplicated `Price` records in chronological order. Supports KRX/NXT/combined market selection and past-data/fake-tick flags; an optional time limits the upper bound; pagination errors do not return partial results. `volume_amt` preserves the API's cumulative trading value. Mock-server support remains unverified.

### Changed
- Package version now lives in `finestock/_version.py`; runtime and build metadata read the same dependency-free definition.
- Kiwoom/KiwoomV order and cancellation return `Order` on success and `None` on HTTP/business rejection, replacing raw dictionaries. Use `.order_num` instead of `['ord_no']`.
- Kiwoom uses `return_code` for success; malformed JSON or success without `ord_no` raises `FinestockAPIError`.
- LS/LSV/EBest `recv_trade` follows the async `(code, status=True)` signature. It remains unimplemented and logs a warning.
- LS stock lists accept `mrkt_tp` and preserve raw rows. LS index lists return response rows; list failure branches and KIS unsupported index lists return `[]`.
- Market/account/trading interfaces declare model return types; `Order.order_flag` is annotated as `ORDER_FLAG`.
- LS/KIS charts normalize numeric strings through `Price.from_values`.

### Tests
- Added offline KIS minute-chart tests for requests, parsing, date/time inputs, market selection, empty/error responses and inherited mock-domain routing.
- Added offline argument/async contract checks for all 11 providers and response tests for orders, rejections, malformed responses, master lists and numeric conversion.

### Migration
- For Kiwoom/KiwoomV orders and cancellations, check `result is not None` before accessing `result.order_num`; dictionary access such as `result['ord_no']` is no longer supported.
- Call LS/LSV/EBest `recv_trade(code, status=True)` with `await`. The method is still a stub and does not deliver trade notices.
- Do not assume KIS subscription requests provide a receiving loop or automatic queue delivery; receiving, parsing and account-notice decryption remain caller-managed.

## [1.0.1.0] - 2026-03-11

### Added
- Added `get_price(self, code)` method to `MarketDataProvider` interface and all broker implementations (`LS`, `Kis`, `Kiwoom`).
  - Fetches the current day's OHLCV data and returns it as a single `finestock.Price` object.

## [1.0.0.1] - 2026-03-06

### Changed
- **Structural Refactoring**:
  - Decoupled `APIFactory` to support lazy loading of broker implementations.
  - Split `IAPI` into segregated interfaces: `MarketDataProvider`, `RealtimeProvider`, `AuthenticationProvider`.
  - Deprecated `set_queue` in favor of `set_data_queue(queue)` which no longer requires a `threading.Condition`.
  - Standardized naming conventions (PEP 8):
    - Private methods now use single underscore `_` prefix.
    - Renamed `do_order_cancle` to `do_order_cancel`.

## [0.5.3.1]

### Fixed
- remove unused log
---


## [0.5.3.0]

### Changed
- `exchgubun` parameter to `get_ohlcv(self, code, todate="", exchgubun="K", cts_date="", cts_time="", tr_cont_key="")` for specifying the exchange (default: `"K"` for KRX)

### Fixed
- LS API recv_order_status error
---

---

## [0.5.2.1] - 2025.11.05

### Fixed
- LS API response parsing error(do_oder return None)
---

## [0.5.2.0] - 2025.05.15

### Added
- Introduce `def get_index(self, code, frdate="", todate="", cts_date="", tr_cont_key=""):`  
  ‒ Fetches minute-level INDEX data with optional continuation tokens.
- Introduce `get_ohlcv_min(self, code, todate="", exchgubun="K", cts_date="", cts_time="", tr_cont_key="")`  
  ‒ Fetches minute-level OHLCV data with optional continuation tokens.
---

## [0.0.0.0]

### Added
- 최초 릴리스: EBest OpenAPI 래퍼 기본 기능 제공

---ex) `get_realtime_data()` 메서드 지원

### Changed
- 기존 기능이 대규모로 변경되었을 때 기록하세요.
- ex) 내부 API 응답 포맷 변경

### Deprecated
- 앞으로 제거될 예정인 기능을 명시하세요.
- ex) `old_fetch_price()` 메서드 (v1.3.0에서 제거 예정)

### Removed
- 기능이 제거되었을 때 기록하세요.
- ex) `legacy_mode` 옵션 제거

### Fixed
- 버그 수정 내용을 기록하세요.
- ex) 날짜 필터링 시 경계값 오류 수정

### Security
- 보안 이슈 대응 내역을 기록하세요.
- ex) OAuth 토큰 누수 취약점 패치

---
