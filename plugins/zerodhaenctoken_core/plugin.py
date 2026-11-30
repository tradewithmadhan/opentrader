#!/usr/bin/env python3
"""OpenTrader plugin: Zerodha Kite personal API with enctoken — market data over REST + WebSocket.

Phase 1 (this file): datafeed only — the instrument master, search, history and live ticks. Trading is added
later. The enctoken is the cookie from a logged-in kite.zerodha.com session; it goes in a masked setting and is
never logged. Kite's REST quote endpoints need an OAuth key, so every live price here comes from the Kite ticker
over wss://ws.kite.trade, exactly as broker/zerodhaenctoken does in OpenAlgo.

The connection layer at the bottom is OpenTrader's plugin template, unchanged, except that requests run on their
own threads and the source locks only the state each one touches (a slow history call must not hold up ticks).

Run it:
  - during development:  python plugin.py           (reads the connection file the app writes, see README)
  - when installed:      the app starts the built executable and passes the connection in the environment.
"""
import base64
import csv
import email.utils
import gzip
import hashlib
import http.client
import io
import json
import os
import queue
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import nse
from kiteenctoken import (ALL_EXCHANGES, AuthError, CHUNK_DAYS, DEFAULT_API_URL,
                         DEFAULT_EXCHANGES, DEFAULT_MASTER_URL, DEFAULT_WS_URL, HISTORY_DAYS_MAX,
                         HISTORY_PATH, HOUR_INTERVALS, INDEX_EXCHANGES, INTERVALS, KINDS,
                         KITE_API_HOST, KITE_ORIGIN, KITE_REFERER, KITE_VERSION, KITE_WEB_HOST,
                         KiteBrokerMixin, MASTER_CACHE_VERSION, MAX_DAILY_PAGES, NSE_INDEX_NAMES,
                         BSE_INDEX_NAMES, GLOBAL_INDEX_NAMES, PluginError, PROFILE_PATH,
                         SECOND_INTERVALS, SERVED_INTERVALS, divisor_for_exchange,
                         num, parse_master_csv,
                         BROWSER_HEADERS, BROWSER_UA, ZerodhaWS)
from companymeta import CompanyMetaMixin
from nse import NseDataMixin, PRICE_BAND_POLL_SEC

# This machine's IPv6 path to Kite can stall for ~40 s while IPv4 answers in ~20 ms. Browsers try both
# addresses in parallel; http.client takes the first getaddrinfo answer. Prefer IPv4 for every HTTP call
# the plugin makes (Kite REST/master, NSE reports, company profiles), falling back if a host has no A record.
_original_getaddrinfo = socket.getaddrinfo


def _ipv4_first_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    try:
        return _original_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
    except socket.gaierror:
        return _original_getaddrinfo(host, port, family, type, proto, flags)


socket.getaddrinfo = _ipv4_first_getaddrinfo

PLUGIN_ID = "zerodha-enctoken"
PLUGIN_VERSION = "0.7.8"
# Plugin API 12: 3 = password settings / data folder / prompts / provides, 4 = data.watchlists,
# 5 = data.events, 6 = extra series (OI) and instrument values (fields), 7 = broker pages (Holdings),
# 8 = data.symbolInfoChanged, plugin.toast and data.scripts, 9 = tradeTicker (continuous futures),
# 10 = script syminfo fields, 11 = quote bid/ask, 12 = the app's server clock and our server time.
API = 12
DEV_CONNECTION_FILE = "OpenTraderPlugins/zerodha-enctoken-dev.json"

TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")


# Kite's instruments master and personal API carry no logo, sector or industry. The company-info service used by
# the app's OpenAlgo plugin fills those in for cash equities; a failed lookup is cached briefly and never fails
# symbol_info. Tests point this at their fake server.
COMPANY_API = "https://api.dharun.dev/v1"  # logos only; company details come from the published metadata JSON
# One bulk file of company names, sectors and industries (the per-symbol API is no longer used for details).
# A raw URL: the GitHub "blob" page serves HTML, not JSON.
COMPANY_METADATA_URL = ("https://raw.githubusercontent.com/dharunashokkumar/api.dharun.dev/main/"
                        "data/logos/metadata.json")
# NSE's official listing lists carry a DATE OF LISTING per symbol, used to cap how far back the app asks for a
# symbol that has not existed that long. The SME file has slightly different headers and 2-digit years.
NSE_EQUITY_LIST_URL = nse.REPORTS["equity"]
NSE_SME_LIST_URL = nse.REPORTS["sme"]
# How far back the app may scroll, per bar family. This is the `history` value returned from data.symbolInfo;
# it is NOT the per-request Kite chunk size (CHUNK_DAYS in kiteenctoken.py).
#
# OpenTrader caches this per symbol and clamps EVERY data.bars request, including older scroll pages, in
# reachable() (src-tauri/src/plugins/data.rs): from = max(from, now - depth); a page entirely older than that
# returns no bars at all. So these numbers are the plugin's answer to "how much history does this source have?".
#
# _history_depth() takes min(here, days since the symbol's NSE listing date), so a recently listed stock gets a
# small depth and cannot make the app ask for years before it existed. Symbols without a listing row use these
# maxima directly.
#
# Kite's personal API serves day bars back to at least 2000 (verified), so 10950 days (~30 years) covers it.
# Both families use the same 30-year ceiling, so `history` is simply "days since listing, capped at 30 years"
# for every timeframe. Minute bars were verified back to at least Jan 2024; Kite documents no exact floor and
# may have no minute data in the early years. Declaring the same depth as days means the app will allow the
# scroll-back attempt all the way to the listing date; where Kite has no minute candles the page comes back
# empty and the chart shows its history-end marker. That is preferred here over an artificial 10-year stop.
# Week/month charts use the day family; 3m..240m charts use the minute family.

# Plugin API 4/6 extension points. A sample blue-chip list plus the master's NSE/BSE indices are offered as
# watchlists; replace or extend these with your own lists, and add extra fields or series you can source here.
SAMPLE_BLUE_CHIPS = ("RELIANCE", "TCS", "INFOSYS", "HDFCBANK", "ICICIBANK", "SBIN", "BHARTIARTL", "ITC",
                     "KOTAKBANK", "LICI", "LT", "HCLTECH", "ASIANPAINT", "MARUTI", "TITAN", "ULTRACEMCO",
                     "SUNPHARMA", "BAJFINANCE", "NESTLEIND", "WIPRO", "ONGC", "TATAMOTORS", "ADANIENT",
                     "M&M", "TATASTEEL", "JSWSTEEL", "POWERGRID", "NTPC", "COALINDIA", "DRREDDY")
EXTRA_FIELDS = []   # more {"name":…, "value":…} instrument values, added to every symbol's fields
EXTRA_SERIES = []   # more extra series names, added to every symbol's series (serve <ticker>_<name>)
# A sample extra series: five values in one bar's OHLCV slots, read by CustomOne_5Values with one request.security.
# Declared only for these symbols so a stray <symbol>_CUSTOMONE on another symbol gets no made-up numbers.
CUSTOMONE_SYMBOLS = {"NSE_INDEX:NIFTY"}
CUSTOMONE_NAME = "CUSTOMONE"
# NSE's live price-band-hitter list becomes a watchlist, refreshed on this cadence.

# A brief empty broker.watchQuote/watchDepth is ignored: the app re-sends the watch on each chart switch, and
# dropping full mode for that instant floods Kite with mode frames and blanks the ticket's bid/ask.
WATCH_GRACE_SEC = 1.5
# The app re-asks data.events after an hour. Re-check the source on that cadence so a new or cancelled corporate
# action can be pushed with data.eventsChanged instead of waiting for the next day's cache rollover.
# Kite's corporate-actions endpoint refuses ranges over 1095 days, so walk it in 3-year chunks from this year.

# Plugin-provided scripts (data.scripts, API 8).
SCRIPT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MAX_SCRIPTS = 50
MAX_SCRIPT_SOURCE = 512 * 1024
TOAST_POSITIONS = ("top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right")


# A Kite ticker connection carries at most 3000 instruments. The app can subscribe more (a large watchlist plus
# charts and alerts), so keep the set within the broker's limit instead of losing the whole stream.

# Regular session in the market's clock. Indices follow their cash segment.
SESSIONS = {
    "NSE": "0915-1530", "BSE": "0915-1530", "NFO": "0915-1540", "BFO": "0915-1530",
    "NCO": "0915-1530", "CDS": "0900-1700", "BCD": "0900-1700",
    "MCX": "0900-2330", "GLOBAL_INDEX": "0000-2359:23456",
}

def ist_midnight(ts):
    """Epoch seconds of `ts`'s trading day's midnight in IST (a daily bar's start)."""
    day = datetime.fromtimestamp(ts, TZ_IST).date()
    return int(datetime(day.year, day.month, day.day, tzinfo=TZ_IST).timestamp())



def local_app_data():
    if sys.platform == "win32":
        return os.environ["LOCALAPPDATA"]
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support")
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def plugin_data_dir():
    env = os.environ.get("OPENTRADER_PLUGIN_DATA")
    return Path(env) if env else Path(local_app_data()) / "OpenTraderPlugins" / PLUGIN_ID



