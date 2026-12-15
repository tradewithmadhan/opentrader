"""Broker-dependent Kite enctoken code: URLs, history caps and the personal /oms API.

Everything in this module belongs to one broker. The plugin core imports the constants and the
KiteBrokerMixin, so adding another broker means writing another module like this one, not editing
the protocol layer.
"""
import base64
import csv
import gzip
import io
import hashlib
import http.client
import email.utils
import json
import os
import socket
import ssl
import struct
import urllib.parse
from httpcommon import BROWSER_UA
import threading
import time
from datetime import date, datetime, timedelta, timezone

TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")


class Identity:
    """Names the app and the log files see — all derived from this broker."""
    id = "zerodha-enctoken"
    name = "Zerodha"
    log_prefix = id.split("-", 1)[0]
    dev_connection_file = f"OpenTraderPlugins/{id}-dev.json"

    @classmethod
    def log_file(cls, category):
        return f"{cls.log_prefix}-{category}.log"

    @classmethod
    def thread_name(cls, suffix):
        return f"{cls.name}{suffix}"


def ist_midnight(ts):
    day = datetime.fromtimestamp(ts, TZ_IST).date()
    return int(datetime(day.year, day.month, day.day, tzinfo=TZ_IST).timestamp())

KITE_VERSION = "3.0.0"
DEFAULT_PRODUCT = "MIS"
KITE_ORIGIN = "https://kite.zerodha.com"
KITE_REFERER = "https://kite.zerodha.com/"
KITE_API_HOST = "api.kite.trade"
KITE_WEB_HOST = "kite.zerodha.com"
DEFAULT_API_URL = KITE_ORIGIN
DEFAULT_WS_URL = "wss://ws.kite.trade"
DEFAULT_MASTER_URL = "https://api.kite.trade/instruments"
PROFILE_PATH = "/oms/user/profile"
HISTORY_PATH = "/oms/instruments/historical/{token}/{interval}"
CHUNK_DAYS = {"second": 2, "minute": 60, "hour": 400, "day": 1900}

# App resolution → Kite interval token. Verified live on the personal OMS: 2/4/60-minute, 2/3/4-hour and
# 5/10/15/30/45-second history are all served directly. Kite names hours "2hour"/"3hour"/"4hour", not
# "120minute"/"180minute"/"240minute" (those are refused).
INTERVALS = {
    "1": "minute", "2": "2minute", "3": "3minute", "4": "4minute", "5": "5minute",
    "10": "10minute", "15": "15minute", "30": "30minute", "60": "60minute",
    "120": "2hour", "180": "3hour", "240": "4hour",
    "5S": "5second", "10S": "10second", "15S": "15second", "30S": "30second", "45S": "45second",
    "1D": "day",
}
SECOND_INTERVALS = {"5S": 5, "10S": 10, "15S": 15, "30S": 30, "45S": 45}  # served directly by broker history
SERVED_INTERVALS = list(INTERVALS)
HOUR_INTERVALS = {"60minute", "2hour", "3hour", "4hour"}

# Seconds of one bar of every intraday resolution the app can ask for. The live OI cache keeps a
# day summary per resolution so a forming-bar refresh can be answered without a history call.
INTRADAY_SECONDS = {}
for _res, _token in INTERVALS.items():
    if _res == "1D":
        continue
    if _res in SECOND_INTERVALS:
        INTRADAY_SECONDS[_res] = SECOND_INTERVALS[_res]
    elif _token.endswith("minute"):
        INTRADAY_SECONDS[_res] = int(_token[:-len("minute")] or 1) * 60
    elif _token.endswith("hour"):
        INTRADAY_SECONDS[_res] = int(_token[:-len("hour")] or 1) * 3600
HISTORY_DAYS_MAX = {"minute": 10950, "day": 10950}

# Bump only when parse_master_csv's output shape changes; not on every plugin release (the master is 31 MB).
MASTER_CACHE_VERSION = 1
CONTINUOUS_SUFFIX = "1!"  # TradingView-style synthetic futures
MONTH_CODES = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
MONTH_LETTERS = "JFMAMJJASOND"

DEFAULT_EXCHANGES = "NSE,BSE,NFO,BFO,CDS,BCD,MCX,NCO,NSE_INDEX,BSE_INDEX,MCX_INDEX,GLOBAL_INDEX"

ALL_EXCHANGES = set(DEFAULT_EXCHANGES.split(","))
INDEX_EXCHANGES = {"NSE": "NSE_INDEX", "BSE": "BSE_INDEX", "MCX": "MCX_INDEX", "CDS": "CDS_INDEX"}

# Kite segment → the app's search-row type. The strings must match the app's vocabulary exactly.
KINDS = {
    "EQ": "stock", "BE": "stock", "SM": "stock", "MF": "fund", "MFP": "fund",
    "IDX": "index", "IND": "index",
    "FUT": "futures", "FUTCUR": "futures",
    "CE": "option", "PE": "option", "OPT": "option", "CUR": "forex",
}

# Kite's index tradingsymbol → the app symbol users type. Ported from OpenAlgo's master loader.
NSE_INDEX_NAMES = {
    "NIFTY 50": "NIFTY", "NIFTY NEXT 50": "NIFTYNXT50", "NIFTY FIN SERVICE": "FINNIFTY",
    "NIFTY BANK": "BANKNIFTY", "NIFTY MID SELECT": "MIDCPNIFTY", "INDIA VIX": "INDIAVIX",
    "NIFTY 100": "NIFTY100", "NIFTY 200": "NIFTY200", "NIFTY 500": "NIFTY500",
    "NIFTY ALPHA 50": "NIFTYALPHA50", "NIFTY AUTO": "NIFTYAUTO", "NIFTY COMMODITIES": "NIFTYCOMMODITIES",
    "NIFTY CONSUMPTION": "NIFTYCONSUMPTION", "NIFTY CPSE": "NIFTYCPSE", "NIFTY DIV OPPS 50": "NIFTYDIVOPPS50",
    "NIFTY ENERGY": "NIFTYENERGY", "NIFTY FMCG": "NIFTYFMCG", "NIFTY GROWSECT 15": "NIFTYGROWSECT15",
    "NIFTY INFRA": "NIFTYINFRA", "NIFTY IT": "NIFTYIT", "NIFTY MEDIA": "NIFTYMEDIA",
    "NIFTY METAL": "NIFTYMETAL", "NIFTY MNC": "NIFTYMNC", "NIFTY PHARMA": "NIFTYPHARMA",
    "NIFTY PSE": "NIFTYPSE", "NIFTY PSU BANK": "NIFTYPSUBANK", "NIFTY PVT BANK": "NIFTYPVTBANK",
    "NIFTY REALTY": "NIFTYREALTY", "NIFTY SERV SECTOR": "NIFTYSERVSECTOR",
    "NIFTY MID LIQ 15": "NIFTYMIDLIQ15", "NIFTY MIDCAP 50": "NIFTYMIDCAP50",
    "NIFTY MIDCAP 100": "NIFTYMIDCAP100", "NIFTY MIDCAP 150": "NIFTYMIDCAP150",
    "NIFTY MIDSML 400": "NIFTYMIDSML400", "NIFTY SMLCAP 50": "NIFTYSMLCAP50",
    "NIFTY SMLCAP 100": "NIFTYSMLCAP100", "NIFTY SMLCAP 250": "NIFTYSMLCAP250",
    "NIFTY100 EQL WGT": "NIFTY100EQLWGT", "NIFTY100 LIQ 15": "NIFTY100LIQ15",
    "NIFTY100 LOWVOL30": "NIFTY100LOWVOL30", "NIFTY100 QUALTY30": "NIFTY100QUALTY30",
    "NIFTY200 QUALTY30": "NIFTY200QUALTY30", "NIFTY50 DIV POINT": "NIFTY50DIVPOINT",
    "NIFTY50 EQL WGT": "NIFTY50EQLWGT", "NIFTY50 PR 1X INV": "NIFTY50PR1XINV",
    "NIFTY50 PR 2X LEV": "NIFTY50PR2XLEV", "NIFTY50 TR 1X INV": "NIFTY50TR1XINV",
    "NIFTY50 TR 2X LEV": "NIFTY50TR2XLEV", "NIFTY50 VALUE 20": "NIFTY50VALUE20",
    "NIFTY GS 10YR": "NIFTYGS10YR", "NIFTY GS 10YR CLN": "NIFTYGS10YRCLN",
    "NIFTY GS 11 15YR": "NIFTYGS1115YR", "NIFTY GS 15YRPLUS": "NIFTYGS15YRPLUS",
    "NIFTY GS 4 8YR": "NIFTYGS48YR", "NIFTY GS 8 13YR": "NIFTYGS813YR",
    "NIFTY GS COMPSITE": "NIFTYGSCOMPSITE",
}
BSE_INDEX_NAMES = {
    "SNSX50": "SENSEX50", "SNXT50": "BSESENSEXNEXT50", "MID150": "BSE150MIDCAPINDEX",
    "LMI250": "BSE250LARGEMIDCAPINDEX", "MSL400": "BSE400MIDSMALLCAPINDEX",
    "AUTO": "BSEAUTO", "BSE CG": "BSECAPITALGOODS", "CARBON": "BSECARBONEX",
    "BSE CD": "BSECONSUMERDURABLES", "CPSE": "BSECPSE", "DOL100": "BSEDOLLEX100",
    "DOL200": "BSEDOLLEX200", "DOL30": "BSEDOLLEX30", "ENERGY": "BSEENERGY",
    "BSEFMC": "BSEFASTMOVINGCONSUMERGOODS", "FINSER": "BSEFINANCIALSERVICES",
    "GREENX": "BSEGREENX", "BSE HC": "BSEHEALTHCARE", "INFRA": "BSEINDIAINFRASTRUCTUREINDEX",
    "INDSTR": "BSEINDUSTRIALS", "BSE IT": "BSEINFORMATIONTECHNOLOGY", "BSEIPO": "BSEIPO",
    "LRGCAP": "BSELARGECAP", "METAL": "BSEMETAL", "MIDCAP": "BSEMIDCAP",
    "MIDSEL": "BSEMIDCAPSELECTINDEX", "OILGAS": "BSEOIL&GAS", "POWER": "BSEPOWER",
    "BSEPSU": "BSEPSU", "REALTY": "BSEREALTY", "SMLCAP": "BSESMALLCAP",
    "SMLSEL": "BSESMALLCAPSELECTINDEX", "SMEIPO": "BSESMEIPO", "TECK": "BSETECK",
    "TELCOM": "BSETELECOM",
}
GLOBAL_INDEX_NAMES = {"GIFT NIFTY": "GIFTNIFTY"}

