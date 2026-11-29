#!/usr/bin/env python3
"""OpenTrader plugin: FYERS — market data and trading over the public FYERS v3 API.

One Python file, standard library only. The user authenticates in the system browser: the plugin
runs a loopback listener, opens the broker's OAuth URL and stores the daily token in its own data
folder. REST is used for masters, history, quotes and orders; the live stream is a quote poller in
this first version (the broker's binary socket can be added later without changing the app).

Run it:
  - during development:  python plugin.py
  - when installed:      the app starts the executable and passes the connection in the environment.
"""
import base64
import binascii
import gzip
import hashlib
import http.client
import http.server
import json
import os
import queue
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser

import fyers_ws
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PLUGIN_ID = "fyers"
PLUGIN_VERSION = "0.2.1"
# API 12: password settings, a per-plugin data folder, the app's clock and our server time.
API = 12
DEV_CONNECTION_FILE = "OpenTraderPlugins/fyers-dev.json"

REST_HOST = "api-t1.fyers.in"
MASTER_HOST = "public.fyers.in"
REST_BASE = "https://" + REST_HOST
MASTER_BASE = "https://public.fyers.in/sym_details/"
MASTERS = ("NSE_CM", "NSE_FO", "NSE_CD", "NSE_COM", "BSE_CM", "BSE_FO", "MCX_COM")
TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
BUSY = -32005  # the app retries these with backoff
UNKNOWN = -32004

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
AUTH_URL = REST_BASE + "/api/v3/generate-authcode"
TOKEN_URL = REST_BASE + "/api/v3/validate-authcode"

SESSIONS = {
    "NSE": "0915-1530", "BSE": "0915-1530", "NSE_INDEX": "0915-1530", "BSE_INDEX": "0915-1530",
    "MCX": "0900-2300", "MCX_INDEX": "0900-2300", "CDS": "0900-1700", "COM": "0900-2300",
}
DEFAULT_SESSION = "0915-1530"
# The app builds weeks and months from day bars; it needs "1D" (not "D") to offer the day timeframe.
SERVED_INTERVALS = ["1", "2", "3", "5", "10", "15", "20", "30", "60", "120", "240",
                    "5S", "10S", "15S", "30S", "45S", "1D"]
HISTORY_DAYS = {"minute": 100, "day": 366, "second": 30}
KINDS = {"CE": "option", "PE": "option", "XX": "futures", "FUT": "futures"}


def num(v, default=None):
    if isinstance(v, bool):
        return default
    if isinstance(v, (int, float)) and v == v:
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return default
    return default


def first_of(d, *keys, default=None):
    if not isinstance(d, dict):
        return default
    for key in keys:
        if key in d and d[key] not in (None, ""):
            return d[key]
    return default


def clean(text, secret=""):
    text = str(text or "")
    if secret:
        text = text.replace(secret, "***")
    return text[:400]


class PluginError(Exception):
    def __init__(self, message, code=-32000):
        super().__init__(message)
        self.code = code


def local_app_data():
    if sys.platform == "win32":
        return os.environ["LOCALAPPDATA"]
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support")
    return os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def plugin_data_dir():
    env = os.environ.get("OPENTRADER_PLUGIN_DATA")
    return Path(env) if env else Path(local_app_data()) / "OpenTraderPlugins" / PLUGIN_ID


def log_file():
    return plugin_data_dir() / "fyers.log"


def write_log(message, level="info", secret=""):
    """Append a line to the plugin's data folder so a failed connection can still be read later."""
    line = f"{datetime.now(TZ_IST).strftime('%Y-%m-%d %H:%M:%S')} [{level}] {clean(message, secret)}\n"
    try:
        path = log_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def ist_midnight(ts):
    d = datetime.fromtimestamp(ts, TZ_IST).date()
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ_IST).timestamp())


def connection():
    """Where to connect: the app gives host:port plus the id and token in separate variables."""
    addr = os.environ.get("OPENTRADER_PLUGIN_ADDR")
    if addr:
        host, port = addr.rsplit(":", 1)
        return host, int(port), os.environ["OPENTRADER_PLUGIN_ID"], os.environ["OPENTRADER_PLUGIN_TOKEN"]
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(local_app_data()) / DEV_CONNECTION_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["host"], int(data["port"]), data["plugin"], data["token"]


