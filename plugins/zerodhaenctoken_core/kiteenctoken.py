"""Broker-dependent Kite enctoken code: URLs, history caps and the personal /oms API.

Everything in this module belongs to one broker. The plugin core imports the constants and the
KiteBrokerMixin, so adding another broker means writing another module like this one, not editing
the protocol layer.
"""
import base64
import csv
import io
import hashlib
import json
import os
import socket
import ssl
import struct
import urllib.parse
import threading
import time
from datetime import datetime, timedelta, timezone

TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")

KITE_VERSION = "3.0.0"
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
SECOND_INTERVALS = {"5S": 5, "10S": 10, "15S": 15, "30S": 30, "45S": 45}  # tick-built fallback only
SERVED_INTERVALS = list(INTERVALS)
HOUR_INTERVALS = {"60minute", "2hour", "3hour", "4hour"}
HISTORY_DAYS_MAX = {"minute": 10950, "day": 10950}

# Bump only when parse_master_csv's output shape changes; not on every plugin release (the master is 31 MB).
MASTER_CACHE_VERSION = 1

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
    def _interval_for(self, resolution):
        interval = INTERVALS.get(resolution)
        if interval is None:
            raise PluginError(f"Resolution {resolution} is not served by Zerodha", -32602)
        return interval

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
                "id": self.prompt_id, "title": "Zerodha enctoken expired",
                "message": "Log in at kite.zerodha.com, copy the enctoken cookie, and paste it here.",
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
            self.enctoken = self.clean_token(value)
            self.settings["enctoken"] = self.enctoken
            self.awaiting_token = False
            gen = self.ws_generation + 1
        self.log("Enctoken refreshed; reconnecting")
        self._start_ws(gen)
        threading.Thread(target=self._after_token_refresh, daemon=True, name="TokenRecovery").start()

    def _after_token_refresh(self):
        """A fresh token can answer symbols refused earlier; make the app ask them again."""
        try:
            self.instruments.ensure()
            self._load_listings()
        except Exception as e:  # noqa: BLE001 - a slow source must not block the notification
            self.log(f"Reference data after token refresh not ready: {e}", "warn")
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

    def _app_symbol(self, kite_exchange, tradingsymbol):
        """Kite's book/postback symbol → the app's whole symbol and its master row."""
        row = self.instruments.kite_row(kite_exchange, tradingsymbol)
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
        row = self.instruments.kite_row(exchange, ticker)
        return f"{row['exchange']}:{row['ticker']}" if row else None

    def instrument(self, ticker):
        row = self.instruments.row(ticker)
        if row is None:
            raise PluginError(f"Unknown symbol {ticker}", -32004)
        exchange = row["exchange"]
        products = ["MIS", "CNC"] if exchange in ("NSE", "BSE") else ["MIS", "NRML"]
        default = (self.settings.get("product") or "MIS").upper()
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
        product = str((p.get("fields") or {}).get("product") or self.settings.get("product") or "MIS").upper()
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
        default = (self.settings.get("product") or "MIS").upper()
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
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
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
