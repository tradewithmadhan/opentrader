# OpenTrader plugin: FYERS

Market data and trading from a FYERS v3 account in OpenTrader: NSE, BSE and MCX symbols, daily instrument
masters, history, live quotes from the public REST endpoint, funds, positions, orders and executions. One Python
file, standard library only.

## Setup

1. Create an API app in the FYERS developer dashboard. Register this exact redirect URI:
   `http://127.0.0.1:5000/fyers/callback` (change both the app registration and the plugin setting if you use another
   port).
2. Install the release zip with **Install from file**, then open **Settings → Plugins → FYERS**.
3. Fill in **App ID**, **App secret** (a password setting, kept in the system credential store), **Redirect URI** and
   the **Exchanges to serve** (`NSE,BSE,MCX`).
4. The plugin opens your browser for the FYERS login. Approve it there; the dialog closes and a toast confirms the
   token was saved. The token is kept in this plugin's data folder (`OPENTRADER_PLUGIN_DATA`) and expires daily —
   a refused token starts a new browser login automatically.

Logs and caches live in the plugin's own data folder. The instrument masters are refreshed once a day and older
day-stamped files are removed.

## What works

- **Data**: search across the daily masters, symbol info (session, tick size, lot, ISIN, expiry), history with the
  API's per-request caps, live quotes with forming minute and day bars, five-level depth for the order ticket's
  ladder, and the app's server clock. Live ticks come from FYERS' binary HSM socket (ported to the standard
  library); the REST quote poll is only its fallback while the socket reconnects.
- **Trading**: funds, positions, order book and trade book; place, modify and cancel orders; close a position.
  Order types: market, limit, stop and stop-limit; product MIS/CNC/MARGIN.
- **Toasts**: connection, master readiness and broker connection.
- Failed REST calls use the transient error code, so the app retries after an outage; rate limits back off too.

## Current limits

Company logo, sector and industry are not supplied — the symbol masters do not carry them. The binary socket is
port-based and needs the browser login to have succeeded; a refused token starts a new login.

## Build

```
python build.py dev       # dist/fyers-dev.zip (manifest only; run python plugin.py from this folder)
python build.py release   # dist/fyers-<version>.zip (PyInstaller one-file executable)
```

## Test

```
python tests/run_all.py
```

The tests run against an in-process fake of the REST API: no credentials, no live orders, no internet.
