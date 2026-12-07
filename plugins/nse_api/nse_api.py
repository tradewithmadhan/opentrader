#!/usr/bin/env python3
"""Data-only source module for the official exchange charting API.

This module is the swappable counterpart of `kiteenctoken.py`: the protocol core imports it and never
names a source. It provides the symbol master and historical OHLCV over plain HTTP with a warmed
browser session. There is no login, no credential, and no live stream, so every live-price, depth
and order method is either a no-op or an explicit "not supported" error.
"""
import base64
import gzip
import http.client
import json
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
IST_OFFSET = 19800  # seconds: IST wall clock read as UTC, the way the source encodes its dates


class Identity:
    id = "nse-api"
    name = "NSE"
    exchange = "NSEAPI"
    log_prefix = "nse"
    dev_connection_file = f"OpenTraderPlugins/{id}-dev.json"

    @classmethod
    def log_file(cls, category):
        return f"{cls.log_prefix}-{category}.log"

    @classmethod
    def thread_name(cls, suffix):
        return f"{cls.name}{suffix}"


class PluginError(Exception):
    """An error answered to the app; `message` is shown to the user."""

    def __init__(self, message, code=-32000):
        super().__init__(message)
        self.code = code


class AuthError(Exception):
    """Kept for the core's exception path; this source never authenticates."""


API_BASE = "https://charting.nseindia.in"
MASTER_PATH = "/v1/exchanges/allSymbols"
HISTORY_PATH = "/v1/charts/symbolHistoricalData"
WARM_URL = API_BASE + "/"

# App resolution → (chart type, interval seconds). The source has no sub-minute bars and no stream.
INTERVALS = {
    "1": "1minute", "5": "5minute", "10": "10minute", "15": "15minute",
    "30": "30minute", "60": "60minute", "1D": "day", "1W": "week", "1M": "month",
}
SECOND_INTERVALS = {}
SERVED_INTERVALS = list(INTERVALS)
HOUR_INTERVALS = {"60minute"}
DAY_FAMILY_INTERVALS = {"day", "week", "month"}  # one API call serves the whole history
# Measured live: intraday is capped at ~30 days, daily/weekly/monthly reach back to 1995 in one call.
CHUNK_DAYS = {"second": 1, "minute": 30, "hour": 365, "day": 11650}
HISTORY_DAYS_MAX = {"minute": 30, "day": 11650}
MAX_DAILY_PAGES = 2
HISTORY_CALLS_PER_SEC = 50  # a polite ceiling; calls beyond it are paced, not failed
MASTER_CACHE_VERSION = 2
CONTINUOUS_SUFFIX = "1!"
ALL_EXCHANGES = {Identity.exchange}

INDEX_NAMES = {
    "NIFTY 50": "NIFTY", "NIFTY NEXT 50": "NIFTYNXT50",
    "NIFTY FIN SERVICE": "FINNIFTY", "NIFTY BANK": "BANKNIFTY",
    "NIFTY MID SELECT": "MIDCPNIFTY", "INDIA VIX": "INDIAVIX",
    "NIFTY 100": "NIFTY100", "NIFTY 200": "NIFTY200", "NIFTY 500": "NIFTY500",
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Origin": API_BASE,
    "Referer": WARM_URL,
}
RETRY_STATUS = {401, 403, 429}


def _sleep(seconds):
    time.sleep(seconds)


def num(value, default=None):
    """A number that arrives as a string, blank, or not at all."""
    if isinstance(value, bool):
        return default
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def clean_symbol(ticker, exchange):
    """The symbol users type: index names shortened, cash series suffixes removed."""
    text = str(ticker or "").strip()
    if text in INDEX_NAMES:
        return INDEX_NAMES[text]
    if exchange == Identity.exchange:
        base, sep, suffix = text.rpartition("-")
        if sep and suffix.upper() in ("EQ", "BE", "BZ", "SM", "ST"):
            return base.upper()
    return re.sub(r"\s+", "", text).upper()


def _classify(raw, api_type, instrument_type):
    """One app exchange (NSEAPI); type + instrumentType + suffix decide the instrument kind."""
    kind = str(api_type or "").strip().lower()
    symbol = str(raw or "").strip().upper()
    try:
        itype = int(instrument_type)
    except (TypeError, ValueError):
        itype = None
    if "index" in kind or (kind == "equity" and itype == 0):
        return Identity.exchange, "index"
    if symbol.endswith("FUT") or "futures" in kind:
        return Identity.exchange, "futures"
    if symbol.endswith("CE") or symbol.endswith("PE") or "option" in kind:
        return Identity.exchange, "option"
    return Identity.exchange, "stock"


def _api_type(row):
    """The source's symbolType, normalised for futures/options."""
    raw = str(row.get("api_type") or "").strip()
    if row.get("type") == "futures":
        return "Futures"
    if row.get("type") == "option":
        return "Options"
    return raw or "Equity"


