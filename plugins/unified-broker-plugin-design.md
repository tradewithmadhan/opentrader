# Unified Indian Broker Plugin — design document

Status: **design only, not implemented**. Nothing in this document changes running code.
Branch: `sample-web-clean`.
Drafted: 29/11/2026.

## 1. Goal

One OpenTrader plugin that can serve market data and trading for several Indian brokers through a
single internal interface. Adding a broker means writing one adapter, not another plugin's worth of
protocol plumbing, symbol handling, error mapping and account code.

**Phase 1 (this plan): one broker at a time.** The plugin supports many brokers in code, but a
single broker is selected in Settings and that one account supplies both data and trading. There is
no account manager and no routing between brokers yet — the user changes the selected broker and
reconnects to switch.

**Phase 2 (later plan): several brokers at once.** The code is already adapter-based, so the later
step adds account selection, a data-plane choice and simultaneous connections. That is deliberately
out of scope for phase 1.

### Non-goals (phase 1)

- Not simultaneous multi-broker accounts — that is phase 2.
- Not a replacement for the app's built-in data providers or its gateway.
- Not a self-hosted trading platform, and no new server process: this is one plugin executable
  started by OpenTrader, speaking `plugins/PROTOCOL.md` directly.
- Not a rewrite of the shipping plugins during the refactor — they stay working until the unified
  plugin passes their tests.

### Prior art

`marketcalls/openalgo` implements a comparable idea for its own self-hosted platform: many broker
plugins behind one normalized `/api/v1` REST contract, with per-adapter optional capabilities.
That project owns the server, the credentials database and the client SDKs. We borrow the **idea**
(the adapter boundary, capability declarations, normalized shapes) but our consumer is OpenTrader's
plugin protocol, so there is no REST server, no React frontend and no SDK layer here. Do not confuse
this design with our existing `plugins/openalgo`, which is a client of a user's OpenAlgo server.

## 2. Constraints from the OpenTrader plugin protocol

These decide the shape of the design; they are not negotiable from inside a plugin.

| Constraint | Consequence |
|---|---|
| `data::set_exchanges` maps **one plugin per exchange** (`mod.rs:451-467`) | In phase 1 the selected broker owns its exchanges outright; no arbitration between brokers is needed. Phase 2 must choose one data account per exchange. |
| `broker.state` already has `accounts`, `account` and `broker.selectAccount` | Phase 1 reports a single account and does not route between brokers. Phase 2 can use the existing account manager without an app change. |
| Settings are flat `key: value`; `password` fields live in the app's credential store and a plugin cannot write that store | Phase 1 keeps one broker's token in the plugin data folder (`OPENTRADER_PLUGIN_DATA`) with restrictive permissions; a pasted credential can still be a password setting. Phase 2 needs a per-account store. |
| `plugin.prompt` + `plugin.promptAnswer` / `plugin.promptDone` | Interactive broker logins (browser OAuth, TOTP, one-time codes) can be driven from the plugin. |
| `plugin.clock`, `data.serverTime`, `plugin.toast`, `data.symbolInfoChanged`, `data.watchlists`, `data.events` | Already available for clock sync, notices, cache invalidation, lists and corporate actions. |
| Error codes `-32004` (final), `-32005` (transient/BUSY), `-32602` (bad params), `-32601` (unknown method) | Every adapter error must map to one of these; "unsupported" must never look like transient. |
| One executable, standard library only, built with PyInstaller | No broker SDK dependency; adapters use `http.client`/`ssl` and their own small WebSocket clients (as `fyers_ws.py` already does). |

## 3. Architecture

```
OpenTrader (plugin protocol: configure, data.*, broker.*, prompts, toasts)
                    |
                    v
+---------------------------------------------------------------+
| Plugin core                                                   |
|  protocol gateway (hello / requests / notifications / logs)   |
|  selected broker (phase 1) / account registry (phase 2)        |
|  canonical symbol registry (app symbol <-> adapter symbol)    |
|  normalizers: quote, bars, depth, order, position, funds       |
|  error/rate-limit policy + capability negotiation             |
|  master cache, day-stamped prune, watchlists, corporate events |
+---------------------------------------------------------------+
        |                |              |             |
        v                v              v             v
  ZerodhaAdapter   FyersAdapter   ShoonyaAdapter  DhanAdapter ...
  auth + REST + WS  auth + REST + WS  ...             ...
```

The core never imports a broker SDK and never knows a broker URL. Each adapter owns its transport
and its login flow, and returns protocol-shaped data to the core.

### Phase 1: one selected broker

