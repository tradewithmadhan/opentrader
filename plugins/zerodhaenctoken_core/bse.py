"""BSE public reports over one browser-like session.

BSE's api.bseindia.com endpoints are protected by Akamai bot-manager cookies. Warming the
www.bseindia.com home page and then its 52-week-high-low page yields the cookies the API accepts;
this module owns that session so the report can be refreshed on a schedule. Standard library only.
"""
import gzip
import http.client
import json
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

HOME = "https://www.bseindia.com/"
# Warm the home page, then the 52-week page: the latter's response sets the Akamai cookie the API needs.
WARM_URLS = [
    HOME,
    "https://www.bseindia.com/markets/equity/EQReports/HighLow.html?Flag=H",
]

REPORTS = {
    "week52": "https://api.bseindia.com/BseIndiaAPI/api/MktHighLowDataNew/w?scripcode=&HLflag=H&Grpcode=&indexcode=&EQflag=1",
    "circuit_upper": "https://api.bseindia.com/BseIndiaAPI/api/CircuitFillterTO/w?Flag=1&PrecFilter=All&cktType=U&grpindx=I&grpindxtype=Others",
    "circuit_lower": "https://api.bseindia.com/BseIndiaAPI/api/CircuitFillterTO/w?Flag=1&PrecFilter=All&grpindx=I&grpindxtype=Others&cktType=L",
    "board_meetings": "https://api.bseindia.com/BseIndiaAPI/api/boardmeeting_fno/w?ddlindustry=&txtDate=&txtTodate=&ddlPurpose=&ddlbroadcastdtm=&ddlsegment=C&securityName=",
}

REPORT_HEADERS = {
    "week52": {
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.bseindia.com/",
        "Origin": "https://www.bseindia.com",
    },
    "circuit_upper": {
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.bseindia.com/",
        "Origin": "https://www.bseindia.com",
    },
    "circuit_lower": {
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.bseindia.com/",
        "Origin": "https://www.bseindia.com",
    },
    "board_meetings": {
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.bseindia.com/",
        "Origin": "https://www.bseindia.com",
    },
}

RETRY_STATUS = {401, 403, 429}


class Session:
    """A tiny cookie jar: warm the site once, then send its cookies on every report GET."""

    def __init__(self, timeout=15):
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
        conn = (http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=self.timeout) if secure
                else http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=self.timeout))
        request_headers = {
            "User-Agent": UA,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "close",
        }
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
        except Exception:  # noqa: BLE001 - optional enrichment must never break symbol info
            self.last_status = 0
            return 0, ""
        finally:
            conn.close()

    def warm(self):
        if self.warmed and self.cookies:
            return
        self.warmed = True
        for url in WARM_URLS:
            self._once(url, {"Accept": "text/html,application/xhtml+xml,*/*",
                             "Referer": HOME})

    def get(self, url, headers=None, retries=1):
        """Body of a report, or '' when it cannot be read. A refusal re-warms the session once."""
        for attempt in range(retries + 1):
            self.warm()
            status, body = self._once(url, headers)
            if status == 200:
                return body
            if status in RETRY_STATUS and attempt < retries:
                self.cookies.clear()
                self.warmed = False
                time.sleep(0.5)
                continue
            return ""
        return ""


class Client:
    """Report registry + session, with a per-report single-flight."""

    def __init__(self, timeout=15):
        self.session = Session(timeout)
        self._locks = {}
        self._guard = threading.Lock()
        self.reports = dict(REPORTS)

    def get(self, name, url=None, headers=None, timeout=None):
        url = url or self.reports.get(name)
        if not url:
            return ""
        request_headers = headers or REPORT_HEADERS.get(name)
        with self._guard:
            lock = self._locks.setdefault(name, threading.Lock())
        with lock:
            if timeout is not None and timeout != self.session.timeout:
                old, self.session.timeout = self.session.timeout, timeout
                try:
                    return self.session.get(url, request_headers)
                finally:
                    self.session.timeout = old
            return self.session.get(url, request_headers)


def _num(value):
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _same_price(a, b):
    na, nb = _num(a), _num(b)
    return na is not None and nb is not None and abs(na - nb) < 1e-6