# Kite reports lot_size = 1 for every MCX row (quantity is in contracts). The real market lot is needed for
# pointValue and, later, for turning units into Kite contracts. Ported from OpenAlgo's mcx_contract_size.py.
# Hard per-request limits measured live (app settings are clamped to these).
# Aggregated daily timeframes (3M/12M) do not scroll the app, so a single 1900-day chunk would leave them starting
# only ~5 years back. Fill the whole asked daily window in one answer, capped so Kite is never stormed.
MAX_DAILY_PAGES = 8







def clean_symbol(ticker, exchange):
    """The symbol users type and other reports use, from Kite's tradingsymbol.

    Kite's NSE/BSE cash rows carry a series suffix (`STLTECH-BE`, `ABH-SM`, `IEML-RE1-ST`) that no other
    report has. Keep `ticker` for Kite's own calls and expose the bare name as `symbol` to the app.
    """
    if exchange in ("NSE", "BSE") and "-" in ticker:
        base, _, suffix = ticker.rpartition("-")
        if base and 1 <= len(suffix) <= 3 and suffix.isalnum():
            return base.upper()
    return ticker.upper()



class PluginError(Exception):
    """An error answered to the app; `message` is shown to the user."""

    def __init__(self, message, code=-32000):
        super().__init__(message)
        self.code = code


class AuthError(Exception):
    """The enctoken was refused (403/401 or a Kite token error text)."""


def parse_master_csv(text):
    """Kite's public instrument CSV → rows keyed by (app exchange, ticker).

    The app exchange is Kite's exchange; index segments get their own suffix and GLOBAL/NSEIX fold into
    GLOBAL_INDEX. The ticker is Kite's tradingsymbol, with the major index names shortened the way users type
    them. `token` is the instrument_token used by both history and the ticker.
    """
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        kite_exchange = str(r.get("exchange") or "").strip().upper()
        segment = str(r.get("segment") or "").strip().upper()
        if segment == "INDICES":
            app_exchange = INDEX_EXCHANGES.get(kite_exchange, kite_exchange)
        elif kite_exchange in ("GLOBAL", "NSEIX"):
            app_exchange = "GLOBAL_INDEX"
        else:
            app_exchange = kite_exchange
        if app_exchange not in ALL_EXCHANGES:
            continue
        raw_ticker = str(r.get("tradingsymbol") or "").strip()
        if not raw_ticker:
            continue
        if app_exchange == "NSE_INDEX":
            ticker = NSE_INDEX_NAMES.get(raw_ticker, raw_ticker)
        elif app_exchange == "BSE_INDEX":
            ticker = BSE_INDEX_NAMES.get(raw_ticker, raw_ticker)
        elif app_exchange == "GLOBAL_INDEX":
            ticker = GLOBAL_INDEX_NAMES.get(raw_ticker, raw_ticker)
        else:
            ticker = raw_ticker

        name = str(r.get("name") or "").strip() or raw_ticker
        kind_raw = str(r.get("instrument_type") or "").strip().upper()
        # Kite leaves instrument_type blank on index rows; the segment is the reliable signal.
        kind = "index" if app_exchange.endswith("_INDEX") else KINDS.get(kind_raw, "stock")
        tick = num(r.get("tick_size")) or 0.05
        lot = num(r.get("lot_size")) or 1.0
        expiry = str(r.get("expiry") or "").strip()
        strike = num(r.get("strike"))
        parts = [name]
        if kind in ("futures", "option"):
            # Kite's CSV often carries strike = 0 on futures (and on some options); it is "no strike",
            # not a real value — showing it reads as "BANKEX 0 FUT ...".
            if strike is not None and strike > 0:
                parts.append(f"{strike:g}")
            if kind_raw:
                parts.append(kind_raw)
            if expiry:
                parts.append(expiry)
        try:
            token = int(str(r.get("instrument_token") or "").strip())
        except ValueError:
            continue
        out.append({
            "exchange": app_exchange, "ticker": ticker, "token": token, "symbol": clean_symbol(ticker, app_exchange),
            "kite_exchange": kite_exchange, "name": name, "description": " ".join(parts),
            "type": kind, "tick": tick, "lot": lot, "expiry": expiry,
        })
    return out


def wire_id(row):
    """This broker's own identifier for an instrument row: Kite's numeric instrument token."""
    return row["token"]


def stream_stats(ws):
    """Subscribed id count and full-mode count, without core knowing the stream's internals."""
    return len(ws.tokens), sum(1 for mode in ws.tokens.values() if mode == "full")


def divisor_for_exchange(exchange):
    """The Kite price divisor: CDS is quoted in 10^7 paise, BCD in 10^4, the rest in paise."""
    return 10_000_000 if exchange == "CDS" else (10_000 if exchange == "BCD" else 100)


def num(v, default=None):
    """A broker number that arrives as a string, blank, or not at all."""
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