A `broker` setting selects which adapter is active. The plugin owns that broker's exchanges, and
**all** data and trading go through that one adapter and one account: quotes, history, search,
orders, positions and funds. Changing the broker is a settings change followed by a reconnect;
the plugin stops the old adapter and starts the new one. There are no two planes to reconcile.

`broker.state.accounts` contains one entry for that account. `broker.selectAccount` is accepted but
is a no-op in phase 1.

### Phase 2: two planes, kept separate (later)

- **Trading plane** — the account selected through `broker.selectAccount`. All orders, positions,
  funds and events go there.
- **Data plane** — one active account per exchange, chosen in settings. Quotes, history, depth and
  search come from it.

This separation is what will make "Zerodha connected, FYERS connected" possible later without the
app asking two plugins for the same NSE symbol. It is not built in phase 1.

## 4. Common adapter interface

Every adapter implements the same method set. Missing functionality is declared, not faked.

| Method | Purpose |
|---|---|
| `capabilities()` | Flags and lists: depth, GTT, OI series, seconds history, bracket orders, product types, order types, holdings, modified orders, portfolio convert. |
| `authenticate(account)` | Perform the broker's login; return a token and its expiry, or open an interactive flow through `plugin.prompt`. |
| `get_profile(account)` | Account identity and name for `broker.state.accounts`. |
| `get_instruments(account, segment)` | Download/parse the broker's instrument master into canonical rows. |
| `get_quote(account, symbol)` | One-shot LTP/quote (used as a fallback and for validation). |
| `get_history(account, symbol, resolution, from, to)` | Candles in protocol shape. |
| `subscribe(account, symbols, mode)` | Open/refresh the live stream; deliver ticks and depth to the core. |
| `place_order(account, order)` | Normalized order in, normalized `id` out. |
| `modify_order(account, id, changes)` | Same contract for edits. |
| `cancel_order(account, id)` | Same contract for cancellation. |
| `get_positions(account)` / `get_holdings(account)` | Normalized position/holding rows. |
| `get_funds(account)` | Normalized balance, margin used/free, realized/unrealized. |
| `normalize_symbol(adapter_symbol)` / `broker_symbol(canonical)` | Symbol mapping both ways. |
| `map_error(broker_error)` | Broker error → protocol code and a user-readable message. |

Capabilities are checked by the core **before** a request reaches an adapter. An unsupported
operation returns a protocol error the app treats as final (never `-32005`), ideally `-32601` with
a message the user understands, or a `-32004` for a symbol the adapter cannot serve.

### Example order flow

App sends:

```json
{"ticker": "NIFTY26DEC26000CE", "side": "buy", "type": "market", "qty": 65}
```

Core resolves the one active broker, converts the canonical ticker to that broker's symbol, calls
`place_order`, and converts the broker's reply back to `{id, events}` in protocol shape. Every
adapter receives the same input; only the wire parameters differ. In phase 2 "active broker" becomes
"the account selected for trading".

## 5. Symbol model

This is the highest-risk area and gets its own layer.

- **Canonical symbol**: `EXCHANGE:SYMBOL`, the form OpenTrader puts on a chart and in `data.subscribe`.
- Each adapter keeps a day-stamped instrument master and exposes `broker_symbol(canonical)` and
  `normalize_symbol(broker_symbol)`. The core never constructs a broker symbol itself.
- Known divergence to handle centrally: some brokers include a series suffix (`-EQ`, `-INDEX`)
  and others do not; one broken conversion in an earlier plugin made every history and quote
  request invalid. Adding aliases for both forms is a compatibility feature, not a special case in
  each adapter.
- Continuous futures (`<ROOT>1!`) are built by the core from the data account's F&O master, using
  the adapter's expiry/lot/tick fields, and carry `tradeTicker` so the ticket trades the front
  contract.
- Symbol info is composed: core supplies session, price scale, intervals and history depth;
  the adapter supplies type, lot, tick, expiry, ISIN and any extra fields it can source.

## 6. Accounts and credentials

**Phase 1** keeps this deliberately small:

- One broker is selected in settings; `broker.state.accounts` has a single entry for its account.
- `broker.selectAccount` is accepted but does not switch anything.
- That broker's token is stored in the plugin data folder with restrictive permissions; a pasted
  token or app secret can still be a password setting.
- The selected broker's credentials are re-read when the broker changes; credentials of other
  supported brokers are not kept loaded.

**Phase 2** adds the registry and routing:

- `broker.state.accounts` lists every configured account with its broker and a stable id.
- `broker.selectAccount` switches the trading plane; `broker.state` immediately reports the new
  account and its books.