def _same_day(a, b):
    """True when both timestamps/dates point to the same calendar day."""
    sa, sb = str(a or "").strip()[:10], str(b or "").strip()[:10]
    return len(sa) == 10 and sa == sb


def _names(rows, price_key):
    out = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("ScripName")
        if not isinstance(name, str) or not name.strip():
            continue
        if row.get(price_key) in (None, ""):
            continue
        symbol = name.strip().upper()
        if symbol in seen:
            continue
        seen.add(symbol)
        out.append(symbol)
    return out


def _row_name(row):
    for key in ("ScripName", "SCRIPNAME", "scripname", "scrip_id", "symbol"):
        name = row.get(key)
        if isinstance(name, str) and name.strip():
            return name.strip().upper()
    return ""


def parse_circuit(text):
    """Tickers from a BSE circuit-filter response (Table rows with SCRIPNAME)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    rows = data.get("Table") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = _row_name(row)
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        out.append(symbol)
    return out


def parse_board_meetings(text):
    """Board meeting rows as {"symbol","purposes"} (PURPOSE_NAME may be ';' separated)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    rows = data.get("Table") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("SHORT_NAME") or row.get("SCRIP_NAME") or row.get("scrip_name")
        if not isinstance(name, str) or not name.strip():
            continue
        raw = row.get("PURPOSE_NAME") or row.get("purpose_name") or ""
        purposes = [p.strip() for p in str(raw).split(";") if p.strip()] or ["Board Meeting"]
        out.append({"symbol": name.strip().upper(), "purposes": purposes})
    return out