class KiteBrokerMixin:
    @property
    def exchanges(self):
        """Segments this broker actually serves, from the loaded instrument master.

        Before the master loads, the broker's full declared set is the safe superset; search only
        produces rows that came from the master, so this never serves a symbol it cannot back.
        """
        with self.instruments.lock:
            rows = list(self.instruments.rows)
        return sorted({r["exchange"] for r in rows} or ALL_EXCHANGES)

    def _interval_for(self, resolution):
        interval = INTERVALS.get(resolution)
        if interval is None:
            raise PluginError(f"Resolution {resolution} is not served by Zerodha", -32602)
        return interval

    # Credentials belong to the broker. Core only calls these hooks; it never names a setting.
    # The broker decides which fields it needs; today's Kite source accepts either enctoken or authtoken.
    AUTH_FIELDS = ("enctoken", "authtoken")
    enctoken = ""  # the active token, whichever auth field supplied it
    authtoken = ""
    auth_field = "enctoken"
    _auth = {}
    prompt_id = "enctoken-refresh"

    @staticmethod
    def clean_credential(value):
        """A pasted credential may arrive with surrounding quotes; strip whitespace and one matching pair."""
        text = str(value or "").strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
            text = text[1:-1].strip()
        return text

    @classmethod
    def auth_values(cls, settings):
        """All auth fields this broker reads, cleaned, in priority order."""
        return {name: cls.clean_credential(settings.get(name)) for name in cls.AUTH_FIELDS}

    def apply_credentials(self, settings):
        values = self.auth_values(settings)
        self.auth_field = next((name for name in self.AUTH_FIELDS if values[name]), self.AUTH_FIELDS[0])
        # The broker's own token: the first auth field it has, so the REST/WS code stays unchanged.
        self.enctoken = values[self.auth_field]
        self.authtoken = values["authtoken"]
        self._auth = values

    def credentials_changed(self, settings):
        return self.auth_values(settings) != getattr(self, "_auth", {})

    def secret_values(self):
        values = getattr(self, "_auth", {})
        if not values:  # a caller may set the token directly before configure()
            values = {name: getattr(self, name, "") for name in self.AUTH_FIELDS}
            values["enctoken"] = getattr(self, "enctoken", "")
        return tuple(dict.fromkeys(v for v in values.values() if v))

    def credential_state(self):
        values = getattr(self, "_auth", {})
        if not values:
            values = {name: getattr(self, name, "") for name in self.AUTH_FIELDS}
        return ", ".join(f"{name}={'set' if values.get(name) else 'empty'}"
                         for name in self.AUTH_FIELDS)

    def auth_failed(self):
        """A 403 on the stream: ask for a fresh enctoken instead of leaving the feed dead until a restart."""
        with self.lock:
            if self.awaiting_token:
                return
            self.awaiting_token = True
        self.log("The enctoken was refused — ask for a fresh one from kite.zerodha.com", "warn")
        self.notice("error", "Session expired — enter a fresh enctoken to restore data and trading")
        p = self.plugin
        if p and p.alive:
            p.notify("plugin.prompt", {
                "id": self.prompt_id, "title": "Zerodha access token expired",
                "message": "Log in at kite.zerodha.com, copy the enctoken cookie (or an auth token), and paste it here.",
                "input": "password", "image": None,
            })

    def on_prompt_answer(self, prompt_id, value):
        if prompt_id != self.prompt_id:
            return
        with self.lock:
            if not self.awaiting_token:
                return
            if not value:
                self.awaiting_token = False
                self.log("Enctoken refresh cancelled; the stream stays stopped", "warn")
                return
            new_value = self.clean_credential(value)
            self.apply_credentials({**self.settings, self.auth_field: new_value})
            self.settings = {**self.settings, self.auth_field: new_value}
            self.awaiting_token = False
            gen = self.ws_generation + 1
        self.log("Enctoken refreshed; reconnecting")
        self._start_ws(gen)
        # The new stream starts with no tokens: push the tickers we still hold so it re-subscribes on connect.
        self.forward_subscription()
        threading.Thread(target=self._after_token_refresh, daemon=True, name="TokenRecovery").start()

    def _after_token_refresh(self):
        """A fresh token can answer symbols refused earlier; make the app ask them again."""
        try:
            self.instruments.ensure()
            self._load_listings()
        except Exception as e:  # noqa: BLE001 - a slow source must not block the notification
            self.log(f"Reference data after token refresh not ready: {e}", "warn")
        # The first forward may have run before the master was ready; fill any tickers it could not map.
        self.forward_subscription()
        p = self.plugin
        if p and p.alive:
            p.notify("data.symbolInfoChanged", {})
            p.push_watchlists()
            self.log("Enctoken refreshed: symbol information reissued to the app")

    def profile_user_id(self):
        """The Zerodha user id the ticker URL needs; a blank setting means look it up once."""
        if self.user_id:
            return self.user_id
        try:
            data = self._json(PROFILE_PATH)
            uid = str(data.get("user_id") or "").strip()
        except AuthError:
            raise  # an expired enctoken must reach the refresh prompt, not become a generic error
        except PluginError as e:
            raise PluginError(f"Cannot read the Zerodha user id from the account profile ({self.clean(str(e))})") from None
        if not uid:
            raise PluginError("Zerodha did not return a user id from the account profile")
        self.user_id = uid
        return uid

    # ── broker (phase 2): Kite's personal /oms routes, authenticated with the same enctoken ──
    STATUS = {
        "PUT ORDER REQ RECEIVED": "placing", "VALIDATION PENDING": "placing",
        "OPEN PENDING": "placing", "AMO REQ RECEIVED": "placing",
        "OPEN": "working", "UPDATE": "working", "MODIFY PENDING": "working",
        "MODIFY VALIDATION PENDING": "working", "CANCEL PENDING": "working",
        "TRIGGER PENDING": "working",
        "COMPLETE": "filled", "CANCELLED": "cancelled", "CANCELLED AMO": "cancelled",
        "AMO CANCELLED": "cancelled", "REJECTED": "rejected",
    }

    @classmethod
    def map_status(cls, raw):
        """Kite has many status spellings; terminal ones must never be shown as working."""
        key = str(raw or "").strip().upper()
        if key in cls.STATUS:
            return cls.STATUS[key]
        if "CANCEL" in key:
            return "cancelled"
        if "REJECT" in key:
            return "rejected"
        if "COMPLETE" in key or "FILLED" in key:
            return "filled"
        return "working"
    PRODUCTS = {"MIS": "Intraday", "CNC": "Delivery", "NRML": "Carry forward"}
    KITE_TYPES = {"market": "MARKET", "limit": "LIMIT", "stop": "SL", "stopLimit": "SL-M"}
    APP_TYPES = {v: k for k, v in KITE_TYPES.items()}

    def kite_row(self, kite_exchange, tradingsymbol):
        """A book/postback row's Kite exchange + tradingsymbol → the master row."""
        self.instruments.ensure()
        return self.instruments.by_key.get(
            (str(kite_exchange or "").strip().upper(), str(tradingsymbol or "").strip().upper()))

    def _app_symbol(self, kite_exchange, tradingsymbol):
        """Kite's book/postback symbol → the app's whole symbol and its master row."""
        row = self.kite_row(kite_exchange, tradingsymbol)
        if row:
            return f"{row['exchange']}:{row['ticker']}", row
        return f"{kite_exchange or 'NSE'}:{tradingsymbol or ''}", None

    def _to_units(self, row, contracts):
        """Kite reports MCX quantities in contracts; the app works in units (one lot = row['lot'])."""
        return (contracts or 0) * row["lot"] if row and row["exchange"] == "MCX" else (contracts or 0)

    def _to_contracts(self, row, units, field="Quantity"):
        if row and row["exchange"] == "MCX":
            lot = row["lot"] or 1
            count = (units or 0) / lot
            if abs(count - round(count)) > 1e-9:
                raise PluginError(f"{field} must be a whole number of lots ({lot:g} units = 1 lot)")
            return int(round(count))
        if units != int(units):
            raise PluginError("The quantity must be a whole number")
        return int(units)

    @staticmethod
    def _ms(value):
        """Kite's timestamp string as UNIX milliseconds (0 when unreadable)."""
        if not value:
            return 0
        try:
            when = datetime.fromisoformat(str(value))
            if when.tzinfo is None:
                when = when.replace(tzinfo=TZ_IST)
            return int(when.timestamp() * 1000)
        except (ValueError, TypeError):
            return 0

    def resolve_symbol(self, symbol, ticker):
        candidate = symbol if ":" in str(symbol) else ticker
        exchange = str(candidate or "").split(":", 1)[0].upper()
        if exchange in self.exchanges:
            return candidate if self.instruments.row(candidate) else None
        row = self.kite_row(exchange, ticker)
        return f"{row['exchange']}:{row['ticker']}" if row else None

    def instrument(self, ticker):
        row = self.instruments.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", -32004)
        exchange = row["exchange"]
        products = ["MIS", "CNC"] if exchange in ("NSE", "BSE") else ["MIS", "NRML"]
        default = DEFAULT_PRODUCT
        if default not in products:
            default = products[0]
        step = row["lot"] if row["lot"] > 1 else 1  # one lot is the ticket's minimum step for derivatives
        return {
            "qtyMin": step, "qtyStep": step, "pointValue": 1,
            "ticketFields": [{"id": "product", "label": "Product", "default": default,
                              "options": [{"value": p, "label": self.PRODUCTS[p]} for p in products]}],
        }

    def place(self, p):
        ticker = p["ticker"]
        row = self.instruments.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", -32004)
        qty = num(p.get("qty"))
        if not qty or qty <= 0:
            raise PluginError("The quantity must be above 0")
        contracts = self._to_contracts(row, qty)
        side = "SELL" if str(p.get("side") or "").lower() == "sell" else "BUY"
        order_type = self.KITE_TYPES.get(p.get("type"), "MARKET" if p.get("type") == "market" else "LIMIT")
        product = str((p.get("fields") or {}).get("product") or DEFAULT_PRODUCT).upper()
        if product not in self.PRODUCTS:
            product = "MIS"
        validity = "IOC" if str(p.get("duration") or "").lower() == "ioc" else "DAY"
        # The Kite web app posts these fields alongside the ones in the path; keep the payload in that shape.
        body = {
            "variety": "regular",
            "tradingsymbol": row["ticker"], "exchange": row["kite_exchange"],
            "transaction_type": side, "order_type": order_type, "quantity": contracts,
            "product": product, "price": num(p.get("limitPrice")) or 0,
            "trigger_price": num(p.get("stopPrice")) or 0, "disclosed_quantity": 0,
            "validity": validity, "tag": "web",
            "squareoff": 0, "stoploss": 0, "trailing_stoploss": 0,
        }
        try:  # the user id comes from /oms/user/profile, not from a setting
            body["user_id"] = self.profile_user_id()
        except Exception:  # noqa: BLE001 - a missing profile must not block an order
            pass
        data = self._json("/oms/orders/regular", method="POST", body=body, timeout=15)
        order_id = str(data.get("order_id") or "")
        if not order_id:
            raise PluginError("Zerodha accepted the order but gave no order id")
        with self.lock:
            self.orders[order_id] = {
                "id": order_id, "ticker": ticker, "side": side.lower(), "type": p.get("type"),
                "qty": qty, "filledQty": 0, "limitPrice": num(p.get("limitPrice")),
                "stopPrice": num(p.get("stopPrice")), "status": "placing", "duration": validity.lower(),
                "variety": "regular", "fields": {"product": product}, "updatedMs": int(time.time() * 1000),
            }
        self.last_poll = 0
        self.log(f"order placed {order_id}: {ticker} {side} {order_type} qty={qty:g} "
                 f"price={body['price']} trigger={body['trigger_price']} product={product} validity={validity}")
        return order_id, [{"kind": "placed", "ticker": ticker, "side": side.lower(),
                           "type": p.get("type"), "qty": qty}]

    def modify(self, p):
        order_id = p["orderId"]
        with self.lock:
            order = self.orders.get(order_id)
            if not order or order["status"] not in ("placing", "working"):
                raise PluginError("The order is no longer working")
            order = dict(order)
        row = self.instruments.row(order["ticker"])
        qty = num(p.get("qty")) or order["qty"]
        body = {
            "order_type": self.KITE_TYPES.get(p.get("type") or order.get("type"), "LIMIT"),
            "quantity": self._to_contracts(row, qty),
            "price": num(p.get("limitPrice")) or order.get("limitPrice") or 0,
            "disclosed_quantity": 0,
            "validity": "IOC" if str(p.get("duration") or order.get("duration") or "").lower() == "ioc" else "DAY",
        }
        trigger = num(p.get("stopPrice")) or order.get("stopPrice")
        if trigger:
            body["trigger_price"] = trigger
        self._json(f"/oms/orders/{order.get('variety', 'regular')}/{order_id}",
                   method="PUT", body=body, timeout=15)
        with self.lock:
            if order_id in self.orders:
                self.orders[order_id].update(qty=qty, limitPrice=body["price"],
                                             updatedMs=int(time.time() * 1000))
        self.last_poll = 0
        self.log(f"order modified {order_id}: qty={qty:g} price={body['price']} validity={body['validity']}")
        return [{"kind": "modified", "ticker": order["ticker"], "side": order["side"],
                 "type": order["type"], "qty": qty}]

    def cancel(self, order_id):
        with self.lock:
            order = self.orders.get(order_id)
            if not order or order["status"] not in ("placing", "working"):
                raise PluginError("The order is no longer working")
            order = dict(order)
        self._json(f"/oms/orders/{order.get('variety', 'regular')}/{order_id}",
                   method="DELETE", timeout=15)
        with self.lock:
            if order_id in self.orders:
                self.orders[order_id].update(status="cancelled", updatedMs=int(time.time() * 1000))
        self.last_poll = 0
        self.log(f"order cancelled {order_id}: {order['ticker']}")
        return [{"kind": "cancelled", "ticker": order["ticker"], "side": order["side"],
                 "type": order["type"], "qty": order["qty"]}]

    def close_position(self, position_id, qty):
        with self.lock:
            pos = next((x for x in self.positions if x["id"] == position_id), None)
        if pos is None:
            raise PluginError("No such position")
        close = pos["qty"] if qty is None else qty
        side = "sell" if pos["side"] == "buy" else "buy"
        _, events = self.place({"ticker": pos["ticker"], "side": side, "type": "market", "qty": close})
        self.last_poll = 0
        return events

    def set_position_brackets(self, position_id, take_profit, stop_loss):
        raise PluginError("Zerodha does not support brackets on an existing position", -32601)

    def _wire_order(self, r):
        ticker, row = self._app_symbol(r.get("exchange"), r.get("tradingsymbol"))
        if not r.get("tradingsymbol"):
            return None
        kind = str(r.get("order_type") or "").upper()
        side = str(r.get("transaction_type") or "BUY").lower()
        return {
            "id": str(r.get("order_id") or ""), "ticker": ticker,
            "side": "sell" if side.startswith("s") else "buy",
            "type": self.APP_TYPES.get(kind, "market"),
            "qty": self._to_units(row, num(r.get("quantity"), 0)),
            "filledQty": self._to_units(row, num(r.get("filled_quantity", r.get("filled")), 0)),
            "limitPrice": num(r.get("price")), "stopPrice": num(r.get("trigger_price")),
            "avgFillPrice": num(r.get("average_price")),
            "status": self.map_status(r.get("status")),
            "variety": str(r.get("variety") or "regular"),
            "message": r.get("status_message") or r.get("reason"),
            "duration": "ioc" if str(r.get("validity") or "").upper() == "IOC" else "day",
            "fields": {"product": str(r.get("product") or "MIS")},
            "updatedMs": self._ms(r.get("exchange_timestamp") or r.get("order_timestamp")),
        }

    def _wire_position(self, r):
        ticker, row = self._app_symbol(r.get("exchange"), r.get("tradingsymbol"))
        if not r.get("tradingsymbol"):
            return None
        qty = self._to_units(row, num(r.get("quantity"), 0))
        if not qty:
            return None
        return {
            "id": ticker, "ticker": ticker, "side": "sell" if qty < 0 else "buy",
            "qty": abs(qty), "avgPrice": num(r.get("average_price"), 0) or 0,
            "last": num(r.get("last_price")), "unrealizedPnl": num(r.get("pnl")),
            "realizedPnl": None, "takeProfit": None, "stopLoss": None,
        }

    def _wire_holding(self, r):
        """A Kite delivery holding → one row of the API 7 Holdings page."""
        if not getattr(self, "_holding_row_logged", False):
            self.log(f"holding row: keys={sorted(r.keys())} qty={r.get('quantity')} "
                     f"t1={r.get('t1_quantity')} symbol={r.get('tradingsymbol')} product={r.get('product')}")
            self._holding_row_logged = True
        if not r.get("tradingsymbol"):
            return None
        ticker, _row = self._app_symbol(r.get("exchange"), r.get("tradingsymbol"))
        # Kite reports a T1 (bought today, not yet settled) holding with quantity 0 and the stock in t1_quantity.
        qty = (num(r.get("quantity")) or num(r.get("t1_quantity"))
               or num(r.get("opening_quantity")) or num(r.get("holding_quantity")) or 0)
        if not qty:
            return None
        avg = num(r.get("average_price")) or num(r.get("price")) or 0
        live = self.quotes.get(ticker) or {}
        last = num(live.get("price")) or num(r.get("last_price")) or avg
        invested, value = qty * avg, qty * last
        pnl = num(r.get("pnl"))
        if pnl is None:
            pnl = value - invested
        pct = (pnl / invested * 100) if invested else None
        return {
            "id": ticker, "symbol": ticker, "qty": qty,
            "product": str(r.get("product") or "").upper(),
            "avgPrice": round(avg, 2), "last": round(last, 2),
            "invested": round(invested, 2), "value": round(value, 2),
            "pnl": round(pnl, 2), "pnlPct": round(pct, 2) if pct is not None else None,
            "t1Qty": num(r.get("t1_quantity"), 0) or 0,
            "isin": r.get("isin"),
        }

    @staticmethod
    def holdings_page(rows):
        """The broker's own Holdings tab (Plugin API 7), in `broker.state.pages`."""
        return {
            "id": "holdings", "title": "Holdings", "counter": True,
            "tables": [{
                "id": "main",
                "columns": [
                    {"id": "symbol", "label": "Symbol", "format": "symbol"},
                    {"id": "qty", "label": "Quantity", "format": "qty"},
                    {"id": "product", "label": "Product"},
                    {"id": "avgPrice", "label": "Avg price", "format": "price"},
                    {"id": "last", "label": "Last price", "format": "price"},
                    {"id": "invested", "label": "Invested", "format": "money"},
                    {"id": "value", "label": "Current value", "format": "money"},
                    {"id": "pnl", "label": "Unrealized P&L", "format": "pnl"},
                    {"id": "pnlPct", "label": "Unrealized P&L %", "format": "pnlPercent"},
                    {"id": "t1Qty", "label": "T1 qty", "format": "qty", "hidden": True},
                    {"id": "isin", "label": "ISIN", "hidden": True},
                ],
                "sort": {"column": "value", "asc": False},
                "rows": rows,
            }],
        }

    def _wire_execution(self, r):
        ticker, row = self._app_symbol(r.get("exchange"), r.get("tradingsymbol"))
        if not r.get("tradingsymbol"):
            return None
        side = str(r.get("transaction_type") or "BUY").lower()
        return {
            "id": str(r.get("trade_id") or ""), "orderId": str(r.get("order_id") or ""),
            "ticker": ticker, "side": "sell" if side.startswith("s") else "buy",
            "qty": self._to_units(row, num(r.get("quantity"), 0)),
            "price": num(r.get("average_price"), 0) or 0,
            "timeMs": self._ms(r.get("fill_timestamp") or r.get("order_timestamp")),
            "commission": None, "realizedPnl": num(r.get("pnl")),
        }

    def _refresh_books(self):
        """Funds, positions, orders and trades from /oms; status transitions become order events."""
        margins = self._json("/oms/user/margins")
        books = self._json("/oms/portfolio/positions")
        orders = self._json("/oms/orders")
        trades = self._json("/oms/trades")
        try:
            holdings_data = self._json("/oms/portfolio/holdings")
            if not getattr(self, "_holdings_shape_logged", False):
                shape = (list(holdings_data)[:8] if isinstance(holdings_data, dict)
                         else f"{len(holdings_data)} rows")
                self.log(f"holdings response: {type(holdings_data).__name__} [{shape}]")
                self._holdings_shape_logged = True
            # Kite's personal OMS returns `data` as a bare list here (Kite Connect wraps it in {"holdings": [...]}).
            if isinstance(holdings_data, dict):
                rows = holdings_data.get("holdings") or holdings_data.get("data") or []
            else:
                rows = holdings_data or []
            holdings = [h for h in (self._wire_holding(r) for r in rows) if h]
        except AuthError:
            raise  # an expired enctoken must still reach the refresh prompt
        except (PluginError, AttributeError, TypeError, ValueError) as e:
            self.log(f"holdings not read: {e}", "warn")
            holdings = None  # keep the last good page; the other books are still fine
        events = []
        with self.lock:
            was_connected = self.connected_broker
            previous = {oid: o.get("status") for oid, o in self.orders.items()}
            held_before = [h.get("symbol") for h in self.holdings]
            self.margins = margins
            self.positions = [p for p in (self._wire_position(r) for r in (books.get("net") or [])) if p]
            if holdings is not None:
                self.holdings = holdings
            self.orders = {o["id"]: o for o in (self._wire_order(r) for r in orders) if o}
            self.executions = [e for e in (self._wire_execution(r) for r in trades) if e]
            self.connected_broker = True
            for order_id, order in self.orders.items():
                was = previous.get(order_id)
                if was in (None, "placing", "working") and order["status"] == "filled":
                    kind = "executed"
                elif was in (None, "placing", "working") and order["status"] == "cancelled":
                    kind = "cancelled"
                elif was in (None, "placing", "working") and order["status"] == "rejected":
                    kind = "rejected"
                else:
                    continue
                events.append({"kind": kind, "ticker": order["ticker"], "side": order["side"],
                               "type": order["type"], "qty": order["qty"],
                               "price": order.get("avgFillPrice"), "message": order.get("message")})
        if holdings is not None and [h.get("symbol") for h in self.holdings] != held_before:
            self.send_watchlists()  # the Holdings list follows today's delivery holdings
        if not was_connected:
            self.notice("info", "Broker connected — account books are live")
            self.toast("info", "Broker connected — account books are live")
        self.last_poll = time.time()
        self.log(f"books read: {len(self.positions)} positions, {len(self.holdings)} holdings, "
                 f"{len(self.orders)} orders, {len(self.executions)} trades"
                 f"{'; events: ' + ','.join(e['kind'] for e in events) if events else ''}")
        p = self.plugin
        if p and p.alive:
            for event in events:
                p.notify("broker.event", event)
        return events

    def _poll_loop(self):
        while True:
            try:
                self.on_tick()
            except Exception as e:  # noqa: BLE001 - a poll failure must not kill the thread
                self.log(self.clean(str(e)), "warn")
            time.sleep(2)

    def on_tick(self):
        """Every second while positions/orders are open, otherwise every ten seconds."""
        if not self.broker_enabled or not self.enctoken:
            return []
        now = time.time()
        with self.lock:
            work = bool(self.positions) or any(o["status"] in ("placing", "working")
                                               for o in self.orders.values())
            due = now - self.last_poll >= (2 if work else 10)
            fresh = self.last_poll == 0.0
        if not (fresh or due):
            return []
        try:
            events = self._refresh_books()
        except PluginError as e:
            self.log(str(e), "warn")
            if e.code == -32005:
                self.notice("warn", str(e))  # rate limited: the app waits longer between retries
            self.last_poll = now
            return []
        # Always repush: the app otherwise keeps the initial "not connected / zero balance" state on an idle
        # account with no orders or positions, which is exactly when the user opens the account manager.
        if self.plugin and self.plugin.alive:
            self.plugin.push_state()
        return events

    def on_order_update(self, data):
        """A Kite order postback on the ticker: update the order and notify without waiting for the poll."""
        order_id = str(data.get("order_id") or "")
        if not order_id:
            return
        ticker, row = self._app_symbol(data.get("exchange"), data.get("tradingsymbol"))
        status = self.map_status(data.get("status"))
        with self.lock:
            previous_order = self.orders.get(order_id)
            was = previous_order.get("status") if previous_order else None
            order = dict(previous_order or {
                "id": order_id, "ticker": ticker, "side": "buy", "type": "market",
                "qty": self._to_units(row, num(data.get("quantity"), 0)), "filledQty": 0,
                "limitPrice": num(data.get("price")), "stopPrice": num(data.get("trigger_price")),
                "fields": {"product": str(data.get("product") or "MIS")},
            })
            order.update(status=status,
                         filledQty=self._to_units(row, num(data.get("filled_quantity"), 0)),
                         avgFillPrice=num(data.get("average_price")),
                         message=data.get("status_message"), updatedMs=int(time.time() * 1000))
            self.orders[order_id] = order
        self.last_poll = 0
        self.log(f"order postback {order_id}: {status} filled={order['filledQty']:g} avg={order.get('avgFillPrice')}")
        p = self.plugin
        if p and p.alive:
            kind = {"filled": "executed", "cancelled": "cancelled", "rejected": "rejected"}.get(status)
            if kind and was != status:
                p.notify("broker.event", {"kind": kind, "ticker": order["ticker"], "side": order["side"],
                                          "type": order["type"], "qty": order["qty"],
                                          "price": order.get("avgFillPrice"), "message": order.get("message")})
            p.push_state()

    def state(self):
        """The whole account, as broker.state sends it."""
        with self.lock:
            margins = self.margins or {}
            positions = [dict(x) for x in self.positions]
            holdings = [dict(x) for x in self.holdings]
            orders = sorted(self.orders.values(), key=lambda o: o.get("updatedMs") or 0)[-200:]
            executions = list(self.executions[-200:])
            connected = self.connected_broker
        equity = margins.get("equity") or {}
        commodity = margins.get("commodity") or {}
        cash = sum(num((s.get("available") or {}).get("cash"), 0) for s in (equity, commodity))
        collateral = sum(num((s.get("available") or {}).get("collateral"), 0) for s in (equity, commodity))
        debits = sum(num((s.get("utilised") or {}).get("debits"), 0) for s in (equity, commodity))
        net = sum(num(s.get("net"), 0) for s in (equity, commodity))
        # Kite's available.cash intermittently reports 0 on a funded account while net stays right.
        balance = (net + debits - collateral) if net else cash
        unrealized = sum(num(p.get("unrealizedPnl"), 0) or 0 for p in positions)
        account = {
            "id": self.user_id or "ZERODHA", "name": "Zerodha", "currency": "INR", "isDemo": False,
            "balance": round(balance, 2), "equity": round(balance + unrealized, 2),
            "unrealizedPnl": round(unrealized, 2), "realizedPnl": 0,
            "marginUsed": round(debits, 2), "marginFree": round(balance, 2),
            "values": [{"label": "Net", "value": f"{net:.2f}"}, {"label": "Collateral", "value": f"{collateral:.2f}"}],
        }
        default = DEFAULT_PRODUCT
        if default not in self.PRODUCTS:
            default = "MIS"
        return {
            "connected": connected,
            "accounts": [{"id": account["id"], "name": account["name"]}],
            "account": account,
            "positionMode": "netting",
            "capabilities": {
                "orderTypes": ["market", "limit", "stop", "stopLimit"],
                "brackets": False, "positionBrackets": False, "partialClose": True, "modifyOrders": True,
                "ticketFields": [{"id": "product", "label": "Product", "default": default,
                                  "options": [{"value": p, "label": label} for p, label in self.PRODUCTS.items()]}],
                "durations": [{"id": "day", "label": "Day", "default": True},
                              {"id": "ioc", "label": "Immediate or Cancel", "orderTypes": ["market", "limit"]}],
            },
            "positions": positions, "orders": orders, "executions": executions,
            "pages": [self.holdings_page(holdings)],  # Plugin API 7: the broker's own account tabs
        }