- Tokens are stored per account in the plugin data folder. Secrets entered for extra accounts
  cannot be round-tripped through the app's credential store, so the README must say so plainly.

For both phases:

- Interactive logins use a loopback listener and `plugin.prompt`, as the FYERS adapter already
  does. Pasting a token/OTP uses `plugin.prompt` with `input: "text" | "password"`.
- A refused token triggers exactly one re-login; failures are toasted and logged, never retried in
  a tight loop.

## 7. Normalization and error policy

| Area | Rule |
|---|---|
| Quote | `ticker`, `time` (app clock), `price`, `bid`, `ask`, `prevClose`, `minute` and `day` bars; non-positive prices are dropped so a closed-market sentinel cannot draw a wick to zero. |
| Bars | `[time, o, h, l, c, v]`, timestamps aligned to IST midnight for daily bars and to the broker's clock grid for intraday; zero-OHLC rows dropped; per-adapter request caps applied by the core. |
| Orders | Normalized `side` (`buy`/`sell`), `type` (`market`, `limit`, `stop`, `stopLimit`), `qty`, `duration`, `product`, `limitPrice`, `stopPrice`. |
| Events | `broker.event` kinds `placed`, `modified`, `cancelled`, `rejected`, `filled`; every event names its account and ticker. |
| Errors | Network/5xx/429 → `-32005`; bad symbol/invalid parameter → `-32004`/`-32602`; unsupported operation → `-32601`; authentication failure → re-login once, then a clear message. |
| Rate limits | One token-bucket per adapter, tuned to that broker's published limits; 429 backoff honours `retry-after` headers where present. |

## 8. Testing

- Each adapter gets an in-process fake of its HTTP/WebSocket surface, like the existing
  `plugins/fyers/tests/fake_fyers.py` and `plugins/zerodhaenctoken/tests`.
- A shared conformance suite runs the same cases against every adapter: authenticate, master load,
  symbol round-trip, quote, bars, place/modify/cancel, funds/positions, error mapping, capability
  flags.
- The **existing suites stay unchanged** as regression tests during migration: 120 Zerodha tests
  and 20 FYERS tests must still pass when those brokers run through the new core.
- Frame-level tests (like the HSM frame tests) stay with the adapter that owns the protocol.

## 9. Migration phases

1. **Extract the core** from the two working plugins: protocol gateway, symbol registry,
   normalizers, error/rate policy. No behaviour change. Existing suites still green.
2. **Port Zerodha and FYERS as the first two adapters.** They exercise very different auth
   (pasted token vs browser OAuth) and very different live feeds (JSON ticker vs binary HSM),
   which is exactly the range the interface must support.
3. **Wire the selected broker into settings.** Changing it stops the old adapter, starts the new
   one, and refreshes symbol info. Only one broker is live at any time.
4. **Add further adapters** (Shoonya, Flattrade, Dhan, Angel One) one at a time, each with its
   fake and conformance run. Selecting one still uses a single broker at a time.
5. **Cut over** users from the single-broker plugins only after the unified plugin has matched
   their behaviour on live data.

### Phase 2 (later, not in this plan)

6. **Multiple brokers simultaneously** — account registry, `broker.selectAccount` routing, a data
   account per exchange, and per-account token storage. Reuse the adapter interface unchanged.

## 10. Risks and open questions

- **Credential strength**: per-account secrets in the plugin data folder are not in the app's
  credential store. Whether that is acceptable, or whether the app should gain an API for plugins
  to store secrets, is a decision for the maintainers.
- **Exchange ownership**: avoided in phase 1 because only one broker is active. Phase 2 must make
  the data account per exchange explicit in settings; silent "last connected wins" would confuse.
- **Capability drift**: a broker can change its API; capability flags must be re-checked on each
  connection, not cached forever.
- **Seconds history**: currently unresolved even in the single-broker plugin; the unified core
  should not promise it as a capability until a broker adapter can actually answer it.
- **Binary feeds**: each new adapter with a binary WebSocket is a porting effort comparable to
  `fyers_ws.py`; REST polling is the safe fallback for a first version of any new adapter.

## 11. Decisions needed before implementation

1. Confirm phase 1 scope: one selected broker at a time, with multi-broker as a later phase.
2. Is plugin-data-folder storage for that broker's token acceptable (it is already used by FYERS)?
3. Which two brokers are the first adapters after Zerodha and FYERS?
4. Should this be a new plugin folder, or a gradual merge into an existing one?
5. Phase 2 decision, deferred: simultaneous brokers, and whether the app needs a plugin secret
   store API.

No code changes are proposed by this document.