class Instruments:
    """The instrument master: one public CSV per day, cached in the plugin's data folder."""

    def __init__(self, source):
        self.source = source
        self.lock = threading.RLock()
        self.rows = []
        self.by_key = {}
        self.by_token = {}
        self.by_kite = {}
        self.token_meta = {}
        # Continuous futures: synthetic `<ROOT>1!` → the front contract, plus token → app symbols for quotes.
        self.continuous = {}
        self.token_aliases = {}
        self.catalog = None
        self.day = None
        self.loading = None

    @staticmethod
    def _path(day):
        # Version only when the parsed shape changes — a plugin update must not re-download 31 MB every time.
        return plugin_data_dir() / "cache" / f"master-v{MASTER_CACHE_VERSION}-{day}.json"

    @staticmethod
    def _existing_path(day):
        """Read today's master from the new name, or migrate an older version-named file instead of refetching."""
        new = Instruments._path(day)
        if new.exists():
            return new
        try:
            old = sorted((plugin_data_dir() / "cache").glob(f"master-*-{day}.json"),
                         key=lambda p: p.stat().st_mtime)
            if old:
                return old[-1]
        except OSError:
            pass
        return new

    def ensure(self):
        """Load today's master (memory → disk → Kite). Several callers share one fetch."""
        today = datetime.now(TZ_IST).strftime("%Y-%m-%d")
        with self.lock:
            if self.day == today:
                return self.rows
            if self.loading is None:
                self.loading = threading.Event()
                mine = True
            else:
                mine = False
        if not mine:
            self.loading.wait(60)
            with self.lock:
                return self.rows
        rows = None
        try:
            path = self._existing_path(today)
            try:
                with open(path, encoding="utf-8") as f:
                    rows = json.load(f)
            except (OSError, ValueError):
                pass
            if rows is None:
                text = self.source.fetch_master()
                rows = parse_master_csv(text)
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(rows, f)
                except OSError:
                    pass
            with self.lock:
                self.rows = rows
                # A cache written before `symbol` existed is filled in memory; no 30 MB re-download for this.
                for r in rows:
                    if not r.get("symbol"):
                        r["symbol"] = clean_symbol(r["ticker"], r["exchange"])
                self.by_key = {}
                for r in rows:  # Kite's ticker wins a collision with a bare symbol of another row
                    self.by_key.setdefault((r["exchange"], r["ticker"]), r)
                for r in rows:
                    self.by_key.setdefault((r["exchange"], r["symbol"]), r)
                self.by_token = {r["token"]: r for r in rows}
                # Hot path: the tick thread reads this on every packet without taking the instruments lock.
                self.token_meta = {r["token"]: (f"{r['exchange']}:{r['ticker']}", r["tick"]) for r in rows}
                self.by_kite = {(r["kite_exchange"], r["ticker"]): r for r in rows}
                self._build_continuous(rows)
                self.catalog = None
                self.day = today
                self.source.log(f"instrument master: {len(rows)} rows ready")
        except Exception as e:
            self.source.log(f"instrument master: {e}", "warn")
            with self.lock:
                if not self.rows:
                    self.rows = []
                    self.by_key = {}
                    self.by_token = {}
                    self.by_kite = {}
                    self.token_meta = {}
                    self.continuous = {}
                    self.token_aliases = {}
        finally:
            with self.lock:
                event, self.loading = self.loading, None
            event.set()
        return self.rows

    def _build_continuous(self, rows):
        """One synthetic `<ROOT>1!` symbol per NFO root with more than one expiry (TradingView style)."""
        self.continuous = {}
        self.token_aliases = {}
        today = datetime.now(TZ_IST).date()
        by_root = {}
        for row in rows:
            if row["exchange"] != "NFO" or row.get("type") != "futures" or not row.get("expiry"):
                continue
            try:
                expiry = date.fromisoformat(row["expiry"])
            except (ValueError, TypeError):
                continue
            root = str(row.get("name") or "").strip().upper()
            if root.isalnum():
                by_root.setdefault(root, []).append((expiry, row))
        for root, entries in by_root.items():
            if len({e[0] for e in entries}) < 2:
                continue
            entries.sort(key=lambda e: (e[0], e[1]["ticker"]))
            upcoming = [e for e in entries if e[0] >= today] or entries
            expiry, front = upcoming[0]
            symbol = f"{root}1!"
            synthetic = dict(front)
            synthetic.update({"symbol": symbol, "name": root,
                              "description": f"{root} Continuous Future", "continuous": True,
                              "root": root, "expiration": expiry.isoformat()})
            with self.lock:
                self.by_key[("NFO", symbol)] = synthetic
            whole = f"NFO:{symbol}"
            self.continuous[whole] = front["ticker"]
            aliases = self.token_aliases.setdefault(front["token"], [])
            for name in (whole, f"NFO:{front['symbol']}"):
                if name not in aliases:
                    aliases.append(name)

    def row(self, ticker):
        """The row of a whole symbol ("NSE:RELIANCE"), or None."""
        self.ensure()
        exchange, sep, symbol = ticker.partition(":")
        with self.lock:
            if not sep:
                return None
            return self.by_key.get((exchange.upper(), symbol.upper()))

    def clean_of(self, whole):
        """The bare app symbol of a whole Kite ticker, when it differs (STLTECH-BE → NSE:STLTECH)."""
        exchange, sep, ticker = whole.partition(":")
        if not sep:
            return None
        with self.lock:
            row = self.by_key.get((exchange.upper(), ticker.upper()))
        if not row or row["symbol"].upper() == ticker.upper():
            return None
        return f"{exchange}:{row['symbol']}"

    def app_symbols_for(self, whole):
        """Other app names of the same instrument: the clean symbol and any continuous future over it."""
        exchange, sep, ticker = whole.partition(":")
        if not sep:
            return []
        with self.lock:
            row = self.by_key.get((exchange.upper(), ticker.upper()))
            aliases = list(self.token_aliases.get(row["token"], [])) if row else []
        names = [f"{exchange}:{row['symbol']}"] if row else []
        names.extend(aliases)
        return [name for name in dict.fromkeys(names) if name.upper() != whole.upper()]

    def token_row(self, token):
        with self.lock:
            return self.by_token.get(int(token))

    def kite_row(self, kite_exchange, tradingsymbol):
        """A book/postback row's Kite exchange + tradingsymbol → the master row (and app symbol)."""
        self.ensure()
        key = (str(kite_exchange or "").strip().upper(), str(tradingsymbol or "").strip())
        with self.lock:
            return self.by_kite.get(key)

    def catalog_get(self):
        """Precomputed search rows: (ticker, name, whole symbol, type, description, searchable text).

        The searchable text joins ticker, name and the built description (e.g. "NIFTY 25000 CE 25-NOV-26"), so a
        multi-word option query needs no space in the exchange tradingsymbol.
        """
        with self.lock:
            if self.catalog is not None:
                return self.catalog
            catalog = []
            for r in self.rows:
                symbol_up, name_up = r["symbol"].upper(), r["name"].upper()
                description_up = r["description"].upper()
                catalog.append((symbol_up, name_up, f"{r['exchange']}:{r['symbol']}", r["type"],
                                r["description"], f"{symbol_up} {r['ticker'].upper()} {name_up} {description_up}",
                                False))
            for whole in self.continuous:
                _, _, symbol = whole.partition(":")
                catalog.append((symbol.upper(), symbol.upper(), whole, "futures",
                                f"{symbol} Continuous Future", f"{symbol.upper()} CONTINUOUS FUTURE", True))
            self.catalog = catalog
            return catalog

    def search(self, query, exchanges):
        """Up to 50 rows, ranked symbol-prefix → symbol → name/description, spread over the segments."""
        self.ensure()
        q = " ".join(query.strip().upper().split())  # normalise whitespace: "nifty  25000"
        prefix, sep, rest = q.partition(":")
        if sep and prefix in exchanges:
            q = rest.strip()
        words = q.split()
        tiers = ({}, {}, {})
        for ticker_up, name_up, whole, kind, description, searchable, continuous in self.catalog_get():
            exchange = whole.split(":", 1)[0]
            if exchange not in exchanges or (continuous and "1!" not in q):
                continue
            hit = (ticker_up, whole, kind, description)
            if q and ticker_up.startswith(q):
                tiers[0].setdefault(exchange, []).append(hit)
            elif q and (q in ticker_up or all(w in ticker_up for w in words)):
                tiers[1].setdefault(exchange, []).append(hit)
            elif q and all(w in searchable for w in words):
                # Name/description hits: "NIFTY 25000" matches "NIFTY 25000 CE 25-NOV-26".
                tiers[2].setdefault(exchange, []).append(hit)
            elif not q:
                tiers[0].setdefault(exchange, []).append(hit)
        out, seen = [], set()
        for bucket in tiers:
            for hits in bucket.values():
                hits.sort()
            segs = [bucket[e] for e in exchanges if e in bucket]
            while segs and len(out) < 50:
                for hits in list(segs):
                    while hits:
                        _, whole, kind, description = hits.pop(0)
                        if whole in seen:
                            continue
                        seen.add(whole)
                        out.append({"ticker": whole, "description": description, "type": kind})
                        break
                    if not hits:
                        segs.remove(hits)
        return out