# ── Kite's binary ticker stream (broker-specific protocol) ──
# Kite's own web app talks to these endpoints from a browser session. Send the ordinary browser headers
# alongside the enctoken so the requests read as that same logged-in session, not as an unnamed script.
# The ordinary CORS/client-hint headers the Kite web app sends on its own /oms calls. No Cookie header and no
# Cloudflare clearance token: the enctoken in Authorization is the session, and those cookies cannot be copied
# reliably (and must never be logged).
BROWSER_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": KITE_ORIGIN,
    "Referer": KITE_REFERER,
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Priority": "u=1, i",
    "Sec-CH-UA": '"Not.A/Brand";v="24", "Chromium";v="158"',
    "Sec-CH-UA-Mobile": "?0",
    "Sec-CH-UA-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}
MAX_TOKENS = 3000


class KiteTransportMixin:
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

    def _start_ws(self, generation):
        if self.ws is not None:
            self.ws.stop.set()
        self.ws_generation = generation
        if not self.enctoken:
            self.log("No enctoken yet — live prices will start once it is set", "warn")
            return
        ws = ZerodhaWS(self)
        self.ws = ws
        threading.Thread(target=ws.run, args=(generation,), daemon=True, name=Identity.thread_name("WS")).start()

    def divisor_for(self, token):
        row = self.instruments.id_row(token)
        return divisor_for_exchange(row["kite_exchange"]) if row else 100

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
                modes[wire_id(row)] = "full" if ticker in full or series else "quote"
        return modes

    def forward_subscription(self):
        modes = self._ws_modes()
        if modes:
            self.log(f"stream subscription: {len(modes)} tokens "
                     f"({sum(1 for m in modes.values() if m == 'full')} full)", "debug")
        if self.ws is not None:
            self.ws.update(modes)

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
                meta = self.instruments.id_meta.get(token)  # lock-free, replaced atomically on master reload
                if meta is None:
                    continue
                ticker, tick_size = meta
                wanted_series = {s for s in self.oi_subscribed
                                 if (sr := self._series_row(s)) is not None and wire_id(sr[0]) == token}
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
                new_day = not d or d[0] != day_start
                if new_day:
                    d = [day_start, ohlc.get("open") or price, ohlc.get("high") or price,
                         ohlc.get("low") or price, price, volume]
                else:
                    d = list(d)
                    d[2] = max(d[2], ohlc.get("high") or price)
                    d[3] = min(d[3], ohlc.get("low") or price)
                    d[4], d[5] = price, volume
                q["day"] = d
                minute_start = now // 60 * 60
                # Kite's volume is cumulative for the day. A fresh cache (plugin restart), a new
                # trading day or a long stream gap has no baseline: treating the whole cumulative
                # value as this minute's volume would spike every chart. The history refresh fills
                # the real volume; subsequent ticks carry only their increment.
                previous = q.get("_last_vol")
                stalled = previous is None or new_day or now - (q.get("_last_vol_at") or 0) > 60
                delta = 0 if stalled else max(0, volume - previous)
                q["_last_vol"] = volume
                q["_last_vol_at"] = now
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
                            values = [oi, oi, oi, oi, 0]  # the plain minute/day caches stay as they were
                            fields = [{"name": "Open Interest", "value": oi},
                                      {"name": "OI day high", "value": t.get("oi_day_high")},
                                      {"name": "OI day low", "value": t.get("oi_day_low")}]
                            # Per-resolution forming OI bars: day open/high/low/volume from this
                            # timeframe's ticks, close = the current bucket's OI. Never touches 1D.
                            live = self.quotes.setdefault(series_ticker, {}).setdefault("oi_live", {})
                            day = ist_midnight(now)
                            for res, secs in INTRADAY_SECONDS.items():
                                bucket = now // secs * secs
                                st = live.get(res)
                                if st is None or st["day"] != day:
                                    live[res] = {"day": day, "first": oi, "high": oi, "low": oi,
                                                 "last": oi, "bucket": bucket, "close": oi}
                                else:
                                    st["high"] = max(st["high"], oi)
                                    st["low"] = min(st["low"], oi)
                                    st["last"] = oi
                                    st["bucket"] = bucket
                                    st["close"] = oi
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

    def fetch_corporate_events(self, wire, start, end, chunk_days):
        """Kite's corporate-action OMS, mapped to the app's chart-event shape."""
        if not self.enctoken:
            return []
        merged = []
        while start <= end:
            stop = min(start + timedelta(days=chunk_days - 1), end)
            path = (f"/oms/instruments/events/{wire}"
                    f"?from={start.isoformat()}&to={stop.isoformat()}")
            try:
                data = self._json(path, timeout=15)
            except PluginError as e:
                self.log(f"corporate events {wire}: {e}", "warn")
                break
            rows = data if isinstance(data, list) else (data.get("data") or [])
            for r in rows:  # chunks overlap at boundaries; one action per ex-date
                if isinstance(r, dict) and not any(
                        x.get("action_type") == r.get("action_type") and x.get("ex_date") == r.get("ex_date")
                        for x in merged):
                    merged.append(r)
            start = stop + timedelta(days=1)
        events = [self._map_event(r) for r in merged if isinstance(r, dict)]
        events.sort(key=lambda e: e["time"])
        return events

    @staticmethod
    def _map_event(raw):
        """Kite corporate action → the app's chart-event shape (dividend / split markers)."""
        action = str(raw.get("action_type") or "").lower()
        meta = raw.get("meta") or {}
        first, second = num(meta.get("ratio_1")), num(meta.get("ratio_2"))
        if action == "dividend":
            # Kite's meta: ratio_1 is the face value, ratio_2 is the dividend per share. ratio_1/ratio_2 is the
            # percentage denominator (often 10), which made every dividend read "10.00".
            amount = second if second is not None else num(meta.get("amount"))
            label = f"{amount:.2f}" if amount is not None else "0.00"
            kind = "dividend"
        elif action in ("bonus", "split"):
            label = f"{int(first or 1)}:{int(second or 1)} {action}"
            kind = "split"
        else:
            label, kind = action or "event", "dividend"
        when = 0
        try:
            when = int(datetime.strptime(str(raw.get("ex_date")), "%Y-%m-%d")
                       .replace(tzinfo=TZ_IST).timestamp())
        except (ValueError, TypeError):
            pass
        return {"time": when, "kind": kind, "label": label, "action": action,
                "date": str(raw.get("ex_date") or ""), "meta": meta}

    @staticmethod
    def wire_events(events):
        """Broker event rows → Plugin API 5 events (dividend amount, bonus/split ratio)."""
        out = []
        for e in events:
            action, date = e.get("action"), e.get("date")
            if not date:
                continue
            meta = e.get("meta") or {}
            first, second = num(meta.get("ratio_1")), num(meta.get("ratio_2"))
            if action == "dividend":
                # ratio_2 is the rupees-per-share paid; ratio_1 is the face value. Dividing them made every
                # dividend read 10.00 regardless of the actual payout.
                amount = second if second is not None else num(meta.get("amount"))
                if amount is None:
                    continue
                out.append({"type": "dividend", "date": date, "amount": amount})
            elif action == "bonus":
                # A 1:1 bonus is a 1 → 2 split: the holder ends with both lots.
                out.append({"type": "split", "date": date, "from": 1,
                            "to": int((first or 1) + (second or 1))})
            elif action == "split":
                out.append({"type": "split", "date": date, "from": int(first or 1),
                            "to": int(second or 1)})
        return out

    @staticmethod
    def _date_text(ts):
        return urllib.parse.quote(datetime.fromtimestamp(ts, TZ_IST).strftime("%Y-%m-%d %H:%M:%S"), safe="")

    def _history_one(self, row, interval, frm, to, oi=False, timeout=30):
        """Price bars; daily OI is a flat 5-value bar, intraday OI carries day OHLCV in one bar.

        For an intraday OI request the day's open/high/low/volume come from that same timeframe's
        candles: [t, day_first, day_high, day_low, bar_oi, day_last]. 1D keeps [t, oi, oi, oi, oi].
        """
        token = wire_id(row)
        path = (HISTORY_PATH.format(token=token, interval=interval)
                + f"?from={self._date_text(frm)}&to={self._date_text(to)}&oi=1")
        data = self._json(path, timeout=timeout)
        out = []
        raw_oi = {}  # bar time → the last OI value Kite reported for it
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
                if interval == "day":
                    if out and out[-1][0] == t:
                        out[-1] = [t, value, value, value, value]
                    else:
                        out.append([t, value, value, value, value])
                else:
                    raw_oi[t] = value  # same-time candles: the last OI wins
            elif out and out[-1][0] == t:
                out[-1] = [t, out[-1][1], max(out[-1][2], h), min(out[-1][3], low), c,
                           (out[-1][5] or 0) + v]
            else:
                out.append([t, o, h, low, c, int(v)])
        if oi and interval != "day" and raw_oi:
            by_day = {}
            for t, value in raw_oi.items():
                by_day.setdefault(ist_midnight(t), []).append((t, value))
            for rows in by_day.values():
                rows.sort()
                first, last = rows[0][1], rows[-1][1]
                high = max(value for _, value in rows)
                low = min(value for _, value in rows)
                for t, value in rows:
                    out.append([t, first, high, low, value, last])
        out.sort(key=lambda b: b[0])
        return out


