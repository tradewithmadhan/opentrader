# NSE (official charting API) plugin

A **data-only** OpenTrader plugin: symbols and historical OHLCV from the exchange's official charting API. No login,
no credential, no API key, and no live WebSocket. Charts refresh when you open them or scroll for older bars.

## What it serves

- **Symbols**: the full instrument master from `/v1/exchanges/allSymbols` (about 90,000 rows). Every row has an
  `exchange` field, but it is always `NSE` — including index and F&O rows — so this plugin exposes all rows under a
  single exchange, **`NSEAPI`**. The instrument `type` is decided from `type`, `instrumentType` and the symbol suffix:
  `stock`, `index`, `futures` or `option`. Series suffixes such as `-EQ` are removed, and common index names are
  shortened (e.g. `NIFTY 50` → `NSEAPI:NIFTY`). Search results carry that type.
- **History**: `/v1/charts/symbolHistoricalData` with a warmed browser session and a daily token derived from the
  instrument's scripcode. Direct intervals: `1, 5, 10, 15, 30, 60 minutes`, `1D`, `1W` and `1M`. One daily/weekly/monthly
  call reaches back to 1995 (~31 years, ~8,000 daily bars); 1-minute history is capped by the source at about 30 days.
- **Live updates (polling)**: no websocket. During NSE market hours (09:15–15:30 IST, weekdays) the plugin polls at each
  minute boundary (`:00` + 5 s) for every subscribed symbol. One history call fetches a 15-minute window; the newest five
  1-minute bars are emitted as separate `data.quote` messages, oldest first, so a late-published or skipped minute is
  backfilled at the chart's tail and a forming candle gets corrected on the next poll. Each quote carries the newest
  price/stamp; the newest one also carries the forming daily bar and previous close. The source itself publishes roughly
  one minute behind wall clock; the plugin cannot remove that lag, only stop losing bars. The poll schedule and
  history windows use the app's server-synced clock (`plugin.clock`), not the PC's clock, so an unsynced computer
  cannot shift the boundary or ask for the wrong session.
- **No watchlists / indicators**: this plugin does not push `data.watchlists` or `data.scripts` to the app.
- **Call budget**: history requests are paced to **50 calls/second**; the master is fetched once a day. A rate-limited
  response (`401/403/429`) rewarms the session once, then answers with the transient `-32005` code so the app retries.
- **No trading**: the manifest provides only `datafeed`; order calls answer “not supported”.
- **Watchlists**: the NSE event-calendar, board-meeting, price-band and listing reports are reused from the shared
  report module. They need no credential.

## Install

Build on Windows:

```powershell
cd plugins\nse_api
python build.py release
```

Install `dist/nse-api-0.1.8.zip` in **Settings > Plugins > Install from file**. Development build:

```powershell
python build.py dev
```

Install `dist/nse-api-dev.zip`, then run `python plugin.py` from this folder; the app writes the connection file.

## Settings

There is **no credential setting**. The remaining settings are optional: a quote-rate budget (unused without a
stream), toast position, a remote scripts/watchlists folder URL, its poll interval, and log switches.

## Verification

```powershell
cd plugins\nse_api\tests
python -m unittest test_end_to_end
```

The suite runs against a local fake of the charting API — no network access, no orders.