class ZerodhaSource(CompanyMetaMixin, NseDataMixin, KiteBrokerMixin):
    # ── the source you replace: every method is called from an app request; keep the return shapes ──
    def __init__(self):
        self.plugin = None
        self.lock = threading.RLock()
        self.settings = {}
        self.exchanges = []
        self.enctoken = ""
        self.user_id = ""
        # API 12 clock: computer time + the app's offset, plus a server time read from HTTP Date headers.
        self.clock_offset_ms = 0.0
        self.clock_source = None
        self.server_time_ms = 0.0
        self._server_time_sent = 0.0
        self.instruments = Instruments(self)
        self.quotes = {}  # whole symbol → live price cache and forming bars
        self.subscribed = set()  # whole symbols from data.subscribe
        self.oi_subscribed = set()  # extra series tickers subscribed for their OI
        self.ws = None
        self.ws_generation = 0
        self.awaiting_token = False
        self.prompt_id = "enctoken-refresh"
        # ── broker (phase 2) ──
        self.broker_enabled = False
        self.watched = set()  # broker.watchQuote — ticket bid/ask
        self.watched_depth = set()  # broker.watchDepth — DOM
        self.margins = None
        self.positions = []
        self.holdings = []  # API 7 broker page: Kite's delivery holdings
        self.orders = {}  # order id → the app's order dict
        self.executions = []
        self.connected_broker = False
        self.last_poll = 0.0
        self.broker_poll = None
        self.order_seq = 0
        # Company details come from one published JSON per day; the derived per-ticker cache survives restarts.
        self._profiles = self._read_profile_cache()  # ticker → {name, sector, industry, oneLine}
        self._profile_day = self._read_profile_day()
        self._metadata_loading = False
        self._startup_ready = threading.Event()  # set once master, NSE reports and metadata are all in
        self._profile_failed_until = 0.0
        self._profile_queue = queue.Queue()  # one background worker, so a watchlist never starts 30 HTTP calls
        self._profile_queued = set()
        threading.Thread(target=self._profile_worker, daemon=True, name="CompanyProfiles").start()
        self._listings = {}  # bare symbol → listing row
        self._equity_list_url = ""
        self._sme_list_url = ""
        self._listings_day = None
        self._listings_loading = None  # single-flight event for the two public CSVs
        self._nse = nse.Client(timeout=5)  # one session for every NSE report; never logs a token (NSE needs none)
        self.price_band_symbols = []  # whole NSE symbols from the latest price-band-hitter report
        self.nse_upcoming_sections = []  # all forthcoming calendar rows, grouped by purpose
        self.nse_today_sections = []  # today's calendar rows, grouped by purpose
        self.volume_gainers_symbols = []  # NSE volume gainers
        self.corporate_announcements_sections = []  # latest announcements, grouped by purpose
        self.newly_listed_sections = []  # 90 / 180 day listings from the cached listing CSVs
        self.nse_fno_symbols = []  # NSE cash stocks that have NFO derivatives
        self._nse_fno_at = 0.0  # derived from the daily master, so once a day is enough
        self.holdings_event_sections = []  # our holdings that have an upcoming calendar event
        self._holdings_events_at = 0.0  # local join, refreshed hourly rather than every five minutes
        self._newly_listed_at = 0.0  # the listing CSVs are day-stamped, so once a day is enough
        self._continuous_map = {}  # continuous symbol → front contract, to spot a monthly roll
        self._security_list_day = None  # IST day of the price-band CSV already read
        self.band_2_symbols = []
        self.band_5_symbols = []
        self.band_10_symbols = []
        self.band_20_eq1 = []
        self.band_20_eq2 = []
        self.band_20_sm = []
        self.gsm_sections = []
        self._price_band_stop = threading.Event()
        self._price_band_thread = None
        self.toast_position = "top-right"  # where this plugin's toasts ask to appear
        self.plugin_data_url = ""  # raw folder URL holding scripts.json and/or watchlists.json
        self.script_poll_sec = 300
        self._remote_scripts = {}  # id → validated script from the remote manifest / disk cache
        self._sent_scripts = {}  # id → script last sent with data.scripts
        self._remote_watchlists = {}  # id → validated list from the remote manifest / disk cache
        self._sent_watchlists = {}  # id → list last sent with data.watchlists
        self._script_stop = threading.Event()
        self._script_poll_thread = None
        self.quote_interval = 0  # ms between data.quote updates per symbol; 0 = every tick
        self.max_quotes_per_second = 200  # total data.quote budget; 0 = every tick (old behaviour)
        self._quote_tokens = float(self.max_quotes_per_second)
        self._quote_refill_at = time.monotonic()
        self._watch_timers = {}  # method → Timer for a pending empty-watch clear
        # Live performance counters, logged every 30 s by _perf_loop (started in configure()).
        self._perf = {"ticks": 0, "quotes": 0, "bquotes": 0, "depth": 0,
                      "batches": 0, "skipped": 0, "budget_skipped": 0,
                      "cached_bars": 0, "reconnects": 0}
        self._perf_thread = None
        self._events = {}  # token → (day, corporate actions)
        self._events_at = {}  # token → when the actions were last fetched, for a periodic re-check

        self._prune_caches()

    # ── cache housekeeping ──
    def _prune_caches(self):
        """Drop stale day-stamped cache files so a long-running install doesn't accumulate ~30 MB a day."""
        root = plugin_data_dir() / "cache"
        today = datetime.now(TZ_IST).date()
        removed = 0
        try:
            for path in root.glob("master-*.json"):
                parts = path.stem.split("-")
                if len(parts) < 5:
                    continue  # not a master-<version>-<day> file
                version, day_text = "-".join(parts[1:-3]), "-".join(parts[-3:])
                try:
                    day = date.fromisoformat(day_text)
                except ValueError:
                    continue
                # Same-day data only: yesterday's master is removed too, so every start fetches the current one.
                if day == today:
                    continue
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
            for path in root.glob("nse-*.json"):
                day_text = "-".join(path.stem.split("-")[-3:])
                try:
                    day = date.fromisoformat(day_text)
                except ValueError:
                    continue
                if day == today:
                    continue
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
            for path in (root / "events").glob("*-*.json"):
                parts = path.stem.split("-")
                if len(parts) < 4:
                    continue
                day_text = "-".join(parts[-3:])
                try:
                    day = date.fromisoformat(day_text)
                except ValueError:
                    continue
                if day == today:
                    continue
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        except OSError:
            pass
        if removed:
            self.log(f"cache prune: removed {removed} stale file(s)")

    def _perf_loop(self):
        """One [perf] line every 30 s: enough to judge a large watchlist without logging individual ticks."""
        while True:
            time.sleep(30)
            with self.lock:
                counts = dict(self._perf)
                for key in self._perf:
                    self._perf[key] = 0
                cached = len(self.quotes)
                ws = self.ws
                tokens = len(ws.tokens) if ws is not None else 0
                full = sum(1 for mode in ws.tokens.values() if mode == "full") if ws is not None else 0
            self.log(f"[perf] ticks={counts['ticks']} data.quote={counts['quotes']} "
                     f"broker.quote={counts['bquotes']} depth={counts['depth']} "
                     f"batches={counts['batches']} throttle_skipped={counts['skipped']} "
                     f"budget_skipped={counts['budget_skipped']} cached_bars={counts['cached_bars']} "
                     f"quotes_cached={cached} tokens={tokens}(full {full}) "
                     f"reconnects={counts['reconnects']}")

    # ── server clock (Plugin API 12) ──
    def app_clock_ms(self):
        """Wall clock in milliseconds, corrected by the offset the app sent in plugin.clock."""
        return time.time() * 1000 + self.clock_offset_ms

    def set_clock(self, params):
        """The app's server clock: quotes and request windows use its time, not an unsynced PC clock."""
        offset = num(params.get("offset")) or 0
        source = params.get("source")
        with self.lock:
            changed = offset != self.clock_offset_ms or source != self.clock_source
            self.clock_offset_ms = float(offset)
            self.clock_source = source
        if changed:
            self.log(f"Server clock: source={source or 'computer'}, offset={offset:.0f} ms")

    def note_server_time(self, ms):
        """A server time just read from an HTTP Date header; tell the app at most every five minutes."""
        if not ms or not (ms > 0):
            return
        with self.lock:
            self.server_time_ms = float(ms)
            p = self.plugin
            now = time.time()
            if p and p.alive and now - self._server_time_sent >= 300:
                self._server_time_sent = now
                p.notify("data.serverTime", {"time": int(ms)})

    # ── settings and logging ──
    @staticmethod
    def clean_token(value):
        """A pasted enctoken may arrive with surrounding quotes; strip whitespace and one matching pair."""
        text = str(value or "").strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
            text = text[1:-1].strip()
        return text

    def clean(self, text):
        """A message with the enctoken removed (nothing secret reaches the log)."""
        s = str(text)
        return s.replace(self.enctoken, "…") if self.enctoken and self.enctoken in s else s

    def _log_enabled(self, category):
        key = {"api": "logApi", "ws": "logWs", "debug": "logDebug", "nse": "logNse"}.get(category, "logApi")
        default = "false" if category == "debug" else "true"
        return str(self.settings.get(key, default)).strip().lower() == "true"

    def _log_path(self, category):
        return plugin_data_dir() / {"ws": "zerodha-ws.log", "nse": "zerodha-nse.log"}.get(
            category, "zerodha-api.log")

    def _write_log(self, category, line):
        """Append to a per-category file with a rolling ~1 MB cap. Logging must never break the plugin."""
        try:
            path = self._log_path(category)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.exists() and path.stat().st_size > 1024 * 1024:
                    data = path.read_bytes()
                    path.write_bytes(data[-512 * 1024:])
            except OSError:
                pass
            with path.open("a", encoding="utf-8") as f:
                f.write(line.rstrip("\n") + "\n")
        except OSError:
            pass

    def log(self, message, level="info", category="api"):
        """One line to the app's plugin log, stdout when run by hand, and to a file for live debugging."""
        text = self.clean(message)
        p = self.plugin
        if p and p.alive:
            p.notify("log", {"level": level, "message": f"[{category}] {text}"})
        else:
            print(text, flush=True)
        if self._log_enabled(category):
            stamp = datetime.now(TZ_IST).strftime("%Y-%m-%d %H:%M:%S")
            self._write_log(category, f"{stamp} [{level}] [{category}] {text}")

    def notice(self, level, message):
        """A line in the account manager's Notifications log (broker plugins only)."""
        p = self.plugin
        if p and p.alive:
            p.notify("broker.notice", {"level": level, "message": self.clean(message)})

    def toast(self, level, message, sound=False):
        """A short, non-blocking message on the user's charts (Plugin API 8), top-right by default."""
        p = self.plugin
        if p and p.alive:
            p.notify("plugin.toast", {"level": level, "message": self.clean(message),
                                      "sound": bool(sound), "position": self.toast_position})

    @staticmethod
    def _scripts_dir():
        base = getattr(sys, "_MEIPASS", None)  # PyInstaller one-file extraction dir
        return Path(base) / "scripts" if base else Path(__file__).resolve().parent / "scripts"

    @classmethod
    def plugin_scripts(cls):
        """The OakScripts shipped with this plugin, sent whole with data.scripts."""
        names = {
            "Monthly_Levels": "Monthly Levels (Expiry H/L)",
            "MA_Cloud": "MA Cloud",
            "EMA_Cross_Strategy": "EMA Cross Strategy",
            "CustomOne_5Values": "CustomOne 5 values",
        }
        out = []
        for path in sorted(cls._scripts_dir().glob("*.js")):
            try:
                source = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if not source or len(source) > 512 * 1024:
                continue
            kind = "strategy" if re.search(r"\bstrategy\s*\(", source) else "indicator"
            out.append({"id": path.stem, "name": names.get(path.stem, path.stem),
                        "kind": kind, "source": source})
        return out[:50]

    @staticmethod
    def _valid_script(raw):
        """One protocol-valid script, or None. Remote data is untrusted, so validate every field."""
        if not isinstance(raw, dict):
            return None
        sid, source = raw.get("id"), raw.get("source")
        if not isinstance(sid, str) or not SCRIPT_ID_RE.match(sid):
            return None
        if not isinstance(source, str) or not source.strip():
            return None
        if len(source.encode("utf-8")) > MAX_SCRIPT_SOURCE:
            return None
        name = raw.get("name") if isinstance(raw.get("name"), str) and raw["name"].strip() else sid
        kind = raw.get("kind") if raw.get("kind") in ("indicator", "strategy") else "indicator"
        return {"id": sid, "name": name, "kind": kind, "source": source}

    @staticmethod
    def _remote_cache_path():
        return plugin_data_dir() / "cache" / "remote-scripts.json"

    @staticmethod
    def _read_remote_cache():
        try:
            with open(ZerodhaSource._remote_cache_path(), encoding="utf-8") as f:
                data = json.load(f)
            rows = data.get("scripts") if isinstance(data, dict) else data
            if not isinstance(rows, list):
                return {}
        except (OSError, ValueError):
            return {}
        out = {}
        for raw in rows:
            script = ZerodhaSource._valid_script(raw)
            if script:
                out[script["id"]] = script
        return out

    def _write_remote_cache(self):
        path = self._remote_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"schema": 1, "scripts": list(self._remote_scripts.values())}, f)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError) as e:
            self.log(f"remote script cache not saved: {e}", "warn")

    @staticmethod
    def _valid_watchlist(raw):
        """One protocol-valid watchlist, or None. Remote data is untrusted."""
        if not isinstance(raw, dict):
            return None
        sid, name = raw.get("id"), raw.get("name")
        if not isinstance(sid, str) or not 0 < len(sid) <= 64:
            return None
        if not isinstance(name, str) or not name.strip():
            name = sid
        symbols = [s for s in (raw.get("symbols") or []) if isinstance(s, str) and s.strip()]
        sections = []
        for sec in (raw.get("sections") or []):
            if not isinstance(sec, dict) or not isinstance(sec.get("name"), str):
                continue
            rows = [s for s in (sec.get("symbols") or []) if isinstance(s, str) and s.strip()]
            sections.append({"name": sec["name"], "symbols": rows})
        if len(symbols) + sum(len(s["symbols"]) for s in sections) > 1000:
            return None
        return {"id": sid, "name": name, "symbols": symbols, "sections": sections}

    @staticmethod
    def _watchlist_cache_path():
        return plugin_data_dir() / "cache" / "remote-watchlists.json"

    @staticmethod
    def _read_watchlist_cache():
        try:
            with open(ZerodhaSource._watchlist_cache_path(), encoding="utf-8") as f:
                data = json.load(f)
            rows = data.get("watchlists") if isinstance(data, dict) else data
            if not isinstance(rows, list):
                return {}
        except (OSError, ValueError):
            return {}
        out = {}
        for raw in rows:
            item = ZerodhaSource._valid_watchlist(raw)
            if item:
                out[item["id"]] = item
        return out

    def _write_watchlist_cache(self):
        path = self._watchlist_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"schema": 1, "watchlists": list(self._remote_watchlists.values())}, f)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError) as e:
            self.log(f"remote watchlist cache not saved: {e}", "warn")

    def _fetch_remote_watchlists(self):
        """Validated id → list map. An absent watchlists.json means no remote lists."""
        rows = self._fetch_manifest("watchlists.json", "watchlists")
        if rows is None:
            return {}
        out = {}
        for raw in rows:
            item = self._valid_watchlist(raw)
            if item:
                out[item["id"]] = item
            else:
                self.log("a remote watchlist was dropped: invalid id or contents", "warn")
        return out

    def _data_url(self):
        """The raw folder URL holding scripts.json / watchlists.json."""
        base = (self.plugin_data_url or "").strip()
        if not base:
            return ""
        parts = urllib.parse.urlsplit(base)
        path = parts.path
        if path.endswith(("/scripts.json", "/watchlists.json", "scripts.json", "watchlists.json")):
            path = path.rsplit("/", 1)[0] + "/"
        elif not path.endswith("/"):
            path += "/"
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))

    def _file_url(self, name):
        base = self._data_url()
        if not base:
            return ""
        parts = urllib.parse.urlsplit(base)
        path = parts.path.rstrip("/") + "/" + name
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))

    def _fetch_manifest(self, name, key):
        """Fetch one optional file from the base URL. None means the file isn't published."""
        url = self._file_url(name)
        if not url:
            return None
        data = self._external_json(url, timeout=10)
        if data is None:
            return None
        rows = data.get(key) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError(f"the remote {name} has no {key} list")
        return rows

    def _fetch_remote_scripts(self):
        """Validated id → script map. An absent scripts.json means no remote scripts."""
        rows = self._fetch_manifest("scripts.json", "scripts")
        if rows is None:
            return {}
        out = {}
        for raw in rows:
            script = self._valid_script(raw)
            if script:
                out[script["id"]] = script
            else:
                self.log("a remote script was dropped: invalid id or source", "warn")
        return out

    def merged_scripts(self):
        """Local scripts first; a remote script with the same id wins."""
        merged = {s["id"]: s for s in self.plugin_scripts()}
        merged.update(self._remote_scripts)
        return list(merged.values())[:MAX_SCRIPTS]

    def send_scripts(self):
        """Send the whole set only when it changed; toast on a remote change."""
        scripts = self.merged_scripts()
        by_id = {s["id"]: s for s in scripts}
        with self.lock:
            if by_id == self._sent_scripts:
                return False
            previous = self._sent_scripts
            new = [s["name"] for sid, s in by_id.items() if sid not in previous]
            self._sent_scripts = by_id
        p = self.plugin
        if p and p.alive:
            p.notify("data.scripts", {"scripts": scripts})
            if new:
                self.toast("info", "New plugin indicators: " + ", ".join(new[:4]))
            elif previous and previous != by_id:
                self.toast("info", "Plugin indicators updated from the remote manifest")
        return True

    def merged_watchlists(self):
        """Local sample lists first; a remote list with the same id wins."""
        merged = {w["id"]: w for w in self.watchlists()}
        merged.update(self._remote_watchlists)
        return list(merged.values())[:100]

    def send_watchlists(self):
        """Send the whole set only when it changed; toast on a remote change."""
        lists = self.merged_watchlists()
        by_id = {w["id"]: w for w in lists}
        with self.lock:
            if by_id == self._sent_watchlists:
                return False
            previous = self._sent_watchlists
            new = [w["name"] for wid, w in by_id.items() if wid not in previous]
            self._sent_watchlists = by_id
        p = self.plugin
        if p and p.alive:
            p.notify("data.watchlists", {"watchlists": lists})
            if new:
                self.toast("info", "New plugin watchlists: " + ", ".join(new[:4]))
            elif previous and previous != by_id:
                self.toast("info", "Plugin watchlists updated from the remote manifest")
        return True


    def _retry_master(self):
        """Cheap when today's master is cached; refetches it after an outage when it was never loaded."""
        try:
            self.instruments.ensure()
        except Exception as e:  # noqa: BLE001 - optional enrichment must not stop the other lists
            self.log(f"Instrument master not ready: {self.clean(str(e))}", "warn")

    def _price_band_loop(self):
        """Refresh the NSE lists on start and every five minutes; send watchlists only when one changed."""
        while not self._price_band_stop.is_set():
            try:
                self._retry_master()
                changed = self._refresh_price_band()
                changed = self._refresh_nse_calendars() or changed
                changed = self._refresh_volume_gainers() or changed
                changed = self._refresh_corporate_announcements() or changed
                changed = self._refresh_newly_listed() or changed
                changed = self._refresh_security_lists() or changed
                changed = self._refresh_nse_fno() or changed
                changed = self._refresh_holdings_events() or changed
                if changed:
                    self.push_watchlists()
            except Exception as e:  # noqa: BLE001 - an NSE failure must never break the plugin
                self.log(f"NSE reports not read: {self.clean(str(e))}", "warn", "nse")
            if self._price_band_stop.wait(PRICE_BAND_POLL_SEC):
                break

    def _script_poll_loop(self):
        """Check both optional manifest files at one interval; no changes means no notification."""
        while not self._script_stop.is_set():
            base = self._data_url()
            if base:
                try:
                    fetched = self._fetch_remote_scripts()
                    with self.lock:
                        changed = fetched != self._remote_scripts
                        self._remote_scripts = fetched
                    if changed:
                        self._write_remote_cache()
                        self.log(f"remote indicators: {len(fetched)} from {self._file_url('scripts.json')}")
                        self.send_scripts()
                except Exception as e:  # noqa: BLE001 - a bad poll must never break the plugin
                    self.log(f"remote indicators not read: {self.clean(str(e))}", "warn")
                try:
                    fetched = self._fetch_remote_watchlists()
                    with self.lock:
                        changed = fetched != self._remote_watchlists
                        self._remote_watchlists = fetched
                    if changed:
                        self._write_watchlist_cache()
                        self.log(f"remote watchlists: {len(fetched)} from {self._file_url('watchlists.json')}")
                        self.send_watchlists()
                except Exception as e:  # noqa: BLE001
                    self.log(f"remote watchlists not read: {self.clean(str(e))}", "warn")
            self._script_stop.wait(self.script_poll_sec)

    def configure(self, settings, provides=None):
        with self.lock:
            changed = settings.get("enctoken") != self.enctoken
            self.settings = dict(settings)
            self.enctoken = self.clean_token(settings.get("enctoken"))
            self.exchanges = [e.strip().upper() for e in
                              (settings.get("exchanges") or DEFAULT_EXCHANGES).split(",") if e.strip()]
            self.broker_enabled = "broker" in provides if provides is not None else self.broker_enabled
            position = str(settings.get("toastPosition", "top-right") or "").strip().lower()
            self.toast_position = position if position in TOAST_POSITIONS else "top-right"
            self.plugin_data_url = str(settings.get("pluginDataUrl") or "").strip()
            try:
                self.script_poll_sec = max(60, int(float(settings.get("scriptPollSec", 300) or 300)))
            except (TypeError, ValueError):
                self.script_poll_sec = 300
            try:
                self.quote_interval = max(0, int(float(settings.get("quoteIntervalMs", 0) or 0)))
            except (TypeError, ValueError):
                self.quote_interval = 0
            try:
                self.max_quotes_per_second = max(0, int(float(settings.get("maxQuotesPerSecond", 200) or 0)))
            except (TypeError, ValueError):
                self.max_quotes_per_second = 200
            self._quote_tokens = float(self.max_quotes_per_second)
            self._quote_refill_at = time.monotonic()
            self.awaiting_token = False
            gen = self.ws_generation + 1
        self.log(f"configure: enctoken={'set' if self.enctoken else 'empty'}, "
                 f"exchanges={','.join(self.exchanges)}, "
                 f"capabilities={','.join(provides) if provides is not None else 'unchanged'}, "
                 f"broker={'on' if self.broker_enabled else 'off'}")
        with self.lock:
            self._remote_scripts = self._read_remote_cache() if self._data_url() else {}
            self._remote_watchlists = self._read_watchlist_cache() if self._data_url() else {}
        self.send_scripts()
        self.send_watchlists()
        if self._data_url() and (self._script_poll_thread is None or not self._script_poll_thread.is_alive()):
            self._script_stop.set()
            self._script_stop = threading.Event()
            self._script_poll_thread = threading.Thread(target=self._script_poll_loop, daemon=True,
                                                        name="RemoteScripts")
            self._script_poll_thread.start()
        if self._price_band_thread is None or not self._price_band_thread.is_alive():
            self._price_band_stop = threading.Event()
            self._price_band_thread = threading.Thread(target=self._price_band_loop, daemon=True,
                                                      name="PriceBandHitters")
            self._price_band_thread.start()

        def load_master():
            day = datetime.now(TZ_IST).strftime("%Y-%m-%d")
            cached = self.instruments.day == day or self.instruments._existing_path(day).exists()
            if not cached:
                self.toast("info", "Downloading instrument master — first start can take a moment")
            previous = dict(self.instruments.continuous)
            self.instruments.ensure()
            current = dict(self.instruments.continuous)
            rolled = [symbol for symbol, contract in current.items()
                      if symbol in previous and previous[symbol] != contract]
            if rolled and self.plugin is not None and self.plugin.alive:
                self.plugin.notify("data.symbolInfoChanged", {"tickers": rolled})
                self.log(f"Continuous futures rolled: {', '.join(rolled[:8])}"
                         + (f" (+{len(rolled) - 8} more)" if len(rolled) > 8 else ""))
            self._continuous_map = current
            self._load_listings()  # warm both caches before the app's symbolInfo burst arrives
            self._refresh_price_band()  # the watchlists are ready with the app's first symbolInfo burst
            self._refresh_nse_calendars()
            self._refresh_volume_gainers()
            self._refresh_corporate_announcements()
            self._refresh_newly_listed()
            self._refresh_security_lists()
            self._refresh_nse_fno()
            self._refresh_holdings_events()
            # The last pre-day fetch: sector/industry arrive with the metadata, so declare ready only
            # after it too. A failure is best effort and still lets the app use the symbol data.
            self._load_company_metadata()
            self._startup_ready.set()
            if self.plugin is not None and self.plugin.alive:
                self.toast("info", f"Pre-data ready — {len(self.instruments.rows)} instruments, NSE listings and "
                                   f"company details cached. You can use the app.")
                self.plugin.notify("data.symbolInfoChanged", {})
                self.plugin.push_watchlists()

        threading.Thread(target=load_master, daemon=True).start()
        if changed or self.ws is None:
            self._start_ws(gen)
        if self.broker_enabled and self.broker_poll is None:
            self.broker_poll = threading.Thread(target=self._poll_loop, daemon=True, name="ZerodhaPoll")
            self.broker_poll.start()
        if self._perf_thread is None:
            self._perf_thread = threading.Thread(target=self._perf_loop, daemon=True, name="ZerodhaPerf")
            self._perf_thread.start()


    # ── REST ──
    def _base(self):
        return getattr(self, "_api_url_override", DEFAULT_API_URL).rstrip("/")  # broker constants from kiteenctoken.py

    def _master_url(self):
        return getattr(self, "_master_url_override", DEFAULT_MASTER_URL)

    def fetch_master(self):
        """Kite's public instrument CSV — one GET, no auth, optionally gzip-encoded."""
        url = urllib.parse.urlsplit(self._master_url())
        secure = url.scheme == "https"
        host = url.hostname or KITE_API_HOST
        port = url.port or (443 if secure else 80)
        target = url.path or "/instruments"
        if url.query:
            target += "?" + url.query
        conn = (http.client.HTTPSConnection(host, port, timeout=30) if secure
                else http.client.HTTPConnection(host, port, timeout=30))
        try:
            headers = dict(BROWSER_HEADERS)
            headers.update({"Accept": "text/csv,*/*", "Accept-Encoding": "gzip"})
            conn.request("GET", target, headers=headers)
            r = conn.getresponse()
            raw = r.read()
            if r.status != 200:
                raise PluginError(f"Instrument master answered HTTP {r.status}")
            if (r.getheader("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return raw.decode("utf-8", errors="replace")
        except PluginError:
            raise  # a final answer (a bad HTTP status) stays final
        except (OSError, http.client.HTTPException) as e:
            # The app retries transient errors; an unreachable source must not be treated as final.
            raise PluginError(f"Cannot download the instrument master ({self.clean(str(e))})", -32005) from None
        finally:
            conn.close()

    def _rest(self, path, method="GET", body=None, timeout=10):
        """One call on Kite's personal /oms API with the enctoken header; (status, body bytes) or PluginError."""
        if not self.enctoken:
            raise PluginError("The Zerodha plugin has no enctoken yet — fill it in Settings > Plugins")
        base = urllib.parse.urlsplit(self._base())
        secure = base.scheme == "https"
        host = base.hostname or KITE_WEB_HOST
        port = base.port or (443 if secure else 80)
        conn = (http.client.HTTPSConnection(host, port, timeout=timeout) if secure
                else http.client.HTTPConnection(host, port, timeout=timeout))
        try:
            headers = dict(BROWSER_HEADERS)
            headers.update({
                "Authorization": f"enctoken {self.enctoken}",
                "Accept": "application/json, text/plain, */*",
                "Accept-Encoding": "gzip",  # handled below; no brotli/zstd so the body stays readable
                "X-Kite-Version": KITE_VERSION,
            })
            if self.user_id:
                headers["X-Kite-Userid"] = self.user_id
            payload = None
            if body is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                payload = urllib.parse.urlencode({k: str(v) for k, v in body.items()})
            sent = time.time()
            conn.request(method, path, body=payload, headers=headers)
            r = conn.getresponse()
            raw = r.read()
            date = r.getheader("Date")  # an authoritative server time from a response we already made
            if date:
                try:
                    server = email.utils.parsedate_to_datetime(date).timestamp() * 1000
                    self.note_server_time(server + (time.time() - sent) * 500)
                except (TypeError, ValueError, OverflowError):
                    pass
            if (r.getheader("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return r.status, raw
        except (OSError, http.client.HTTPException) as e:
            # -32005 is the protocol's BUSY code: the app keeps retrying instead of caching a dead fetch.
            raise PluginError(f"Zerodha is not reachable ({self.clean(str(e))})", -32005) from None
        finally:
            conn.close()

    def _json(self, path, method="GET", body=None, timeout=10):
        status, raw = self._rest(path, method, body, timeout)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise PluginError(f"Zerodha answered HTTP {status} with no JSON") from None
        if status in (401, 403) or data.get("error_type") == "TokenException":
            raise AuthError(str(data.get("message") or f"HTTP {status}"))
        if status == 429:
            raise PluginError("Zerodha is rate limiting history — the app will ask again later", -32005)
        if status >= 500:
            raise PluginError(f"Zerodha answered HTTP {status} — the app will ask again later", -32005)
        if str(data.get("status", "")).lower() not in ("success", "ok"):
            raise PluginError(f"Zerodha: {data.get('message') or 'the request failed'}")
        return data.get("data", data)


    def ws_url(self):
        """Kite's ticker URL, built from the broker constant and the enctoken.

        The token is percent-encoded: it contains '+' and '/', which a query parser would otherwise read as a
        space. Nothing here is logged.
        """
        base = getattr(self, "_ws_url_override", DEFAULT_WS_URL).rstrip("/")
        if "access_token=" in base:
            return base
        uid = self.profile_user_id()
        return (f"{base}?api_key=kitefront"
                f"&access_token={urllib.parse.quote(self.enctoken, safe='')}"
                f"&user_id={urllib.parse.quote(uid, safe='')}")

    # ── company details and logo (Kite has neither; the external service is best effort) ──
    @staticmethod
    def _external_json(url, timeout=5):
        """One public GET, no credentials, no log. None on any problem."""
        parts = urllib.parse.urlsplit(url)
        secure = parts.scheme == "https"
        host = parts.hostname
        if not host:
            return None
        port = parts.port or (443 if secure else 80)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        conn = (http.client.HTTPSConnection(host, port, timeout=timeout) if secure
                else http.client.HTTPConnection(host, port, timeout=timeout))
        try:
            conn.request("GET", target, headers={
                "User-Agent": BROWSER_UA, "Accept": "application/json", "Accept-Encoding": "gzip",
            })
            r = conn.getresponse()
            raw = r.read()
            if (r.getheader("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            if r.status != 200:
                return None
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001 - an external enrichment must never break symbol info
            return None
        finally:
            conn.close()

    # ── WebSocket lifecycle ──
    def _start_ws(self, generation):
        if self.ws is not None:
            self.ws.stop.set()
        self.ws_generation = generation
        if not self.enctoken:
            self.log("No enctoken yet — live prices will start once it is set", "warn")
            return
        ws = ZerodhaWS(self)
        self.ws = ws
        threading.Thread(target=ws.run, args=(generation,), daemon=True, name="ZerodhaWS").start()

    def divisor_for(self, token):
        row = self.instruments.token_row(token)
        return divisor_for_exchange(row["kite_exchange"]) if row else 100

    def set_subscriptions(self, tickers):
        """data.subscribe replaces the whole set; keep tickers we cannot serve yet (master still loading)."""
        with self.lock:
            self.subscribed = set(tickers)
            self.oi_subscribed = {t for t in tickers if self._series_row(t) is not None}
        self.forward_subscription()

    def _ws_modes(self):
        """Chart symbols stream in quote mode; the ticket and DOM need the full packet with depth."""
        with self.lock:
            tickers = set(self.subscribed) | set(self.watched) | set(self.watched_depth)
            full = set(self.watched) | set(self.watched_depth)
        modes = {}
        for ticker in tickers:
            series = self._series_row(ticker)
            row = series[0] if series else self.instruments.row(ticker)
            if row:
                with self.lock:
                    self.quotes.setdefault(ticker, {})
                # Open interest comes in the full packet, so stream the underlying in full mode.
                modes[row["token"]] = "full" if ticker in full or series else "quote"
        return modes

    def forward_subscription(self):
        modes = self._ws_modes()
        if modes:
            self.log(f"stream subscription: {len(modes)} tokens "
                     f"({sum(1 for m in modes.values() if m == 'full')} full)", "debug")
        if self.ws is not None:
            self.ws.update(modes)

    def _cancel_watch_clear(self, method):
        timer = self._watch_timers.pop(method, None)
        if timer is not None:
            timer.cancel()

    def _apply_watch_clear(self, method):
        with self.lock:
            if self._watch_timers.pop(method, None) is None:
                return  # a new watch arrived and cancelled this timer
            if method == "broker.watchQuote":
                self.watched = set()
            else:
                self.watched_depth = set()
        self.forward_subscription()

    def set_watch(self, method, tickers):
        """A whole watch set from the ticket or the DOM. An empty one is delayed briefly: switching charts sends an
        empty watch followed at once by the new symbol, and dropping full mode in between churns Kite's mode frames
        and blanks the ticket's quote."""
        tickers = set(tickers)
        with self.lock:
            current = self.watched if method == "broker.watchQuote" else self.watched_depth
            if not tickers and current:
                self._cancel_watch_clear(method)
                timer = threading.Timer(WATCH_GRACE_SEC, self._apply_watch_clear, args=(method,))
                timer.daemon = True
                self._watch_timers[method] = timer
                timer.start()
                return
            self._cancel_watch_clear(method)
            if method == "broker.watchQuote":
                self.watched = tickers
            else:
                self.watched_depth = tickers
        self.forward_subscription()

    @staticmethod
    def _bid_ask(q, tick_size):
        depth = q.get("depth") or {}
        buy, sell = depth.get("buy") or [], depth.get("sell") or []
        if buy and sell:
            return num(buy[0].get("price")), num(sell[0].get("price"))
        price = q.get("price") or 0
        return round(price - tick_size, 10), round(price + tick_size, 10)

    def _quote_of(self, ticker, q):
        out = {
            "ticker": ticker, "time": self.app_clock_ms() / 1000, "price": q["price"],
            "prevClose": q.get("prevClose"),
            "minute": list(q.get("minute") or []), "day": list(q.get("day") or []),
        }
        # API 11: bid/ask for the chart's lines; size is 0 when the source gives no depth.
        for key in ("bid", "ask", "bidSize", "askSize"):
            if q.get(key) is not None:
                out[key] = q[key]
        if q.get("fields"):
            out["fields"] = q["fields"]
        return out

    def on_ticks(self, ticks):
        """Update the cache once per frame, then write all notifications in a single socket call.

        Kite already groups the ticks of a moment in one binary frame. Coalescing here avoids one JSON-RPC
        message and one sendall per tick when thousands of watchlist symbols are streaming. An optional
        per-symbol interval (quoteIntervalMs) caps chart updates without touching the ticket's quote or DOM.
        """
        p = self.plugin
        self._perf["ticks"] += len(ticks)
        now_ms = self.app_clock_ms()
        now = int(now_ms // 1000)
        messages = []
        quote_candidates = []  # (ticker, stamp, message) — the app's total quote budget is shared by all symbols
        with self.lock:
            for t in ticks:
                token = t.get("instrument_token")
                price = t.get("last_price") or 0
                if price <= 0:
                    continue
                meta = self.instruments.token_meta.get(token)  # lock-free, replaced atomically on master reload
                if meta is None:
                    continue
                ticker, tick_size = meta
                wanted_series = {s for s in self.oi_subscribed
                                 if (sr := self._series_row(s)) is not None and sr[0]["token"] == token}
                # A clean symbol, a continuous future and the Kite contract can all be on screen at once:
                # they share one token, so every subscribed name gets the same quote.
                targets = [ticker] + [a for a in self.instruments.app_symbols_for(ticker)
                                      if a in self.subscribed or a in self.watched or a in self.watched_depth]
                if not targets and not wanted_series:
                    continue
                q = self.quotes.setdefault(ticker, {})
                ohlc = t.get("ohlc") or {}
                prev = ohlc.get("close") or 0
                if prev > 0:
                    q["prevClose"] = prev
                volume = t.get("volume") or 0
                day_start = ist_midnight(now)
                d = q.get("day")
                if not d or d[0] != day_start:
                    d = [day_start, ohlc.get("open") or price, ohlc.get("high") or price,
                         ohlc.get("low") or price, price, volume]
                    q["_last_vol"] = 0
                else:
                    d = list(d)
                    d[2] = max(d[2], ohlc.get("high") or price)
                    d[3] = min(d[3], ohlc.get("low") or price)
                    d[4], d[5] = price, volume
                q["day"] = d
                minute_start = now // 60 * 60
                delta = max(0, volume - (q.get("_last_vol") or 0))
                q["_last_vol"] = volume
                m = q.get("minute")
                if not m or m[0] != minute_start:
                    m = [minute_start, price, price, price, price, delta]
                else:
                    m = list(m)
                    m[2], m[3], m[4] = max(m[2], price), min(m[3], price), price
                    m[5] = (m[5] or 0) + delta
                q["minute"] = m
                q["price"] = price
                if t.get("depth"):
                    q["depth"] = t["depth"]
                buy = (t.get("depth") or {}).get("buy") or []
                sell = (t.get("depth") or {}).get("sell") or []
                q["bid"] = num(buy[0].get("price")) if buy else None
                q["ask"] = num(sell[0].get("price")) if sell else None
                q["bidSize"] = num(buy[0].get("quantity"), 0) if buy else 0
                q["askSize"] = num(sell[0].get("quantity"), 0) if sell else 0
                if q["bid"] is None:
                    q["bid"] = round(price - tick_size, 10)
                if q["ask"] is None:
                    q["ask"] = round(price + tick_size, 10)

                for name in targets:
                    if name not in self.subscribed:
                        continue
                    last = self.quotes.get(name, {}).get("_last_sent") or 0
                    if not self.quote_interval or now_ms - last >= self.quote_interval:
                        # Queued, not sent: the per-second budget below decides which of this frame's
                        # candidates go out. Every name sharing the token gets the same price.
                        quote_candidates.append((name, now_ms, {"jsonrpc": "2.0", "method": "data.quote",
                                                                "params": self._quote_of(name, q)}))
                    else:
                        self._perf["skipped"] += 1
                if ticker in self.watched or ticker in self.watched_depth:
                    self._perf["bquotes"] += 1
                    bid, ask = self._bid_ask(q, tick_size)
                    messages.append({"jsonrpc": "2.0", "method": "broker.quote",
                                     "params": {"ticker": ticker, "bid": bid, "ask": ask, "last": price}})
                oi = t.get("oi")
                if wanted_series:
                    stamp = now // 60 * 60
                    for series_ticker in wanted_series:
                        series = self._series_row(series_ticker)
                        if not series:
                            continue
                        row, name = series
                        if name == "OI":
                            if oi is None:
                                continue
                            values = [oi, oi, oi, oi, 0]
                            fields = [{"name": "Open Interest", "value": oi},
                                      {"name": "OI day high", "value": t.get("oi_day_high")},
                                      {"name": "OI day low", "value": t.get("oi_day_low")}]
                        else:
                            values = self.customone_values(now)
                            fields = [{"name": f"Custom {i + 1}", "value": v} for i, v in enumerate(values)]
                        oq = self.quotes.setdefault(series_ticker, {})
                        oq["minute"] = [stamp] + values
                        oq["day"] = [ist_midnight(now)] + values
                        oq["price"] = values[3]
                        oq["fields"] = fields
                        self._perf["quotes"] += 1
                        messages.append({"jsonrpc": "2.0", "method": "data.quote",
                                         "params": self._quote_of(series_ticker, oq)})
                if ticker in self.watched_depth:
                    self._perf["depth"] += 1
                    depth = q.get("depth") or {}
                    messages.append({"jsonrpc": "2.0", "method": "broker.depth",
                                     "params": {
                                         "ticker": ticker, "snapshot": True,
                                         "bids": [{"price": l["price"], "qty": l["quantity"]}
                                                  for l in (depth.get("buy") or [])[:5]],
                                         "asks": [{"price": l["price"], "qty": l["quantity"]}
                                                  for l in (depth.get("sell") or [])[:5]],
                                     }})
        if quote_candidates:
            if self.max_quotes_per_second > 0:
                mono = time.monotonic()
                self._quote_tokens = min(float(self.max_quotes_per_second),
                                         self._quote_tokens + max(0.0, mono - self._quote_refill_at)
                                         * self.max_quotes_per_second)
                self._quote_refill_at = mono
                # Oldest-sent first: a symbol the budget dropped gets priority in the next frame. A full watchlist
                # then rotates instead of the same liquid symbols taking every slot.
                quote_candidates.sort(key=lambda c: self.quotes.get(c[0], {}).get("_last_sent", 0))
                allow = min(len(quote_candidates), int(self._quote_tokens))
                for ticker, stamp, msg in quote_candidates[:allow]:
                    self._quote_tokens -= 1
                    self.quotes[ticker]["_last_sent"] = stamp
                    self._perf["quotes"] += 1
                    messages.append(msg)
                self._perf["budget_skipped"] += len(quote_candidates) - allow
            else:
                for ticker, stamp, msg in quote_candidates:
                    self.quotes[ticker]["_last_sent"] = stamp
                    self._perf["quotes"] += 1
                    messages.append(msg)
        if p and p.alive and messages:
            self._perf["batches"] += 1
            p.send_many(messages)

    # ── market data ──
    def search(self, query):
        return self.instruments.search(query, self.exchanges)

    def symbol_info(self, ticker):
        started = time.monotonic()
        row = self.instruments.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", -32004)
        exchange = row["exchange"]
        scale = max(2, int(round(1 / row["tick"]))) if row["tick"] < 1 else 100
        info = {
            "description": row["description"],
            "type": row["type"],
            "currency": "INR",
            "timezone": "Asia/Kolkata",
            "session": SESSIONS.get(exchange, SESSIONS.get(exchange.split("_")[0], "0915-1530")),
            "pricescale": scale,
            "minmov": 1,
            "pointValue": row["lot"],
            # Kite's personal API serves no minute bars for NCO: offer only days (weeks/months are built by the
            # app) so the chart doesn't keep asking for an interval the source cannot answer.
            "intervals": ["1D"] if exchange == "NCO" else list(SERVED_INTERVALS),
        }
        # API 9/10: a continuous future trades as its front contract. Scripts read syminfo.root for every
        # symbol (the underlying for derivatives, the symbol itself otherwise) and the expiry of derivatives.
        if row.get("continuous"):
            info["tradeTicker"] = f"{exchange}:{row['ticker']}"
        underlying = row.get("root") or (str(row["name"]).upper()
                                         if row["type"] in ("futures", "option") and row.get("name")
                                         else row["symbol"])
        info["root"] = underlying
        if row["type"] in ("futures", "option"):
            expiry = row.get("expiration") or row.get("expiry")
            if expiry:
                info["expiration"] = expiry
        info["baseCurrency"] = "INR"
        info["country"] = "IN"
        info["volumeType"] = "base"
        # Ensure a snapshot exists. The first call of the day may fetch the two small CSVs; every other caller
        # returns at once (single-flight) and reads the local cache, so a watchlist is served in parallel.
        self._load_listings()
        # One short lock hold for all cached snapshots; everything after this is lock-free, so a watchlist of 30
        # symbols is answered in parallel from local data rather than queuing on the same lock three times each.
        with self.lock:
            listings = self._listings
            profiles = self._profiles
            may_fetch = time.monotonic() >= self._profile_failed_until
        # Everything below is extra information. A bad cache, a slow service or a bug in one of these must never
        # fail the symbol itself — the chart needs its basic info even when an optional field is broken.
        listed = None
        try:
            info["history"] = self._history_depth(row, listings)
        except Exception:  # noqa: BLE001
            info["history"] = dict(HISTORY_DAYS_MAX) if exchange != "NCO" else {"day": HISTORY_DAYS_MAX["day"]}
        try:
            info["series"] = self.series_for(row)
            listed = self._listed_text(row["ticker"], listings) if exchange == "NSE" else None
            if exchange == "NSE":
                entry = self._listing_of(row["ticker"], listings)
                if entry and entry.get("isin"):
                    info["isin"] = entry["isin"]
            info["fields"] = self.fields_for(
                row, listed, self._listing_fields(row["ticker"], listings) if exchange == "NSE" else None)
        except Exception:  # noqa: BLE001
            info["series"], info["fields"], listed = [], [], None
        try:
            if row["type"] == "stock" and exchange in ("NSE", "BSE"):
                symbol = urllib.parse.quote(row["ticker"], safe="")
                info["icon"] = f"{COMPANY_API}/logos/{symbol}"
                # Best effort: a cached profile is used at once, otherwise it is fetched in the background.
                profile = profiles.get(row["ticker"])
                if profile:
                    for key in ("name", "sector", "industry"):
                        if profile.get(key):
                            info[key] = profile[key]
                    if profile.get("oneLine"):
                        info["longDescription"] = profile["oneLine"]
                elif may_fetch:
                    with self.lock:
                        if row["ticker"] not in self._profile_queued:
                            self._profile_queued.add(row["ticker"])
                            self._profile_queue.put(row["ticker"])
        except Exception:  # noqa: BLE001
            pass
        # OpenTrader has no listingDate field in symbolInfo; the dialog shows longDescription, so put it there.
        try:
            if listed:
                info["longDescription"] = ("Listed " + listed + " · " + info["longDescription"]
                                           if info.get("longDescription") else "Listed " + listed)
        except Exception:  # noqa: BLE001
            pass
        elapsed = time.monotonic() - started
        if elapsed > 1.0:
            self.log(f"symbolInfo {ticker} took {elapsed:.1f}s", "warn")
        return info

    def quote(self, ticker):
        with self.lock:
            q = self.quotes.get(ticker)
            if not q or not q.get("price"):
                return None
            return self._quote_of(ticker, q)

    @staticmethod
    def _date_text(ts):
        return urllib.parse.quote(datetime.fromtimestamp(ts, TZ_IST).strftime("%Y-%m-%d %H:%M:%S"), safe="")

    def _history_one(self, token, interval, frm, to, oi=False, timeout=30):
        """Price bars, or an OI series ([time, value, value, value, value]) when `oi` is set."""
        path = (HISTORY_PATH.format(token=token, interval=interval)
                + f"?from={self._date_text(frm)}&to={self._date_text(to)}&oi=1")
        data = self._json(path, timeout=timeout)
        out = []
        for candle in (data.get("candles") or []):
            if not isinstance(candle, list) or len(candle) < 5:
                continue
            try:
                raw_time = str(candle[0])
                try:
                    when = datetime.fromisoformat(raw_time)  # Kite: "2026-10-22T00:00:00+0530"
                except ValueError:
                    when = datetime.strptime(raw_time, "%Y-%m-%d %H:%M:%S")  # older adapters
                if when.tzinfo is None:
                    when = when.replace(tzinfo=TZ_IST)
                t = int(when.timestamp())
                if interval == "day":
                    t = ist_midnight(when.timestamp())
                o, h, low, c = (num(candle[i]) for i in range(1, 5))
                v = num(candle[5], 0) or 0
            except (ValueError, TypeError):
                continue
            if None in (o, h, low, c):
                continue
            if oi:
                value = num(candle[6], 0) or 0
                if out and out[-1][0] == t:
                    out[-1] = [t, value, value, value, value]
                else:
                    out.append([t, value, value, value, value])
            elif out and out[-1][0] == t:
                out[-1] = [t, out[-1][1], max(out[-1][2], h), min(out[-1][3], low), c,
                           (out[-1][5] or 0) + v]
            else:
                out.append([t, o, h, low, c, int(v)])
        out.sort(key=lambda b: b[0])
        return out

    @staticmethod
    def fields_for(row, listed=None, listing=None):
        """Instrument values the app's own Symbol Info does not show.

        Tick size and ISIN are built in (ISIN via API 10), and the lot is Point value, so those are not
        repeated here: scripts read them from syminfo and the dialog shows the built-in fields.
        """
        fields = []
        if row.get("expiry"):
            fields.append({"name": "Expiry", "value": row["expiry"]})
        if listed:
            fields.append({"name": "Listed", "value": listed})
        for key, label in (("face", "Face value"), ("series", "Series")):
            if listing and listing.get(key):
                fields.append({"name": label, "value": listing[key]})
        fields.extend(EXTRA_FIELDS)
        return fields[:50]

    @staticmethod
    def series_for(row):
        """Extra series (Plugin API 6): Kite serves open interest with oi=1 on F&O history.

        CUSTOMONE is a sample of five values packed in one bar's OHLCV slots; only the symbols in
        CUSTOMONE_SYMBOLS declare it, so scripts on other symbols cannot read made-up numbers from it.
        """
        series = ["OI"] if row["type"] in ("futures", "option") else []
        if f'{row["exchange"]}:{row["ticker"]}' in CUSTOMONE_SYMBOLS:
            series.append({"name": CUSTOMONE_NAME, "description": "Custom One (five sample values)",
                           "pricescale": 1})
        series.extend(EXTRA_SERIES)
        return series

    def _series_row(self, ticker):
        """An extra series' ticker (`<symbol>_OI`, `<symbol>_CUSTOMONE`) → its (base row, series name), or None."""
        for name in ["OI", CUSTOMONE_NAME] + list(EXTRA_SERIES):
            suffix = "_" + name
            if ticker.upper().endswith(suffix.upper()):
                base = ticker[:-len(suffix)]
                row = self.instruments.row(base)
                if row is None and ":" not in base:
                    row = next((r for r in self.instruments.rows if r["ticker"].upper() == base.upper()), None)
                if row is None:
                    return None
                if name == CUSTOMONE_NAME and f'{row["exchange"]}:{row["ticker"]}' not in CUSTOMONE_SYMBOLS:
                    return None
                return row, name
        return None

    def _live_bar(self, ticker, resolution, frm, to, count_back):
        """The current forming bar, already built from the tick stream — answer a refresh without calling Kite.

        Kite's quote/full packet carries the day's (or minute's) open/high/low, the last price and cumulative volume.
        `on_ticks` turns those into the same OHLCV bar the history endpoint would return, so a "newest one bar"
        refresh — including the OI series' — can be served from the cache.
        """
        if not 1 <= (count_back or 0) <= 2:
            return None
        q = self.quotes.get(ticker)
        if not q:
            return None
        now = self.app_clock_ms() / 1000
        if resolution == "1D":
            bar, stamp = q.get("day"), ist_midnight(now)
        elif resolution == "1":
            bar, stamp = q.get("minute"), now // 60 * 60
        else:
            return None
        if not bar or bar[0] != stamp or frm > stamp or to < stamp:
            return None
        return [list(bar)]

    @staticmethod
    def customone_values(when):
        """Five sample values of one bar, stable for its time: 10..50 plus a slow step. A script reads them as
        [open, high, low, close, volume] of <symbol>_CUSTOMONE, so one request.security gives all five."""
        step = float((int(when) // 60) % 1000)
        return [step + 10, step + 20, step + 30, step + 40, step + 50]

    def _customone_bars(self, ticker, resolution, frm, to, count_back):
        """Sample series: take the base symbol's real bar times, put five sample values in each bar's slots."""
        suffix = "_" + CUSTOMONE_NAME
        base = ticker[:-len(suffix)] if ticker.upper().endswith(suffix.upper()) else ticker
        source = self.bars(base, resolution, frm, to, count_back)
        return [[bar[0]] + self.customone_values(bar[0]) for bar in source]

    def bars(self, ticker, resolution, frm, to, count_back):
        series = self._series_row(ticker)
        row = series[0] if series else self.instruments.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", -32004)
        interval = self._interval_for(resolution)
        cached = self._live_bar(ticker, resolution, frm, to, count_back)
        if cached is not None:
            self._perf["cached_bars"] += 1
            return cached
        if series and series[1] == CUSTOMONE_NAME:
            return self._customone_bars(ticker, resolution, frm, to, count_back)
        # Kite's personal OMS caps a call at 2 days of seconds, 60 days of minutes, 400 of hours and 2000 of days.
        family = ("second" if interval.endswith("second") else "hour" if interval in HOUR_INTERVALS
                  else "day" if interval == "day" else "minute")
        step = CHUNK_DAYS[family] * 86400  # broker caps live in kiteenctoken.py, not in settings
        # Intraday: only the newest chunk — the app pages backwards on scroll. Daily: fill the whole asked window,
        # because 3M/12M charts aggregate the single answer and never scroll to fetch older pages themselves.
        start = max(frm, to - step + 1)
        merged = {}
        page_start, page_to, pages = start, to, 0
        while True:
            pages += 1
            try:
                page = self._history_one(row["token"], interval, page_start, page_to, oi=bool(series))
            except PluginError as e:
                self.log(f"history {ticker} {resolution}: {e}", "warn")
                raise
            for bar in page:
                merged[bar[0]] = bar
            # Seconds are capped to two days per Kite call. A weekend/holiday at the newest end
            # would otherwise answer zero bars, so keep paging back to the last trading session.
            multi = interval == "day" or (resolution in SECOND_INTERVALS and not page)
            if not multi or (not page and interval == "day") or page_start <= frm or pages >= MAX_DAILY_PAGES:
                break
            older_to = (page[0][0] - 86400) if page else (page_start - 1)
            if older_to < frm:
                break
            page_to = older_to
            page_start = max(frm, page_to - step + 1)
        out = [merged[t] for t in sorted(merged)]
        if count_back and len(out) > count_back:
            out = out[-count_back:]
        return out



# ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
# 2. The connection to OpenTrader (the template's, unchanged except for the finer-grained source locking).
# ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────






def connection():
    addr = os.environ.get("OPENTRADER_PLUGIN_ADDR")
    if addr:
        host, port = addr.rsplit(":", 1)
        return host, int(port), os.environ["OPENTRADER_PLUGIN_ID"], os.environ["OPENTRADER_PLUGIN_TOKEN"]
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(local_app_data(), DEV_CONNECTION_FILE)
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    return c["host"], int(c["port"]), c["plugin"], c["token"]


class Plugin:
    def __init__(self, source):
        self.source = source
        source.plugin = self
        self.sock = None
        self.send_lock = threading.Lock()
        self.alive = False

    def send(self, message):
        line = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        with self.send_lock:
            self.sock.sendall(line)

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def send_many(self, messages):
        """One socket write for a whole frame's notifications — far fewer syscalls on a large watchlist."""
        if not messages:
            return
        payload = "".join(json.dumps(m, separators=(",", ":")) + "\n" for m in messages).encode("utf-8")
        with self.send_lock:
            self.sock.sendall(payload)

    def log(self, message, level="info", category="api"):
        self.source.log(message, level, category)

    def push_quote(self, ticker):
        q = self.source.quote(ticker)
        if q:
            self.notify("data.quote", q)

    def push_watchlists(self):
        if self.source.send_watchlists():
            self.log(f"data.watchlists: {len(self.source.merged_watchlists())} lists")

    def push_state(self):
        state = self.source.state()
        self.source.log(f"broker.state: connected={state['connected']} "
                        f"balance={state['account']['balance']} equity={state['account']['equity']} "
                        f"positions={len(state['positions'])} orders={len(state['orders'])}", "debug")
        self.notify("broker.state", state)

    def events(self, events):
        for event in events:
            self.notify("broker.event", event)
        if events:
            self.push_state()

    def handle(self, method, p):
        s = self.source
        if method == "ping":
            return {}
        if method == "data.search":
            return {"symbols": s.search(p.get("query", ""))[:50]}
        if method == "data.symbolInfo":
            return s.symbol_info(p["ticker"])
        if method == "data.bars":
            resolution = p["resolution"]
            frm, to, count_back = int(p["from"]), int(p["to"]), int(p.get("countBack", 2000))
            bars = s.bars(p["ticker"], resolution, frm, to, count_back)
            window = (f"{datetime.fromtimestamp(frm, TZ_IST):%d/%m/%Y}"
                      f"–{datetime.fromtimestamp(to, TZ_IST):%d/%m/%Y}")
            self.log(f"data.bars {p['ticker']} {resolution}: {len(bars)} bars "
                     f"({window}, countBack={count_back})")
            return {"bars": bars}
        if method == "data.events":
            # The app asks for events on any chart symbol. Only stocks can have corporate actions on Kite — answer
            # derivatives and indices at once, without a master lookup, a REST call or a log line.
            ticker = p["ticker"]
            row = s.instruments.row(ticker)
            if row is None or row["type"] != "stock":
                return {"events": []}
            events = s.events_for(ticker)
            self.log(f"data.events {ticker}: {len(events)} events")
            return {"events": events}
        if method == "broker.getState":
            return s.state()
        if method == "broker.resolveSymbol":
            return {"ticker": s.resolve_symbol(p.get("symbol"), p.get("ticker"))}
        if method == "broker.instrument":
            return s.instrument(p["ticker"])
        if method == "broker.selectAccount":
            return {}
        if method == "broker.place":
            order_id, events = s.place(p)
            self.events(events)
            return {"orderId": order_id}
        if method == "broker.modify":
            self.events(s.modify(p))
            return {}
        if method == "broker.cancel":
            self.events(s.cancel(p["orderId"]))
            return {}
        if method == "broker.closePosition":
            self.events(s.close_position(p["positionId"], p.get("qty")))
            return {}
        if method == "broker.setPositionBrackets":
            s.set_position_brackets(p["positionId"], p.get("takeProfit"), p.get("stopLoss"))
            return {}
        raise PluginError(f"Unknown method {method}", -32601)

    def on_request(self, message):
        try:
            result = self.handle(message["method"], message.get("params") or {})
            self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})
        except AuthError as e:
            self.send({"jsonrpc": "2.0", "id": message["id"],
                       "error": {"code": -32000, "message": self.source.clean(str(e))}})
            self.source.auth_failed()
        except PluginError as e:
            if message.get("method", "").startswith("broker."):
                self.log(f"{message['method']} failed: {e}", "warn")
            self.send({"jsonrpc": "2.0", "id": message["id"],
                       "error": {"code": e.code, "message": self.source.clean(str(e))}})
        except (KeyError, TypeError, ValueError) as e:
            self.send({"jsonrpc": "2.0", "id": message["id"],
                       "error": {"code": -32602, "message": f"Bad parameters: {self.source.clean(str(e))}"}})
        except Exception as e:  # noqa: BLE001 - any failure is answered, never left hanging
            self.send({"jsonrpc": "2.0", "id": message["id"],
                       "error": {"code": -32000, "message": self.source.clean(str(e))}})

    def on_notification(self, method, p):
        if method == "plugin.configure":
            self.source.configure(p.get("settings", {}), p.get("provides"))
            if self.source.broker_enabled:
                self.push_state()
        elif method == "plugin.clock":
            self.source.set_clock(p)
        elif method == "data.subscribe":
            self.source.set_subscriptions(p.get("tickers", []))
        elif method in ("broker.watchQuote", "broker.watchDepth"):
            self.source.set_watch(method, p.get("tickers", []))
        elif method == "plugin.promptAnswer":
            self.source.on_prompt_answer(p.get("id"), p.get("value"))
        # data.watchTicks: no tick charts in this plugin.

    def run_once(self):
        host, port, plugin, token = connection()
        self.sock = socket.create_connection((host, port), timeout=10)
        reader = self.sock.makefile("r", encoding="utf-8", newline="\n")
        self.send({"jsonrpc": "2.0", "id": 1, "method": "hello",
                   "params": {"plugin": plugin, "token": token, "api": API, "version": PLUGIN_VERSION}})
        welcome = json.loads(reader.readline() or "{}")
        if "error" in welcome:
            raise PluginError(welcome["error"].get("message", "refused"))
        self.sock.settimeout(None)
        self.alive = True
        app_name = welcome.get("result", {}).get("app", "OpenTrader")
        app_api = welcome.get("result", {}).get("api")
        self.log(f"Connected to {app_name} (Plugin API {app_api})")
        self.source.toast("info", f"Connected to {app_name} — Plugin API {app_api}, preparing data")
        self.push_watchlists()
        for line in reader:
            if not line.strip():
                continue
            message = json.loads(line)
            if "method" in message and "id" in message:
                threading.Thread(target=self.on_request, args=(message,), daemon=True).start()
            elif "method" in message:
                self.on_notification(message["method"], message.get("params") or {})
        self.alive = False
        if self.source.ws is not None:
            self.source.ws.stop.set()

    def run(self):
        """Started by the app: end when the connection ends (the app starts us again). Run by hand: retry."""
        started_by_app = "OPENTRADER_PLUGIN_ADDR" in os.environ
        while True:
            try:
                self.run_once()
                print("The app closed the connection", flush=True)
            except PluginError as e:
                print(f"Refused: {e}", flush=True)
            except (OSError, ValueError) as e:
                print(f"Not connected ({e})", flush=True)
            self.alive = False
            if started_by_app:
                sys.exit(1)
            time.sleep(3)


if __name__ == "__main__":
    Plugin(ZerodhaSource()).run()