class Broker(KiteBrokerMixin, KiteTransportMixin):
    """The one base the plugin core needs from this broker."""


    def broker_watchlists(self):
        """Lists from this broker's holdings and instrument master (Plugin API 4)."""
        prefix = Identity.log_prefix
        lists = []
        held, seen = [], set()
        for h in self.holdings:
            sym = h.get("symbol")
            if isinstance(sym, str) and sym and sym not in seen:
                seen.add(sym)
                held.append(sym)
        if held:
            lists.append({"id": f"{prefix}-holdings", "name": f"Holdings ({Identity.name})",
                          "symbols": held[:1000], "sections": []})
        lists.extend(self._master_watchlists())
        held_up = {s.upper() for s in held}
        sections = []
        for section in getattr(self, "nse_upcoming_sections", []) or []:
            syms = [s for s in section["symbols"] if s.upper() in held_up]
            if syms:
                sections.append({"name": section["name"], "symbols": syms})
        if sections:
            lists.append({"id": f"{prefix}-holdings-events", "name": "My Holdings — Upcoming Events",
                          "symbols": [], "sections": sections})
        return lists

    def _master_watchlists(self):
        """Master-derived lists, rebuilt once per IST day (the master itself is day-stamped)."""
        day = datetime.now(TZ_IST).date()
        with self.lock:
            if getattr(self, "_broker_watchlists_day", None) == day:
                return list(self._broker_watchlists)
        rows = self.instruments.rows
        if not rows:
            return []  # do not cache an empty master; the first load fills it
        out = []
        names = {str(r.get("name") or "").strip().upper() for r in rows
                 if r["exchange"] == "NFO" and r.get("type") in ("futures", "option")}
        symbols, _ = self._resolve_nse_symbols(sorted(names), rows)
        if symbols:
            out.append({"id": f"{Identity.log_prefix}-nse-fno", "name": "NSE FNO",
                        "symbols": symbols[:1000], "sections": []})
        nse_idx = [f"NSE_INDEX:{r['symbol']}" for r in rows
                   if r["type"] == "index" and r["exchange"] == "NSE_INDEX"][:1000]
        bse_idx = [f"BSE_INDEX:{r['symbol']}" for r in rows
                   if r["type"] == "index" and r["exchange"] == "BSE_INDEX"][:1000]
        if nse_idx or bse_idx:
            sections = []
            if nse_idx:
                sections.append({"name": "NSE Index", "symbols": nse_idx})
            if bse_idx:
                sections.append({"name": "BSE Index", "symbols": bse_idx})
            out.append({"id": f"{Identity.log_prefix}-indices", "name": "Indices",
                        "symbols": [], "sections": sections})
        if nse_idx:
            out.append({"id": f"{Identity.log_prefix}-nse-indices", "name": "NSE Indices",
                        "symbols": [], "sections": [{"name": "NSE Index", "symbols": nse_idx}]})
        if bse_idx:
            out.append({"id": f"{Identity.log_prefix}-bse-indices", "name": "BSE Indices",
                        "symbols": [], "sections": [{"name": "BSE Index", "symbols": bse_idx}]})
        nifty_options = self._nifty_options_watchlist(rows)
        if nifty_options:
            out.append(nifty_options)
        with self.lock:
            self._broker_watchlists_day = day
            self._broker_watchlists = out
        return list(out)

    @staticmethod
    def _option_strike(ticker, expiry):
        """The strike number in a Kite option ticker, using the expiry to know where it starts.

        Weekly NIFTY tickers use `NIFTY26D1525900CE` (D = December, 15 = day); monthly ones use
        `NIFTY26DEC25900CE` or `NIFTY2710525900CE`. The expiry tells us which prefix to strip,
        so we never mistake the date's digits for part of the strike.
        """
        base = str(ticker or "").upper()
        if base.endswith(("CE", "PE")):
            base = base[:-2]
        try:
            when = date.fromisoformat(str(expiry))
        except (ValueError, TypeError):
            return None
        yy, dd = when.strftime("%y"), f"{when.day:02d}"
        prefixes = (
            f"NIFTY{yy}{MONTH_LETTERS[when.month - 1]}{dd}",
            f"NIFTY{yy}{MONTH_CODES[when.month - 1]}",
            f"NIFTY{yy}{when.month}{dd}",
            f"NIFTY{yy}{when.month:02d}{dd}",
        )
        for prefix in prefixes:
            if base.startswith(prefix):
                rest = base[len(prefix):]
                return int(rest) if rest.isdigit() else None
        return None

    def _nifty_options_watchlist(self, rows):
        """Current weekly NIFTY chain: index + continuous future, 30 middle strikes for CE and PE.

        The master is day-stamped and `_master_watchlists` caches this for the day. The current weekly
        expiry is the first one not in the past; the 30 strikes are centred on the listed chain, so
        there are 15 below and 15 above its middle.
        """
        today = datetime.now(TZ_IST).date()
        options = []
        for r in rows:
            if r.get("exchange") != "NFO" or r.get("type") != "option":
                continue
            if str(r.get("name") or "").strip().upper() != "NIFTY":
                continue
            ticker = str(r.get("ticker") or "").upper()
            if not (ticker.endswith("CE") or ticker.endswith("PE")):
                continue
            try:
                expiry = date.fromisoformat(str(r.get("expiry") or ""))
            except (ValueError, TypeError):
                continue
            strike = self._option_strike(ticker, expiry)
            if strike is not None:
                options.append((expiry, strike, ticker))
        if not options:
            return None
        expiries = sorted({e for e, _, _ in options})
        current = next((e for e in expiries if e >= today), expiries[-1])
        by_strike = {}
        for expiry, strike, ticker in options:
            if expiry == current:
                by_strike.setdefault(strike, set()).add(ticker)
        strikes = sorted(by_strike)
        if not strikes:
            return None
        mid = len(strikes) // 2
        chosen = strikes[max(0, mid - 15):mid + 15]
        calls, puts = [], []
        for strike in chosen:
            for ticker in sorted(by_strike[strike]):
                whole = f"NFO:{ticker}"
                if ticker.endswith("CE"):
                    calls.append(whole)
                else:
                    puts.append(whole)
        sections = []
        index_symbols = []
        if any(r.get("exchange") == "NSE_INDEX" and str(r.get("symbol") or r.get("ticker") or "").upper() == "NIFTY"
               for r in rows):
            index_symbols.append("NSE_INDEX:NIFTY")
        continuous = f"NFO:NIFTY{CONTINUOUS_SUFFIX}"
        if continuous in getattr(self.instruments, "continuous", {}):
            index_symbols.append(continuous)
        if index_symbols:
            sections.append({"name": "Index", "symbols": index_symbols})
        if calls:
            sections.append({"name": "Call Strike", "symbols": calls[:30]})
        if puts:
            sections.append({"name": "Put Strike", "symbols": puts[:30]})
        if not sections:
            return None
        return {"id": f"{Identity.log_prefix}-nifty-options", "name": "Nifty-Options",
                "symbols": [], "sections": sections}

    @staticmethod
    def build_continuous(instruments, rows):
        """One synthetic `<ROOT>1!` symbol per NFO root with more than one expiry (TradingView style)."""
        instruments.continuous = {}
        instruments.aliases = {}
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
            symbol = f"{root}{CONTINUOUS_SUFFIX}"
            synthetic = dict(front)
            synthetic.update({"symbol": symbol, "name": root,
                              "description": f"{root} Continuous Future", "continuous": True,
                              "root": root, "expiration": expiry.isoformat()})
            with instruments.lock:
                instruments.by_key[("NFO", symbol)] = synthetic
            whole = f"NFO:{symbol}"
            instruments.continuous[whole] = front["ticker"]
            aliases = instruments.aliases.setdefault(wire_id(front), [])
            for name in (whole, f"NFO:{front['symbol']}"):
                if name not in aliases:
                    aliases.append(name)