class Instruments:
    """Day-stamped symbol masters, one JSON file per segment, cached on disk."""

    def __init__(self, source):
        self.source = source
        self.lock = threading.RLock()
        self.rows = {}
        self.day = {}
        self.cache_dir = plugin_data_dir() / "cache"
        self.loading = {}
        self.unavailable = {}
        self.catalog = None

    def _path(self, segment, day):
        return self.cache_dir / f"{segment}-{day}.json"

    def today(self):
        return datetime.now(TZ_IST).strftime("%Y-%m-%d")

    def prune(self):
        today = self.today()
        try:
            for path in self.cache_dir.glob("*.json"):
                parts = path.stem.split("-")
                if len(parts) >= 4 and "-".join(parts[-3:]) != today:
                    path.unlink()
        except OSError:
            pass

    def rows_for(self, segment):
        day = self.today()
        with self.lock:
            if self.day.get(segment) == day:
                return self.rows.get(segment) or []
            event = self.loading.get(segment)
            if event is None:
                event = self.loading[segment] = threading.Event()
                mine = True
            else:
                mine = False
        if not mine:
            event.wait(120)
            with self.lock:
                return self.rows.get(segment) or []
        rows = None
        try:
            try:
                with open(self._path(segment, day), encoding="utf-8") as f:
                    rows = json.load(f)
            except (OSError, ValueError):
                rows = self.source.fetch_master(segment)
                if isinstance(rows, list):
                    self.cache_dir.mkdir(parents=True, exist_ok=True)
                    with open(self._path(segment, day), "w", encoding="utf-8") as f:
                        json.dump(rows, f)
            if isinstance(rows, list):
                with self.lock:
                    self.rows[segment], self.day[segment] = rows, day
                    self.unavailable.pop(segment, None)
                    self.catalog = None
        finally:
            with self.lock:
                self.loading.pop(segment, None)
                event.set()
        return rows or []

    def peek(self, segment):
        day = self.today()
        with self.lock:
            if self.day.get(segment) == day:
                return self.rows.get(segment) or []
        try:
            with open(self._path(segment, day), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def landed(self, segment):
        return bool(self.peek(segment)) or self.day.get(segment) == self.today()

    def all_rows(self):
        out = []
        exchanges = set(getattr(self.source, "exchanges", []))
        for segment in MASTERS:
            for row in self.peek(segment):
                if not isinstance(row, dict):
                    continue
                ticker = str(row.get("symTicker") or "")
                if exchanges and ticker.split(":", 1)[0].upper() not in exchanges:
                    continue
                out.append((segment, row))
        return out

    def catalog_get(self):
        with self.lock:
            if self.catalog is not None:
                return self.catalog
        out = []
        for segment, row in self.all_rows():
            ticker = str(row.get("symTicker") or "").strip()
            if not ticker:
                continue
            name = str(first_of(row, "exSymName", "symDetails") or "").strip()
            out.append((ticker.upper(), name.upper(), ticker, self.source.kind_of(segment, row),
                        self.source.display_name(name, row)))
        with self.lock:
            self.catalog = out
        return out


class FyersSource:
    POLL_EVERY = 1.0

    def __init__(self):
        self.plugin = None
        self.lock = threading.RLock()
        self.settings = {}
        self.app_id = ""
        self.secret_id = ""
        self.exchanges = ["NSE", "BSE", "MCX"]
        self.redirect_uri = "http://127.0.0.1:5000/fyers/callback"
        self.token = None
        self.token_at = 0.0
        self.rest_ok = False
        self.instruments = Instruments(self)
        self.quotes = {}
        self.minute_bars = {}
        self.day_bars = {}
        # The app asks for broker.state as soon as we connect, before the first books refresh.
        self.positions = []
        self.orders = []
        self.executions = []
        self.funds = {}
        self.subscribed = set()
        self.watched = set()
        self.watched_depth = set()
        self.ws = None
        self.depth = {}
        self._ws_at = 0.0
        self.last_poll = 0.0
        self.server_time_ms = 0.0
        self._server_time_sent = 0.0
        self.clock_offset_ms = 0.0
        self.clock_source = None
        self._login_thread = None
        self._login_busy = False
        self._rate_tokens = 8.0
        self._rate_at = time.monotonic()
        self._response_lock = threading.Lock()

    # ── clock ──
    def app_clock_ms(self):
        return time.time() * 1000 + self.clock_offset_ms

    def set_clock(self, params):
        offset = num(params.get("offset")) or 0
        source = params.get("source")
        with self.lock:
            changed = offset != self.clock_offset_ms or source != self.clock_source
            self.clock_offset_ms, self.clock_source = float(offset), source
        if changed:
            self.log(f"Server clock: source={source or 'computer'}, offset={offset:.0f} ms")

    def note_server_time(self, ms):
        if not ms or ms <= 0:
            return
        with self.lock:
            self.server_time_ms = float(ms)
            p = self.plugin
            now = time.time()
            if p and p.alive and now - self._server_time_sent >= 300:
                self._server_time_sent = now
                p.notify("data.serverTime", {"time": int(ms)})

    # ── settings and token ──
    def configure(self, settings):
        with self.lock:
            old_app = self.app_id
            self.settings = dict(settings)
            self.app_id = str(settings.get("appId") or "").strip()
            self.secret_id = str(settings.get("secretId") or "").strip()
            self.exchanges = [e.strip().upper() for e in
                              (settings.get("exchanges") or "NSE,BSE,MCX").split(",") if e.strip()]
            self.redirect_uri = str(settings.get("redirectUri") or self.redirect_uri).strip()
        if old_app != self.app_id:
            self.token = None
        if not self.token:
            self.load_token()
        if self.app_id and self.secret_id and not self.token:
            self.start_login()
        self.start_ws()
        threading.Thread(target=self._warm_masters, daemon=True, name="FyersMasters").start()

    def token_path(self):
        return plugin_data_dir() / "token.json"

    def load_token(self):
        try:
            data = json.loads(self.token_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("appId") == self.app_id and data.get("access_token"):
            self.token = str(data["access_token"])
            self.token_at = float(data.get("at") or 0)

    def save_token(self, token):
        path = self.token_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"appId": self.app_id, "access_token": token, "at": time.time()}),
                        encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        self.token = token
        self.rest_ok = True
        self.log("Logged in; the daily token is saved in the plugin's data folder")

    def start_login(self):
        with self.lock:
            if self._login_busy or not self.app_id or not self.secret_id:
                return
            self._login_busy = True
        self._login_thread = threading.Thread(target=self._login, daemon=True, name="FyersLogin")
        self._login_thread.start()

    def _login(self):
        """RFC 8252 loopback login: open the browser, catch the code, exchange it for a token."""
        prompt_id = "fyers-login"
        p = self.plugin
        state = binascii.hexlify(os.urandom(16)).decode()
        try:
            port = urllib.parse.urlsplit(self.redirect_uri).port or 8080
            holder = {}

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    if query.get("state") == [state] and query.get("auth_code"):
                        holder["code"] = query["auth_code"][0]
                    body = b"<html><body>You can close this tab and return to OpenTrader.</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            server = http.server.HTTPServer(("127.0.0.1", port), Handler)
            server.timeout = 1.0
            auth = (AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": self.app_id, "redirect_uri": self.redirect_uri,
                "response_type": "code", "state": state}))
            if p and p.alive:
                p.notify("plugin.prompt", {"id": prompt_id, "title": "FYERS login",
                                           "message": "Approve the login in your browser. This dialog closes when the token arrives.",
                                           "input": None, "image": None})
            webbrowser.open(auth)
            deadline = time.monotonic() + 300
            while not holder.get("code") and time.monotonic() < deadline:
                server.handle_request()
            server.server_close()
            code = holder.get("code")
            if not code:
                raise PluginError("The browser login was not completed in time")
            digest = hashlib.sha256(f"{self.app_id}:{self.secret_id}".encode()).hexdigest()
            answer = self._http("POST", REST_HOST, "/api/v3/validate-authcode",
                                json.dumps({"grant_type": "authorization_code",
                                            "appIdHash": digest, "code": code}).encode(),
                                headers={"Content-Type": "application/json"}, auth=False)
            data = json.loads(answer.decode("utf-8"))
            token = data.get("access_token") if str(data.get("s")) == "ok" else None
            if not token:
                raise PluginError(clean(data.get("message") or "The login was refused"))
            self.save_token(str(token))
            self.start_ws()
            if p and p.alive:
                p.toast("info", "FYERS connected — daily token saved")
        except Exception as e:  # noqa: BLE001 - a failed login is reported, never fatal
            self.log(f"login failed: {clean(str(e), self.secret_id)}", "warn")
            if p and p.alive:
                p.toast("warn", "FYERS login failed — check the app id, secret and redirect URI")
        finally:
            if p and p.alive:
                p.notify("plugin.promptDone", {"id": prompt_id})
            with self.lock:
                self._login_busy = False

    def forget_token(self):
        client = self.ws
        self.ws = None
        if client:
            client.close()
        self.token = None
        try:
            self.token_path().unlink(missing_ok=True)
        except OSError:
            pass
        self.log("The token was refused; starting a new browser login", "warn")
        self.start_login()

    # ── HTTP ──
    def _pace(self):
        with self._response_lock:
            now = time.monotonic()
            self._rate_tokens = min(8.0, self._rate_tokens + (now - self._rate_at) * 8.0)
            self._rate_at = now
            if self._rate_tokens < 1:
                time.sleep((1 - self._rate_tokens) / 8.0)
                self._rate_at = time.monotonic()
                self._rate_tokens = 0
            self._rate_tokens -= 1

    def _http(self, method, host, target, body=None, headers=None, auth=True, timeout=20):
        secure = True
        port = 443
        if "://" in host:
            scheme, host = host.split("://", 1)
            secure = scheme == "https"
        if ":" in host:
            host, text = host.rsplit(":", 1)
            port = int(text)
        conn = (http.client.HTTPSConnection(host, port, timeout=timeout) if secure
                else http.client.HTTPConnection(host, port, timeout=timeout))
        try:
            h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
            if auth and self.token:
                h["Authorization"] = f"{self.app_id}:{self.token}"
            h.update(headers or {})
            conn.request(method, target, body=body, headers=h)
            r = conn.getresponse()
            raw = r.read()
            if (r.getheader("Content-Encoding") or "").lower() == "gzip":
                raw = gzip.decompress(raw)
            date = r.getheader("Date")
            if date:
                import email.utils
                try:
                    ms = email.utils.parsedate_to_datetime(date).timestamp() * 1000
                    self.note_server_time(ms)
                except (TypeError, ValueError, OverflowError):
                    pass
            if r.status in (401, 403) and auth:
                raise PluginError("The FYERS token was refused", BUSY)
            if r.status == 429:
                raise PluginError("FYERS is rate limiting — the app will ask again later", BUSY)
            if r.status >= 500:
                raise PluginError(f"FYERS answered HTTP {r.status} — the app will ask again later", BUSY)
            if r.status != 200:
                raise PluginError(f"FYERS answered HTTP {r.status}")
            return raw
        except (OSError, http.client.HTTPException) as e:
            raise PluginError(f"FYERS is not reachable ({clean(str(e))})", BUSY) from None
        finally:
            conn.close()

    def api(self, method, path, body=None, host=None, whole=False):
        host = host or REST_HOST  # resolved at call time so tests can point it at the fake
        if not self.token:
            raise PluginError("The FYERS login is not done yet", BUSY)
        self._pace()
        target = path
        headers = None
        if body is not None:
            body = json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json"}
        raw = self._http(method, host, target, body, headers)
        try:
            answer = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise PluginError("FYERS answered invalid JSON")
        if not isinstance(answer, dict):
            raise PluginError("FYERS answered an unexpected shape")
        if str(answer.get("s")) != "ok":
            code = num(answer.get("code"))
            message = clean(answer.get("message") or "the request failed")
            if code in (-8, -15, -16, -17):
                self.forget_token()
                raise PluginError(f"FYERS token expired — logging in again ({message})", BUSY)
            if code in (-429,):
                raise PluginError(f"FYERS is rate limiting — the app will ask again later ({message})", BUSY)
            if code in (-300, -50, -51, -353, -99):
                raise PluginError(f"FYERS: {message}", UNKNOWN)
            raise PluginError(f"FYERS: {message}")
        self.rest_ok = True
        return answer if whole else answer.get("data", answer)

    # ── masters, search and symbol info ──
    def fetch_master(self, segment):
        path = f"/sym_details/{segment}_sym_master.json"
        try:
            raw = self._http("GET", MASTER_HOST, path, auth=False, timeout=60)
            data = json.loads(raw.decode("utf-8"))
            rows = []
            for key, row in (data.items() if isinstance(data, dict) else []):
                if isinstance(row, dict):
                    row.setdefault("symTicker", key)
                    rows.append(row)
            return rows
        except (PluginError, ValueError) as e:
            self.log(f"master {segment}: {clean(str(e))}", "warn")
            return None

    def _warm_masters(self):
        self.instruments.prune()
        for segment in MASTERS:
            try:
                self.instruments.rows_for(segment)
            except Exception:  # noqa: BLE001
                pass
        self.instruments.catalog = None
        p = self.plugin
        if p and p.alive:
            p.notify("data.symbolInfoChanged", {})
            p.toast("info", "Instrument masters ready — you can use the app")

    def row(self, ticker):
        for segment, row in self.instruments.all_rows():
            if str(row.get("symTicker") or "").upper() == ticker.upper():
                return row
        return None

    @staticmethod
    def kind_of(segment, row):
        symbol = str(row.get("symTicker") or "")
        if symbol.upper().endswith("-INDEX") or segment.upper().endswith("_INDEX"):
            return "index"
        opt = str(row.get("optType") or "").upper()
        if opt in ("CE", "PE"):
            return "option"
        # Cash rows use optType XX too: a future is one with a FUT symbol, an expiry or an FO master.
        if "FUT" in symbol.upper() or segment.upper().endswith("_FO") or row.get("expiryDate"):
            return "futures"
        return "stock"

    @staticmethod
    def display_name(name, row):
        name = str(name or "").strip()
        strike = num(row.get("strikePrice"))
        expiry = num(row.get("expiryDate"))
        parts = [name] if name else []
        if strike is not None and strike >= 0:
            parts.append(f"{strike:g}")
        if expiry and expiry > 0:
            parts.append(datetime.fromtimestamp(expiry, TZ_IST).strftime("%d-%b-%y").upper())
        return " ".join(parts) or str(row.get("symTicker") or "")

    def search(self, query, type_filter=None):
        want = str(type_filter or "").upper()
        q = query.strip().upper()
        _, sep, rest = q.partition(":")
        if sep and rest:
            q = rest
        out = []
        for symbol_up, name_up, ticker, kind, description in self.instruments.catalog_get():
            if want and want not in (kind.upper(), "FUT" if kind == "futures" else "",
                                     "OPT" if kind == "option" else "", "EQ" if kind == "stock" else ""):
                continue
            if q and not (symbol_up.startswith(q) or q in symbol_up or q in name_up):
                continue
            out.append({"ticker": ticker, "description": description, "type": kind})
            if len(out) >= 50:
                break
        return out

    def symbol_info(self, ticker):
        row = self.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", UNKNOWN)
        exchange = ticker.split(":", 1)[0]
        tick = num(row.get("tickSize")) or 0.05
        scale = max(2, int(round(1 / tick))) if tick < 1 else 100
        lot = num(row.get("minLotSize")) or 1.0
        kind = self.kind_of(exchange, row)
        info = {
            "description": self.display_name(first_of(row, "exSymName", "symDetails"), row),
            "type": kind,
            "currency": "INR",
            "timezone": "Asia/Kolkata",
            "session": SESSIONS.get(exchange, DEFAULT_SESSION),
            "pricescale": scale,
            "minmov": 1,
            "pointValue": lot,
            "intervals": list(SERVED_INTERVALS),
            "history": dict(HISTORY_DAYS),
            "root": str(first_of(row, "exSymName", "symDetails") or ticker.split(":")[-1]).upper(),
            "baseCurrency": "INR",
            "country": "IN",
            "volumeType": "base",
        }
        if row.get("isin"):
            info["isin"] = str(row["isin"])
        if kind in ("futures", "option") and row.get("expiryDate"):
            exp = num(row["expiryDate"])
            if exp and exp > 0:
                info["expiration"] = datetime.fromtimestamp(exp, TZ_IST).date().isoformat()
        return info

    def instrument(self, ticker):
        row = self.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", UNKNOWN)
        kind = self.kind_of(ticker.split(":", 1)[0], row)
        products = ["MIS", "NRML"] if kind in ("futures", "option") else ["MIS", "CNC"]
        default = str(self.settings.get("product") or "MIS").upper()
        return {"qtyMin": 1, "qtyStep": 1,
                "ticketFields": [{"id": "product", "label": "Product",
                                  "options": [{"value": v, "label": v} for v in products],
                                  "default": default if default in products else products[0]}]}

    def resolve_symbol(self, symbol, ticker):
        return symbol if self.row(symbol) else None

    # ── history ──
    def bars(self, ticker, resolution, frm, to, count_back):
        symbol = ticker  # FYERS wants the whole symbol, including the exchange and -EQ / -INDEX suffix
        interval = "1D" if resolution in ("D", "1D", "1W", "W", "1M", "M") else (
            resolution if resolution.endswith("S") else resolution)
        out = []
        end = to
        guard = 0
        # FYERS serves seconds only for the last 30 trading days; a wider first request comes back empty.
        span = 29 * 86400 if interval.endswith("S") else (366 * 86400 if interval == "1D" else 99 * 86400)
        while end >= frm and guard < 20 and (not count_back or len(out) < count_back):
            start = max(frm, end - span)
            params = {"symbol": symbol, "resolution": interval, "date_format": 0,
                      "range_from": int(start), "range_to": int(end), "cont_flag": 1}
            answer = self.api("GET", "/data/history?" + urllib.parse.urlencode(params))
            candles = answer.get("candles") if isinstance(answer, dict) else answer
            if not isinstance(candles, list) or not candles:
                break
            for c in candles:
                if not isinstance(c, list) or len(c) < 6:
                    continue
                try:
                    t, o, h, low, cl, v = [num(x) for x in c[:6]]
                except TypeError:
                    continue
                if None in (t, o, h, low, cl) or min(o, h, low, cl) <= 0 or h < low:
                    continue
                t = int(t)
                if interval in ("1D", "D", "1W", "W", "1M", "M"):
                    # FYERS' daily epochs are UTC; the app's live day bar sits at IST midnight.
                    # Without this the two stamps land on the same date as separate bars/gaps.
                    t = ist_midnight(t)
                out.append([t, o, h, low, cl, v or 0])
            if start == frm or len(candles) < 2:
                break
            end = start - 1
            guard += 1
        out.sort(key=lambda b: b[0])
        dedup = []
        for b in out:
            if dedup and dedup[-1][0] == b[0]:
                dedup[-1] = [b[0], dedup[-1][1], max(dedup[-1][2], b[2]), min(dedup[-1][3], b[3]), b[4], dedup[-1][5] + b[5]]
            else:
                dedup.append(b)
        return dedup[-count_back:] if count_back else dedup

    # ── live quotes: binary HSM socket, with the REST poll as fallback ──
    def _ws_conversion(self, symbols):
        if not symbols:
            return {}
        body = json.dumps({"symbols": list(symbols)}).encode("utf-8")
        raw = self._http("POST", REST_HOST, "/data/symbol-token", body,
                         headers={"Content-Type": "application/json", "Authorization": self.token},
                         auth=False, timeout=20)
        answer = json.loads(raw.decode("utf-8"))
        return answer.get("validSymbol") if str(answer.get("s")) == "ok" else {}

    def start_ws(self):
        if not self.token or not self.app_id:
            return
        try:
            fyers_ws.hsm_key(self.token)  # a socket token expires with the trading day
        except (ValueError, KeyError):
            self.forget_token()  # one browser login, guarded by _login_busy
            return
        with self.lock:
            if self.ws is not None:
                return
            self.ws = fyers_ws.HsmClient(self.token, self._ws_quote, self._ws_depth, self.log)
            client = self.ws
        try:
            symbols = set(self.subscribed) | set(self.watched) | set(self.watched_depth)
            client.start(symbols, self._ws_conversion(symbols))
            self._ws_at = time.monotonic()
            self.log(f"live socket started for {len(symbols)} symbol(s)")
        except Exception as e:  # noqa: BLE001 - the REST poll keeps working
            with self.lock:
                self.ws = None
            self.log(f"live socket unavailable ({clean(str(e))}); using REST quotes", "warn")

    def resubscribe(self):
        client = self.ws
        if not client or not client.connected.is_set():
            return
        symbols = set(self.subscribed) | set(self.watched) | set(self.watched_depth)
        try:
            client.subscribe(symbols, self._ws_conversion(symbols))
        except Exception as e:  # noqa: BLE001
            self.log(f"subscription update failed: {clean(str(e))}", "warn")

    def _ws_quote(self, symbol, value):
        price = num(value.get("ltp"))
        if price is None or price <= 0:
            return
        now = int(self.app_clock_ms() // 1000)
        q = {"time": now, "price": price,
             "open": num(value.get("open_price")), "high": num(value.get("high_price")),
             "low": num(value.get("low_price")),
             "prevClose": num(value.get("prev_close_price")),
             "volume": num(value.get("vol_traded_today"), 0) or 0,
             "bid": num(value.get("bid_price")), "ask": num(value.get("ask_price"))}
        ticker = symbol  # the conversion reply keys are the whole symbols we subscribed
        with self.lock:
            self.quotes[ticker] = q
            start = now // 60 * 60
            bar = self.minute_bars.get(ticker)
            if not bar or bar[0] != start:
                self.minute_bars[ticker] = [start, price, price, price, price, 0]
            else:
                bar = list(bar)
                bar[2], bar[3], bar[4] = max(bar[2], price), min(bar[3], price), price
                self.minute_bars[ticker] = bar
            dstart = ist_midnight(now)
            day = self.day_bars.get(ticker)
            if not day or day[0] != dstart:
                self.day_bars[ticker] = [dstart, q["open"] or price, q["high"] or price,
                                         q["low"] or price, price, q["volume"]]
            else:
                day = list(day)
                day[2], day[3] = max(day[2], q["high"] or price), min(day[3], q["low"] or price)
                day[4], day[5] = price, q["volume"] or day[5]
                self.day_bars[ticker] = day
        p = self.plugin
        if p and p.alive:
            p.notify("data.quote", self.quote(ticker))
            if ticker in self.watched_depth:
                book = self.book(ticker)
                if book:
                    p.notify("broker.depth", {"ticker": ticker, "snapshot": True,
                                              "bids": book.get("buy") or [], "asks": book.get("sell") or []})

    def _ws_depth(self, symbol, book):
        with self.lock:
            self.depth[symbol] = book

    def book(self, ticker):
        with self.lock:
            return self.depth.get(ticker)

    def poll_quotes(self, tickers):
        batch = [t for t in sorted(tickers) if t in self.subscribed][:50]
        if not batch:
            return
        symbols = ",".join(batch)  # the exchange and -EQ / -INDEX suffix are part of the FYERS symbol
        answer = self.api("GET", "/data/quotes?" + urllib.parse.urlencode({"symbols": symbols}))
        rows = answer.get("d") if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            return
        by_symbol = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = str(first_of(row, "symbol") or "")
            v = row.get("v")
            if symbol and isinstance(v, dict):
                by_symbol[symbol.upper()] = v
        now = int(self.app_clock_ms() // 1000)
        with self.lock:
            for ticker in batch:
                v = by_symbol.get(ticker.upper())
                if not v:
                    continue
                price = num(first_of(v, "lp", "ltp"))
                if price is None or price <= 0:
                    continue
                q = {"time": now, "price": price,
                     "open": num(first_of(v, "open_price", "open")),
                     "high": num(first_of(v, "high_price", "high")),
                     "low": num(first_of(v, "low_price", "low")),
                     "prevClose": num(first_of(v, "prev_close_price", "prevClose")),
                     "volume": num(first_of(v, "volume", "vol_traded_today"), 0) or 0,
                     "bid": num(first_of(v, "bid", "bid_price")),
                     "ask": num(first_of(v, "ask", "ask_price"))}
                self.quotes[ticker] = q
                start = now // 60 * 60
                bar = self.minute_bars.get(ticker)
                if not bar or bar[0] != start:
                    self.minute_bars[ticker] = [start, price, price, price, price, 0]
                else:
                    bar = list(bar)
                    bar[2], bar[3], bar[4] = max(bar[2], price), min(bar[3], price), price
                    self.minute_bars[ticker] = bar
                dstart = ist_midnight(now)
                day = self.day_bars.get(ticker)
                if not day or day[0] != dstart:
                    self.day_bars[ticker] = [dstart, q["open"] or price, q["high"] or price,
                                             q["low"] or price, price, q["volume"]]
                else:
                    day = list(day)
                    day[2], day[3] = max(day[2], q["high"] or price), min(day[3], q["low"] or price)
                    day[4], day[5] = price, q["volume"] or day[5]
                    self.day_bars[ticker] = day

    def quote(self, ticker):
        with self.lock:
            q = self.quotes.get(ticker)
            minute = list(self.minute_bars.get(ticker) or [])
            day = list(self.day_bars.get(ticker) or [])
        if not q:
            return None
        now = int(self.app_clock_ms() // 1000)
        minute_bar = self._minute_bar(minute, now // 60 * 60, q["price"])
        day_bar = list(day) if day and day[0] == ist_midnight(now) else [
            ist_midnight(now), q.get("open") or q["price"], q.get("high") or q["price"],
            q.get("low") or q["price"], q["price"], q.get("volume") or 0]
        day_bar = list(day_bar)
        day_bar[4] = q["price"]
        return {"ticker": ticker, "time": now, "price": q["price"], "prevClose": q.get("prevClose"),
                "bid": q.get("bid"), "ask": q.get("ask"), "minute": minute_bar, "day": day_bar}

    @staticmethod
    def _minute_bar(bar, start, price):
        if not bar or bar[0] != start:
            return [start, price, price, price, price, 0]
        bar = list(bar)
        bar[2], bar[3], bar[4] = max(bar[2], price), min(bar[3], price), price
        return bar

    def has_quotes(self):
        with self.lock:
            return any(self.quotes.get(t) for t in self.subscribed)

    # ── broker ──
    def refresh_books(self):
        funds = self.api("GET", "/api/v3/funds") or {}
        positions = self.api("GET", "/api/v3/positions") or []
        orders = self.api("GET", "/api/v3/orders") or []
        trades = self.api("GET", "/api/v3/tradebook") or []
        # A deployment may wrap the rows in `data`, or name them after the endpoint.
        def rows_of(value, *names):
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                for name in names:
                    if isinstance(value.get(name), list):
                        return value[name]
                data = value.get("data")
                if isinstance(data, list):
                    return data
                if isinstance(data, dict):
                    for name in names:
                        if isinstance(data.get(name), list):
                            return data[name]
            return []

        if isinstance(funds, dict) and not funds.get("fund_limit"):
            funds = first_of(funds, "data", default=funds)
        positions = rows_of(positions, "positions", "data")
        orders = rows_of(orders, "orderBook", "orders", "data")
        trades = rows_of(trades, "tradeBook", "trades", "data")
        fund_list = funds.get("fund_limit") if isinstance(funds, dict) else None
        values = {}
        if isinstance(fund_list, list):
            for f in fund_list:
                if isinstance(f, dict) and f.get("id") is not None:
                    values[int(f["id"])] = num(first_of(f, "equityAmount", "amount"), 0) or 0
        balance = values.get(10, values.get(1, 0.0))
        used = values.get(2, 0.0)
        realized = values.get(4, 0.0)
        my_positions = []
        for p in positions if isinstance(positions, list) else []:
            if not isinstance(p, dict):
                continue
            ticker = str(first_of(p, "symbol", "symTicker") or "")
            qty = num(first_of(p, "netqty", "netQty", "quantity"), 0) or 0
            if not ticker or not qty:
                continue
            my_positions.append({"id": ticker, "ticker": ticker,
                                 "side": "buy" if qty > 0 else "sell", "qty": abs(qty),
                                 "avgPrice": num(first_of(p, "avgPrice", "averagePrice"), 0) or 0})
        STATUS = {1: "cancelled", 2: "filled", 4: "working", 5: "rejected", 6: "working", 7: "expired"}
        KIND = {1: "limit", 2: "market", 3: "stop", 4: "stopLimit"}
        my_orders = []
        for o in orders if isinstance(orders, list) else []:
            if not isinstance(o, dict):
                continue
            oid = str(first_of(o, "id", "orderid") or "")
            if not oid:
                continue
            qty = num(first_of(o, "qty", "quantity"), 0) or 0
            filled = num(first_of(o, "filledQty", "filledqty"), 0) or 0
            my_orders.append({"id": oid, "ticker": str(first_of(o, "symbol") or ""),
                              "side": "buy" if num(first_of(o, "side")) == 1 else "sell",
                              "type": KIND.get(int(num(first_of(o, "type"), 2) or 2), "limit"),
                              "qty": qty, "filledQty": filled,
                              "limitPrice": num(first_of(o, "limitPrice")),
                              "stopPrice": num(first_of(o, "stopPrice")),
                              "status": STATUS.get(int(num(first_of(o, "status"), 6) or 6), "working"),
                              "duration": str(first_of(o, "validity", "DAY")).lower(),
                              "updatedMs": int(time.time() * 1000)})
        executions = []
        for t in trades if isinstance(trades, list) else []:
            if not isinstance(t, dict):
                continue
            executions.append({"id": str(first_of(t, "id", "tradeid") or ""),
                               "ticker": str(first_of(t, "symbol") or ""),
                               "side": "buy" if num(first_of(t, "side")) == 1 else "sell",
                               "type": "market", "qty": num(first_of(t, "qty", "quantity"), 0) or 0,
                               "avgFillPrice": num(first_of(t, "avgPrice", "price"))})
        with self.lock:
            self.positions, self.orders, self.executions, self.funds = my_positions, my_orders, executions, values
        return my_orders

    def state(self):
        with self.lock:
            positions = [dict(x) for x in self.positions]
            orders = sorted(self.orders, key=lambda o: o.get("updatedMs") or 0)[-200:]
            executions = list(self.executions[-200:])
            balance = float(self.funds.get(10, self.funds.get(1, 0.0)) or 0.0)
            connected = bool(self.rest_ok)
        for pos in positions:
            q = self.quotes.get(pos["ticker"])
            if q and pos.get("avgPrice"):
                pos["last"] = q["price"]
                pos["unrealizedPnl"] = round((q["price"] - pos["avgPrice"]) * pos["qty"]
                                              * (1 if pos["side"] == "buy" else -1), 2)
        account = {"id": "FYERS", "name": "FYERS account", "currency": "INR", "isDemo": False,
                   "balance": round(balance, 2), "equity": round(balance, 2),
                   "unrealizedPnl": 0.0, "realizedPnl": round(float(self.funds.get(4, 0) or 0), 2),
                   "marginUsed": round(float(self.funds.get(2, 0) or 0), 2), "marginFree": round(balance, 2)}
        return {"connected": connected, "accounts": [{"id": account["id"], "name": account["name"]}],
                "account": account, "positionMode": "netting",
                "capabilities": {"orderTypes": ["market", "limit", "stop", "stopLimit"], "brackets": False,
                                 "modifiedOrder": True, "toggleMarketData": False, "positionConvert": False},
                "positions": positions, "orders": orders, "executions": executions}

    def _order_body(self, p, side, kind, product):
        TYPES = {"limit": 1, "market": 2, "stop": 3, "stopLimit": 4}
        return {"symbol": p["ticker"], "qty": int(max(1, num(p.get("qty"), 1) or 1)),
                "type": TYPES.get(kind, 2), "side": 1 if side == "buy" else -1,
                "productType": product, "limitPrice": num(p.get("limitPrice")) or 0,
                "stopPrice": num(p.get("stopPrice")) or 0, "disclosedQty": 0,
                "validity": "IOC" if str(p.get("duration") or "day").lower() == "ioc" else "DAY",
                "offlineOrder": False}

    def place(self, p):
        side, kind = str(p.get("side") or "buy").lower(), str(p.get("type") or "market").lower()
        product = str((p.get("fields") or {}).get("product") or self.settings.get("product") or "MIS").upper()
        answer = self.api("POST", "/api/v3/orders/sync", self._order_body(p, side, kind, product), whole=True)
        oid = str(first_of(answer, "id", "orderId") or "")
        if not oid:
            raise PluginError("FYERS accepted the order but gave no id")
        self.refresh_books()
        return oid, [{"kind": "placed", "ticker": p["ticker"], "side": side, "type": kind,
                      "qty": num(p.get("qty"), 1) or 1}]

    def modify(self, p):
        order = next((o for o in self.orders if o["id"] == p["orderId"]), None)
        if not order or order["status"] not in ("working", "placing"):
            raise PluginError("The order is no longer working")
        body = {"id": p["orderId"], "qty": int(max(1, num(p.get("qty"), order["qty"]) or order["qty"])),
                "type": {"limit": 1, "market": 2, "stop": 3, "stopLimit": 4}.get(order["type"], 1),
                "side": 1 if order["side"] == "buy" else -1,
                "limitPrice": num(p.get("limitPrice")) or 0, "stopPrice": num(p.get("stopPrice")) or 0,
                "validity": str(p.get("duration") or order.get("duration") or "DAY").upper()}
        self.api("PATCH", "/api/v3/orders/sync", body)
        self.refresh_books()
        return [{"kind": "modified", "ticker": order["ticker"], "side": order["side"],
                 "type": order["type"], "qty": num(p.get("qty"), order["qty"]) or order["qty"]}]

    def cancel(self, order_id):
        order = next((o for o in self.orders if o["id"] == order_id), None)
        if not order or order["status"] not in ("working", "placing"):
            raise PluginError("The order is no longer working")
        self.api("DELETE", "/api/v3/orders/sync", {"id": order_id})
        self.refresh_books()
        return [{"kind": "cancelled", "ticker": order["ticker"], "side": order["side"],
                 "type": order["type"], "qty": order["qty"]}]

    def close_position(self, position_id, qty):
        body = {"id": [position_id]}
        self.api("DELETE", "/api/v3/positions", body)
        self.refresh_books()
        return [{"kind": "placed", "ticker": position_id, "side": "sell", "type": "market", "qty": qty}]

    def log(self, message, level="info"):
        write_log(message, level, self.secret_id)
        p = self.plugin
        if p and p.alive:
            p.notify("log", {"level": level, "message": clean(message, self.secret_id)})
        else:
            print(message, flush=True)


class Plugin:
    def __init__(self, source):
        self.source = source
        source.plugin = self
        self.sock = None
        self.send_lock = threading.Lock()
        self.tickers = set()
        self.watched = set()
        self.watched_depth = set()
        self.alive = False
        self.pushed_connected = False
        self.last_state_push = 0.0

    def send(self, message):
        line = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        with self.send_lock:
            self.sock.sendall(line)

    def notify(self, method, params):
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def toast(self, level, message):
        if self.alive:
            self.notify("plugin.toast", {"level": level, "message": str(message)})

    def log(self, message, level="info"):
        write_log(message, level, self.source.secret_id)
        self.notify("log", {"level": level, "message": message})

    def push_state(self):
        self.notify("broker.state", self.source.state())

    def forward_subscription(self):
        self.source.subscribed = self.tickers | self.watched | self.watched_depth
        self.source.watched = set(self.watched)
        self.source.watched_depth = set(self.watched_depth)
        threading.Thread(target=self.source.resubscribe, daemon=True).start()

    def handle(self, method, p):
        s = self.source
        if method == "data.search":
            return {"symbols": s.search(p.get("query", ""), p.get("type"))[:50]}
        if method == "data.symbolInfo":
            info = s.symbol_info(p["ticker"])
            self.log(f"symbolInfo {p['ticker']}: intervals={','.join(info.get('intervals', []))} "
                     f"history={info.get('history')}")
            return info
        if method == "data.bars":
            frm, to = int(p["from"]), int(p["to"])
            bars = s.bars(p["ticker"], p["resolution"], frm, to, int(p.get("countBack", 200)))
            self.log(f"data.bars {p['ticker']} {p['resolution']} from={frm} to={to} "
                     f"countBack={p.get('countBack', 200)}: {len(bars)} bars")
            return {"bars": bars}
        if method == "broker.getState":
            return s.state()
        if method == "broker.instrument":
            return s.instrument(p["ticker"])
        if method == "broker.resolveSymbol":
            return {"ticker": s.resolve_symbol(p.get("symbol"), p.get("ticker"))}
        if method == "broker.selectAccount":
            return {}
        if method == "broker.place":
            oid, events = s.place(p)
        elif method == "broker.modify":
            oid, events = None, s.modify(p)
        elif method == "broker.cancel":
            oid, events = None, s.cancel(p["orderId"])
        elif method == "broker.closePosition":
            oid, events = None, s.close_position(p["positionId"], p.get("qty"))
        else:
            raise PluginError(f"Unknown method {method}", -32601)
        for e in events:
            self.notify("broker.event", e)
        self.push_state()
        return {"id": oid} if oid else {}

    def on_request(self, message):
        try:
            result = self.handle(message["method"], message.get("params") or {})
            self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})
        except PluginError as e:
            self.send({"jsonrpc": "2.0", "id": message["id"],
                       "error": {"code": e.code, "message": clean(str(e), self.source.secret_id)}})
        except Exception as e:  # noqa: BLE001
            self.log(f"{message['method']} failed: {clean(str(e), self.source.secret_id)}", "warn")
            self.send({"jsonrpc": "2.0", "id": message["id"],
                       "error": {"code": -32000, "message": clean(str(e), self.source.secret_id)}})

    def on_notification(self, method, p):
        s = self.source
        if method == "plugin.configure":
            s.configure(p.get("settings", {}))
            self.forward_subscription()
        elif method == "plugin.clock":
            s.set_clock(p)
        elif method == "data.subscribe":
            self.tickers = {t for t in p.get("tickers", []) if t.split(":", 1)[0].upper() in s.exchanges and s.row(t)}
            self.forward_subscription()
            self.log(f"data.subscribe: {len(self.tickers)} tickers")
        elif method == "broker.watchQuote":
            self.watched = set(p.get("tickers", []))
            self.forward_subscription()
        elif method == "broker.watchDepth":
            self.watched_depth = set(p.get("tickers", []))
            self.forward_subscription()

    def stream(self):
        while self.alive:
            try:
                s = self.source
                if s.token:
                    client = s.ws
                    if client and client.connected.is_set():
                        self.pushed_connected = True  # ticks arrive from the socket already
                    else:
                        s.poll_quotes(self.tickers | self.watched)
                        for q in (s.quote(t) for t in sorted(self.tickers | self.watched)):
                            if q:
                                self.notify("data.quote", q)
                        if time.monotonic() - s._ws_at >= 10:  # back off failed socket starts
                            with s.lock:
                                s.ws = None
                            s.start_ws()
                    if s.rest_ok and not self.pushed_connected:
                        self.toast("info", "Broker connected — account books are live")
                    now = time.time()
                    if (s.rest_ok != self.pushed_connected or now - self.last_state_push >= 30):
                        s.refresh_books()
                        self.push_state()
                        self.pushed_connected = s.rest_ok
                        self.last_state_push = now
            except (PluginError, OSError):
                pass
            except Exception:  # noqa: BLE001 - the stream must never die
                pass
            time.sleep(self.source.POLL_EVERY)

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
        self.log(f"Connected to {app_name} (Plugin API {welcome.get('result', {}).get('api')})")
        self.toast("info", f"Connected to {app_name} — preparing data")
        self.push_state()
        self.pushed_connected = self.source.rest_ok
        self.last_state_push = time.time()
        threading.Thread(target=self.stream, daemon=True, name="FyersStream").start()
        for line in reader:
            if not line.strip():
                continue
            message = json.loads(line)
            if "method" in message and "id" in message:
                threading.Thread(target=self.on_request, args=(message,), daemon=True).start()
            elif "method" in message:
                self.on_notification(message["method"], message.get("params") or {})
        self.alive = False

    def run(self):
        started_by_app = "OPENTRADER_PLUGIN_ADDR" in os.environ
        while True:
            try:
                self.run_once()
                print("The app closed the connection", flush=True)
            except (PluginError, OSError, ValueError) as e:
                print(f"Not connected ({clean(str(e), self.source.secret_id)})", flush=True)
            self.alive = False
            if started_by_app:
                sys.exit(1)
            time.sleep(3)


if __name__ == "__main__":
    Plugin(FyersSource()).run()