def parse_master_csv(text):
    """The source's allSymbols JSON → rows in the core's instrument shape."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    rows = data.get("data") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("symbol") or "").strip()
        if not raw:
            continue
        try:
            token = int(str(item.get("scripcode") or "").strip())
        except ValueError:
            continue
        api_type = str(item.get("type") or "").strip()
        instrument_type = num(item.get("instrumentType"))
        description = str(item.get("description") or "").strip() or raw
        exchange, kind = _classify(raw, api_type, instrument_type)
        ticker = clean_symbol(raw, exchange)
        out.append({
            "exchange": exchange, "ticker": ticker, "token": token,
            "symbol": ticker, "api_symbol": raw, "api_type": api_type,
            "api_instrument_type": instrument_type,
            "kite_exchange": str(item.get("exchange") or "NSE").strip().upper(),
            "name": description, "description": description, "type": kind,
            "tick": 0.05, "lot": 1, "expiry": "",
        })
    return out


def wire_id(row):
    return row["token"]


def stream_stats(ws):
    return 0, 0


class Session:
    """A tiny cookie jar: warm the charting site once, then send its cookies on every GET."""

    def __init__(self, timeout=10):
        self.timeout = timeout
        self.cookies = {}
        self.warmed = False
        self.last_status = 0

    @staticmethod
    def _cookie_pair(value):
        name, _, data = value.partition("=")
        return name.strip(), data.split(";", 1)[0].strip()

    def _once(self, url, headers=None, redirects=3):
        parts = urllib.parse.urlsplit(url)
        if not parts.hostname or parts.scheme not in ("http", "https"):
            return 0, ""
        secure = parts.scheme == "https"
        conn = (http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=self.timeout)
                if secure else http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=self.timeout))
        request_headers = dict(HEADERS)
        request_headers["Accept-Encoding"] = "gzip, deflate"
        if self.cookies:
            request_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in sorted(self.cookies.items()))
        request_headers.update(headers or {})
        try:
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            conn.request("GET", path, headers=request_headers)
            response = conn.getresponse()
            self.last_status = response.status
            raw = response.read()
            for key, value in response.getheaders():
                if key.lower() != "set-cookie":
                    continue
                name, data = self._cookie_pair(value)
                if not name:
                    continue
                if "; max-age=0" in value.lower() or "; expires=thu, 01 jan 1970" in value.lower():
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = data
            if response.status in (301, 302, 303, 307, 308) and redirects:
                location = response.getheader("Location")
                if location:
                    return self._once(urllib.parse.urljoin(url, location), headers, redirects - 1)
            if (response.getheader("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            return response.status, raw.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - a data source must never take the plugin down
            self.last_status = 0
            return 0, ""
        finally:
            conn.close()

    def warm(self, base):
        if self.warmed and self.cookies:
            return
        self.warmed = True
        self._once(base + "/", {"Accept": "text/html,application/xhtml+xml,*/*"})

    def get(self, url, base, retries=1):
        for attempt in range(retries + 1):
            self.warm(base)
            status, body = self._once(url)
            if status == 200:
                return body
            if status in RETRY_STATUS and attempt < retries:
                self.cookies.clear()
                self.warmed = False
                time.sleep(0.3)
                continue
            return ""
        return ""


class Client:
    """One warmed session shared by the master and history calls, with a history-call budget."""

    def __init__(self, timeout=10):
        self.session = Session(timeout)
        self._guard = threading.Lock()
        self._budget_lock = threading.Lock()
        self._tokens = float(HISTORY_CALLS_PER_SEC)
        self._refill_at = time.monotonic()

    def take_history_token(self):
        """Pace history GETs to the per-second ceiling; the master fetch is not budgeted."""
        while True:
            with self._budget_lock:
                now = time.monotonic()
                self._tokens = min(float(HISTORY_CALLS_PER_SEC),
                                   self._tokens + (now - self._refill_at) * HISTORY_CALLS_PER_SEC)
                self._refill_at = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                wait = (1 - self._tokens) / HISTORY_CALLS_PER_SEC
            _sleep(wait)

    def get(self, url, base=API_BASE, timeout=None, history=False):
        if history:
            self.take_history_token()
        with self._guard:
            if timeout is not None:
                self.session.timeout = timeout
            return self.session.get(url, base)


class Broker:
    """Data-only adapter: symbols and history, no stream and no orders."""

    def clock_ist(self):
        """IST time from the app's synced clock when the core provides one, else the computer's clock.

        The token's date and every history window have to agree with the app's market clock; an
        unsynced PC can otherwise ask for the wrong session even when the app shows the right one.
        """
        fn = getattr(self, "clock_ms", None)
        ms = fn() if callable(fn) else time.time() * 1000
        return datetime.fromtimestamp(ms / 1000, TZ_IST)

    @property
    def client(self):
        if getattr(self, "_api_client", None) is None:
            self._api_client = Client()
        return self._api_client

    def _base(self):
        return str(getattr(self, "_api_url_override", API_BASE)).rstrip("/")

    @property
    def exchanges(self):
        with self.instruments.lock:
            rows = list(self.instruments.rows)
        return sorted({r["exchange"] for r in rows} | ALL_EXCHANGES)

    # ── credentials: none ──
    AUTH_FIELDS = ()

    @staticmethod
    def clean_credential(value):
        return str(value or "").strip()

    def apply_credentials(self, settings):
        return None

    def credentials_changed(self, settings):
        return False

    def secret_values(self):
        return ()

    def credential_state(self):
        return "no credentials required"

    def auth_failed(self):
        return None

    def on_prompt_answer(self, prompt_id, value):
        return None

    # ── symbol master ──
    def fetch_master(self):
        url = self._base() + MASTER_PATH
        text = self.client.get(url, base=self._base(), timeout=30)
        if not text:
            raise PluginError(f"Symbol master not available (HTTP {self.client.session.last_status})")
        return text

    @staticmethod
    def build_continuous(instruments, rows):
        return None  # no synthetic continuous futures in this source

    # ── history ──
    def _interval_for(self, resolution):
        interval = INTERVALS.get(str(resolution).upper())
        if interval is None:
            raise PluginError(f"Resolution {resolution} is not served by this source", -32602)
        return interval

    def _history_one(self, row, interval, frm, to, oi=False, timeout=30):
        if oi:
            return []  # the source has no open-interest series
        if interval == "day":
            chart_type, seconds = "D", 1
        elif interval == "week":
            chart_type, seconds = "W", 1
        elif interval == "month":
            chart_type, seconds = "M", 1
        elif interval.endswith("minute"):
            chart_type = "I"
            seconds = int(interval[:-6]) * 60
        else:
            raise PluginError(f"Unsupported interval {interval}", -32602)
        token = base64.b64encode(
            f"{row['token']}-{self.clock_ist():%d%m%Y}".encode("utf-8")).decode("ascii")
        params = {
            "token": token,
            "fromDate": str(int(frm) + IST_OFFSET),
            "toDate": str(int(to) + IST_OFFSET),
            "symbol": row.get("api_symbol") or row["ticker"],
            "symbolType": _api_type(row),
            "chartType": chart_type,
            "timeInterval": str(seconds),
        }
        url = self._base() + HISTORY_PATH + "?" + urllib.parse.urlencode(params)
        text = self.client.get(url, base=self._base(), timeout=timeout, history=True)
        if not text:
            status = self.client.session.last_status
            transient = -32005 if status in RETRY_STATUS or status == 0 else -32000
            raise PluginError(f"History not available (HTTP {status})", transient)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise PluginError("History response was not JSON") from exc
        rows = data.get("data") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        out = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            when = num(item.get("time"))
            price = [num(item.get(key)) for key in ("open", "high", "low", "close", "volume")]
            if when is None or any(v is None for v in price):
                continue
            # The source sends IST wall-clock time encoded as UTC; turn it back into a real instant.
            ts = int(when) // 1000 - IST_OFFSET
            local = datetime.fromtimestamp(ts, TZ_IST)
            if chart_type == "I":
                ts = (ts // seconds) * seconds
                minutes = local.hour * 60 + local.minute
                if not (9 * 60 <= minutes <= 15 * 60 + 30):
                    continue
            else:
                ts = int(datetime(local.year, local.month, local.day, tzinfo=TZ_IST).timestamp())
            out[ts] = [ts] + price
        return [out[t] for t in sorted(out)]

    # ── no live stream ──
    def _start_ws(self, generation):
        return None

    def forward_subscription(self):
        return None

    def on_ticks(self, ticks):
        return None

    # ── no corporate actions from this source ──
    def fetch_corporate_events(self, wire, start, end, chunk_days):
        return []

    @staticmethod
    def wire_events(events):
        return []

    # ── broker capability is not provided: every order call is explicit ──
    def broker_watchlists(self):
        return []

    def state(self):
        return {
            "connected": False,
            "account": {"balance": 0, "equity": 0, "margin": 0},
            "positions": [], "orders": [], "executions": [],
            "capabilities": {"orderTypes": [], "partialClose": False,
                             "modifyOrders": False, "brackets": False,
                             "positionBrackets": False},
            "positionMode": "netting",
        }

    def resolve_symbol(self, symbol, ticker):
        raise PluginError("Trading is not available in this source", -32601)

    def instrument(self, ticker):
        raise PluginError("Trading is not available in this source", -32601)

    def place(self, params):
        raise PluginError("Trading is not available in this source", -32601)

    def modify(self, params):
        raise PluginError("Trading is not available in this source", -32601)

    def cancel(self, order_id):
        raise PluginError("Trading is not available in this source", -32601)

    def close_position(self, position_id, qty):
        raise PluginError("Trading is not available in this source", -32601)

    def set_position_brackets(self, position_id, take_profit, stop_loss):
        raise PluginError("Trading is not available in this source", -32601)