def parse_52week(text):
    """Parse BSE 52-week high/low response.

    Returns dict with keys: high, low, all_time_high, all_time_low (lists of ScripName strings).
    Table = 52-week highs, Table1 = 52-week lows. All-time entries are rows where the current
    52-week value equals the all-time value.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {"high": [], "low": [], "all_time_high": [], "all_time_low": []}
    if not isinstance(data, dict):
        return {"high": [], "low": [], "all_time_high": [], "all_time_low": []}
    highs = data.get("Table") if isinstance(data.get("Table"), list) else []
    lows = data.get("Table1") if isinstance(data.get("Table1"), list) else []

    high_names = _names(highs, "Cur52wkHigh")
    low_names = _names(lows, "Cur52wkLow")

    ath = []
    seen = set()
    for row in highs:
        if not isinstance(row, dict):
            continue
        name = row.get("ScripName")
        if not isinstance(name, str) or not name.strip():
            continue
        symbol = name.strip().upper()
        if symbol in seen:
            continue
        if _same_price(row.get("Cur52wkHigh"), row.get("ALLTimeHigh")) or _same_day(row.get("Cur52wkHighDT"), row.get("ALLTimeHighDT")):
            seen.add(symbol)
            ath.append(symbol)

    atl = []
    seen = set()
    for row in lows:
        if not isinstance(row, dict):
            continue
        name = row.get("ScripName")
        if not isinstance(name, str) or not name.strip():
            continue
        symbol = name.strip().upper()
        if symbol in seen:
            continue
        if _same_price(row.get("Cur52wkLow"), row.get("ALLTimeLow")) or _same_day(row.get("Cur52wkLowDT"), row.get("ALLTimeLowDT")):
            seen.add(symbol)
            atl.append(symbol)

    return {"high": high_names, "low": low_names, "all_time_high": ath, "all_time_low": atl}


def _core():
    """The protocol core, imported lazily: bse loads before it is ready."""
    import plugin
    return plugin


class BseDataMixin:
    @staticmethod
    def _resolve_bse_map(names, rows):
        """Bare BSE tickers -> clean app symbols from our master."""
        exact = {r["ticker"].upper(): r for r in rows if r["exchange"] == "BSE"}
        prefixed = {}
        for r in rows:
            if r["exchange"] == "BSE" and "-" in r["ticker"]:
                prefixed.setdefault(r["ticker"].upper().rsplit("-", 1)[0], r)
        out = {}
        for name in names:
            row = exact.get(name) or prefixed.get(name)
            if row:
                out[name] = f"BSE:{row['symbol']}"
        return out

    def _resolve_bse_symbols(self, names, rows):
        """Bare tickers -> clean symbols, with the number that could not be resolved."""
        found = BseDataMixin._resolve_bse_map(names, rows)
        return [found[n] for n in names if n in found][:1000], len(names) - len(found)

    def _refresh_bse_52week(self):
        """BSE's 52-week high/low lists, validated against our instrument master."""
        started = time.monotonic()
        text = self._bse.get("week52", timeout=10)
        status = self._bse.session.last_status
        elapsed = int((time.monotonic() - started) * 1000)
        if not text:
            self.log(f"BSE 52 Week: check FAILED - no body "
                     f"(HTTP {status or 'no response'}, {elapsed}ms)", "warn", "nse")
            return False
        rows = self.instruments.rows
        if not rows:
            self.log("BSE 52 Week: instrument master not loaded yet - validation deferred", category="nse")
            return False
        parsed = parse_52week(text)
        high, high_skipped = self._resolve_bse_symbols(parsed["high"], rows)
        low, low_skipped = self._resolve_bse_symbols(parsed["low"], rows)
        ath, ath_skipped = self._resolve_bse_symbols(parsed["all_time_high"], rows)
        atl, atl_skipped = self._resolve_bse_symbols(parsed["all_time_low"], rows)
        with self.lock:
            changed = (high != self.bse_week52_high_symbols
                       or low != self.bse_week52_low_symbols
                       or ath != self.bse_all_time_high_symbols
                       or atl != self.bse_all_time_low_symbols)
            if changed:
                self.bse_week52_high_symbols = high
                self.bse_week52_low_symbols = low
                self.bse_all_time_high_symbols = ath
                self.bse_all_time_low_symbols = atl
        self.log(f"BSE 52 Week: high {len(high)} (ATH {len(ath)}), low {len(low)} (ATL {len(atl)}), "
                 f"{'CHANGED' if changed else 'unchanged'} "
                 f"(skipped h={high_skipped} l={low_skipped}; HTTP {status}, {elapsed}ms)",
                 category="nse")
        return changed

    def _refresh_bse_circuit(self):
        """BSE upper/lower circuit lists, validated against our instrument master."""
        started = time.monotonic()
        upper_text = self._bse.get("circuit_upper", timeout=10)
        upper_status = self._bse.session.last_status
        lower_text = self._bse.get("circuit_lower", timeout=10)
        lower_status = self._bse.session.last_status
        elapsed = int((time.monotonic() - started) * 1000)
        if not upper_text and not lower_text:
            self.log(f"BSE Circuit: check FAILED - no body "
                     f"(HTTP upper={upper_status or 'no response'} lower={lower_status or 'no response'}, {elapsed}ms)",
                     "warn", "nse")
            return False
        rows = self.instruments.rows
        if not rows:
            self.log("BSE Circuit: instrument master not loaded yet - validation deferred", category="nse")
            return False
        upper, upper_skipped = (self._resolve_bse_symbols(parse_circuit(upper_text), rows)
                                if upper_text else (list(self.bse_circuit_upper_symbols), 0))
        lower, lower_skipped = (self._resolve_bse_symbols(parse_circuit(lower_text), rows)
                                if lower_text else (list(self.bse_circuit_lower_symbols), 0))
        with self.lock:
            changed = (upper != self.bse_circuit_upper_symbols
                       or lower != self.bse_circuit_lower_symbols)
            if changed:
                self.bse_circuit_upper_symbols = upper
                self.bse_circuit_lower_symbols = lower
        self.log(f"BSE Circuit: upper {len(upper)} lower {len(lower)}, "
                 f"{'CHANGED' if changed else 'unchanged'} "
                 f"(skipped u={upper_skipped} l={lower_skipped}; HTTP upper={upper_status} lower={lower_status}, {elapsed}ms)",
                 category="nse")
        return changed

    def _refresh_bse_board_meetings(self):
        """BSE board meetings, once per day (PURPOSE_NAME as section)."""
        today = datetime.now(TZ_IST).strftime("%Y-%m-%d")
        if getattr(self, "_bse_board_day", None) == today and getattr(self, "bse_board_sections", None):
            return False
        started = time.monotonic()
        text = self._bse.get("board_meetings", timeout=10)
        status = self._bse.session.last_status
        elapsed = int((time.monotonic() - started) * 1000)
        if not text:
            self.log(f"BSE Board Meetings: check FAILED - no body "
                     f"(HTTP {status or 'no response'}, {elapsed}ms)", "warn", "nse")
            return False
        rows = self.instruments.rows
        if not rows:
            self.log("BSE Board Meetings: instrument master not loaded yet - validation deferred", category="nse")
            return False
        parsed = parse_board_meetings(text)
        by_purpose = {}
        skipped = 0
        for item in parsed:
            symbol, miss = self._resolve_bse_symbols([item["symbol"]], rows)
            if not symbol:
                skipped += 1
                continue
            resolved = symbol[0]
            for purpose in item["purposes"]:
                bucket = by_purpose.setdefault(purpose, [])
                if resolved not in bucket:
                    bucket.append(resolved)
        sections = [{"name": name, "symbols": syms[:1000]} for name, syms in sorted(by_purpose.items())]
        with self.lock:
            changed = sections != getattr(self, "bse_board_sections", [])
            self.bse_board_sections = sections
            self._bse_board_day = today
        total = sum(len(s["symbols"]) for s in sections)
        self.log(f"BSE Board Meetings: {total} symbols in {len(sections)} purposes, "
                 f"{'CHANGED' if changed else 'unchanged'} ({skipped} skipped; HTTP {status}, {elapsed}ms)",
                 category="nse")
        return changed

    def bse_watchlists(self):
        """Lists from BSE reports (Plugin API 4), as whole symbols."""
        prefix = _core().Identity.log_prefix
        lists = []
        try:
            self.log(f"BSE watchlists build: high={len(self.bse_week52_high_symbols)} ath={len(getattr(self, 'bse_all_time_high_symbols', []))} low={len(self.bse_week52_low_symbols)} atl={len(getattr(self, 'bse_all_time_low_symbols', []))} uc={len(getattr(self, 'bse_circuit_upper_symbols', []))} lc={len(getattr(self, 'bse_circuit_lower_symbols', []))}", "info", "nse")
        except Exception:
            pass
        high = list(self.bse_week52_high_symbols)[:1000]
        ath = list(getattr(self, "bse_all_time_high_symbols", []) or [])[:1000]
        low = list(self.bse_week52_low_symbols)[:1000]
        atl = list(getattr(self, "bse_all_time_low_symbols", []) or [])[:1000]
        upper = list(getattr(self, "bse_circuit_upper_symbols", []) or [])[:1000]
        lower = list(getattr(self, "bse_circuit_lower_symbols", []) or [])[:1000]
        # The app keeps each symbol only once per list, so the sections must be disjoint: an all-time
        # high is also a 52-week high, but belongs only in the All time High section.
        ath_set, atl_set = set(ath), set(atl)
        rest_high = [s for s in high if s not in ath_set]
        rest_low = [s for s in low if s not in atl_set]
        if high or ath:
            sections = []
            if ath:
                sections.append({"name": "All time High", "symbols": ath})
            if rest_high:
                sections.append({"name": "52 Week High", "symbols": rest_high})
            lists.append({"id": f"{prefix}-bse-52week-high", "name": "BSE 52 Week High",
                          "symbols": [], "sections": sections})
        if low or atl:
            sections = []
            if atl:
                sections.append({"name": "All time Low", "symbols": atl})
            if rest_low:
                sections.append({"name": "52 Week Low", "symbols": rest_low})
            lists.append({"id": f"{prefix}-bse-52week-low", "name": "BSE 52 Week Low",
                          "symbols": [], "sections": sections})
        if upper or lower:
            sections = []
            if upper:
                sections.append({"name": "Upper Circuit", "symbols": upper})
            if lower:
                sections.append({"name": "Lower Circuit", "symbols": lower})
            lists.append({"id": f"{prefix}-bse-circuit", "name": "BSE Circuit",
                          "symbols": [], "sections": sections})
        board = list(getattr(self, "bse_board_sections", []) or [])
        if board:
            lists.append({"id": f"{prefix}-bse-board-meetings", "name": "BSE BoardMeetings",
                          "symbols": [], "sections": board})
        return lists