class ZerodhaWS:
    """Minimal Kite ticker over stdlib socket: handshake, masked client frames, binary packet parsing.

    `websocket-client` would be simpler but the template is stdlib-only (PyInstaller builds one file with no
    extra wheels). The stream runs on its own thread, reconnects with backoff and resubscribes on reconnect.
    """

    def __init__(self, source):
        self.source = source
        self.lock = threading.Lock()
        self.url = ""
        self.sock = None
        self.buf = bytearray()
        self.tokens = {}  # instrument_token → mode; the whole set the app wants
        self.connected = False
        self.last_message = 0.0
        self.retries = 0
        self.stop = threading.Event()

    def log(self, message, level="info"):
        self.source.log(message, level, "ws")

    # ── frames ──
    def _send_frame(self, opcode, payload, masked=True):
        n = len(payload)
        header = bytearray([0x80 | opcode])
        flag = 0x80 if masked else 0
        if n < 126:
            header.append(flag | n)
        elif n < 65536:
            header.append(flag | 126)
            header += struct.pack(">H", n)
        else:
            header.append(flag | 127)
            header += struct.pack(">Q", n)
        if masked:
            mask = os.urandom(4)
            header += mask
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self.lock:
            if self.sock is not None:
                self.sock.sendall(bytes(header) + payload)

    def _send_json(self, obj):
        self._send_frame(0x1, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def _frames(self):
        """Yield complete (opcode, payload) frames, leaving partial ones in the buffer."""
        while True:
            b = self.buf
            if len(b) < 2:
                return
            opcode = b[0] & 0x0F
            masked = bool(b[1] & 0x80)
            n = b[1] & 0x7F
            at = 2
            if n == 126:
                if len(b) < 4:
                    return
                n = struct.unpack(">H", b[2:4])[0]
                at = 4
            elif n == 127:
                if len(b) < 10:
                    return
                n = struct.unpack(">Q", b[2:10])[0]
                at = 10
            mask = b""
            if masked:
                if len(b) < at + 4:
                    return
                mask = b[at:at + 4]
                at += 4
            if len(b) < at + n:
                return
            payload = bytes(b[at:at + n])
            if masked:
                payload = bytes(x ^ mask[i % 4] for i, x in enumerate(payload))
            del self.buf[:at + n]
            yield opcode, payload

    # ── subscriptions ──
    def update(self, modes):
        """Replace the subscribed tokens with a token → mode map ('quote' or 'full').

        The order ticket needs a real bid/ask and the DOM needs the book, so those tokens stream in Kite's
        full mode; chart-only tokens stay in quote mode. The stream carries one mode per token.
        """
        new = {int(t): m for t, m in modes.items()}
        if len(new) > MAX_TOKENS:
            self.source.log(f"watchlist/charts want {len(new)} tokens; Kite allows {MAX_TOKENS} — "
                            f"subscribing to the first {MAX_TOKENS}", "warn")
            new = dict(list(new.items())[:MAX_TOKENS])
        with self.lock:
            removed = set(self.tokens) - set(new)
            added, changed = [], []
            for token, mode in new.items():
                if token not in self.tokens:
                    added.append(token)
                elif self.tokens[token] != mode:
                    changed.append(token)
            self.tokens = new
        if removed and self.connected:
            self._send_json({"a": "unsubscribe", "v": sorted(removed)})
        for group, is_added in ((added, True), (changed, False)):
            by_mode = {}
            for token in group:
                by_mode.setdefault(new[token], []).append(token)
            for mode, tokens in by_mode.items():
                if is_added:
                    self._subscribe(sorted(tokens), mode)
                elif self.connected:
                    self._send_json({"a": "mode", "v": [mode, sorted(tokens)]})

    def _subscribe(self, tokens, mode):
        """Kite takes up to 3000 tokens per connection; batches of 200 keep each frame small."""
        if not self.connected:
            return
        for i in range(0, len(tokens), 200):
            batch = tokens[i:i + 200]
            self._send_json({"a": "subscribe", "v": batch})
            self._send_json({"a": "mode", "v": [mode, batch]})
            time.sleep(0.05)

    def _resubscribe(self):
        with self.lock:
            by_mode = {}
            for token, mode in self.tokens.items():
                by_mode.setdefault(mode, []).append(token)
        for mode, tokens in by_mode.items():
            self._subscribe(sorted(tokens), mode)

    # ── connection ──
    def run(self, generation):
        while self.source.ws_generation == generation and not self.stop.is_set():
            try:
                self._once(generation)
            except AuthError as e:
                self.log(f"enctoken refused: {e}", "warn")
                self.source.auth_failed()
                return
            except Exception as e:  # noqa: BLE001 - the stream is best effort; it retries
                self.source._perf["reconnects"] += 1
                self.log(f"stream reconnecting ({self.source.clean(str(e))})", "warn")
            self.connected = False
            if self.source.ws_generation != generation or self.stop.is_set():
                return
            delay = min(2 * (1.5 ** min(self.retries, 8)), 30)
            self.retries += 1
            if self.stop.wait(delay):
                return

    def _once(self, generation):
        url = self.source.ws_url()
        self.url = url
        parts = urllib.parse.urlsplit(url)
        secure = parts.scheme == "wss"
        host = parts.hostname or "127.0.0.1"
        port = parts.port or (443 if secure else 80)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        raw = socket.create_connection((host, port), timeout=10)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if secure else raw
        try:
            challenge = base64.b64encode(os.urandom(16)).decode()
            sock.sendall((f"GET {target} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                          f"User-Agent: {BROWSER_UA}\r\n"
                          f"Accept-Language: {BROWSER_HEADERS['Accept-Language']}\r\n"
                          "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {challenge}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk:
                    raise OSError("the stream closed during the handshake")
                head += chunk
            header, _, rest = head.partition(b"\r\n\r\n")
            status = header.split(b"\r\n", 1)[0]
            if b" 101" not in status:
                text = status.decode(errors="replace")
                if b" 403" in status or b" 401" in status:
                    raise AuthError(text)
                raise OSError(text)
            accept = base64.b64encode(hashlib.sha1(
                (challenge + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            if accept.encode() not in header:
                raise OSError("the stream's WebSocket accept does not match")
            with self.lock:
                self.sock = sock
                self.buf = bytearray(rest)
                self.connected = True
                self.last_message = time.time()
            self.retries = 0
            self.log("connected")
            self._resubscribe()
            sock.settimeout(60)
            while self.source.ws_generation == generation and not self.stop.is_set():
                chunk = sock.recv(65536)
                if not chunk:
                    raise OSError("the stream closed")
                self.buf += chunk
                for opcode, payload in self._frames():
                    self._frame(opcode, payload)
        finally:
            with self.lock:
                self.sock = None
                self.connected = False
            try:
                sock.close()
            except OSError:
                pass

    def _frame(self, opcode, payload):
        self.last_message = time.time()
        if opcode == 0x8:  # close
            raise OSError("the stream sent a close frame")
        if opcode == 0x9:  # ping → pong
            self._send_frame(0xA, payload, masked=True)
            return
        if opcode == 0xA:
            return
        if opcode == 0x1:
            try:
                data = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return
            if data.get("type") == "error":
                text = str(data.get("data") or "")
                lower = text.lower()
                if any(x in lower for x in ("403", "401", "token", "unauthor", "forbidden")):
                    raise AuthError(text)
                self.log(self.source.clean(text), "warn")
            elif data.get("type") == "order" and data.get("data"):
                # Kite pushes order postbacks on the ticker without a subscription (phase 2).
                self.source.on_order_update(data["data"])
            return
        if opcode != 0x2 or len(payload) == 0:
            return
        if len(payload) == 1:  # Kite's one-byte heartbeat
            return
        ticks = self._parse_binary(payload)
        if ticks:
            self.source.on_ticks(ticks)

    def _parse_binary(self, data):
        if len(data) < 2:
            return []
        count = struct.unpack(">H", data[0:2])[0]
        out, at = [], 2
        for _ in range(count):
            if at + 2 > len(data):
                break
            n = struct.unpack(">H", data[at:at + 2])[0]
            at += 2
            if at + n > len(data):
                break
            packet, at = data[at:at + n], at + n
            token = struct.unpack(">I", packet[0:4])[0] if len(packet) >= 4 else 0
            divisor = self.source.divisor_for(token)
            tick = self._parse_packet(packet, divisor)
            if tick:
                out.append(tick)
        return out

    @staticmethod
    def _parse_packet(packet, divisor):
        """Kite's binary layouts: 8 = LTP, 28/32 = index, 44 = quote, 184 = full (depth)."""
        if len(packet) < 8:
            return None
        token = struct.unpack(">I", packet[0:4])[0]
        try:
            ltp = struct.unpack(">i", packet[4:8])[0] / divisor
        except struct.error:
            return None
        mode = "ltp" if len(packet) == 8 else ("full" if len(packet) >= 184 else "quote")
        tick = {"instrument_token": token, "last_price": ltp, "mode": mode, "ohlc": {}}
        if len(packet) in (28, 32):
            # Index layout: token, ltp, high, low, open, close (previous close), change.
            f = struct.unpack(">7i", packet[0:28])
            tick["ohlc"] = {"open": f[4] / 100.0, "high": f[2] / 100.0,
                            "low": f[3] / 100.0, "close": f[5] / 100.0}
        if len(packet) >= 44:
            f = struct.unpack(">11i", packet[0:44])
            tick.update(volume=f[4], last_traded_quantity=f[2],
                        average_traded_price=f[3] / divisor,
                        total_buy_quantity=f[5], total_sell_quantity=f[6])
            tick["ohlc"] = {"open": f[7] / divisor, "high": f[8] / divisor,
                            "low": f[9] / divisor, "close": f[10] / divisor}
        if len(packet) >= 60:
            # Full packet: open interest at 48-52, its day high/low at 52-60, exchange time at 60-64.
            tick["oi"] = float(struct.unpack(">i", packet[48:52])[0])
            tick["oi_day_high"] = float(struct.unpack(">i", packet[52:56])[0])
            tick["oi_day_low"] = float(struct.unpack(">i", packet[56:60])[0])
        if len(packet) >= 184:
            depth = {"buy": [], "sell": []}
            for side, start in (("buy", 64), ("sell", 124)):
                for i in range(5):
                    base = start + i * 12
                    if base + 12 <= len(packet):
                        qty = struct.unpack(">I", packet[base:base + 4])[0]
                        price = struct.unpack(">I", packet[base + 4:base + 8])[0] / divisor
                        orders = struct.unpack(">H", packet[base + 8:base + 10])[0]
                        depth[side].append({"quantity": qty, "price": price, "orders": orders})
            tick["depth"] = depth
        return tick
