"""NSE public reports over one browser-like session.

NSE refuses a bare GET to its report hosts: the site sets cookies on its own pages that the report
endpoints expect. This module owns that session so every report shares the same cookies, and adding
another NSE API is one line in REPORTS. Standard library only, so the plugin's build stays unchanged.
"""
import csv
import gzip
import http.client
import io
import json

import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
PRICE_BAND_POLL_SEC = 300
EVENTS_FROM = date(1990, 1, 1)
EVENTS_REFRESH_SEC = 3600
EVENTS_CHUNK_DAYS = 1095
EVENTS_FROM = date(1990, 1, 1)
EVENTS_REFRESH_SEC = 3600
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
# One home for the whole session: NSE's .in site sets the cookies the reports accept, including the
# nsearchives.nseindia.com CSVs (verified live).
HOME = "https://www.nseindia.in/"

# Every NSE report the plugin reads. A new endpoint is added here, with its headers when they differ.
REPORTS = {
    "equity": "https://nsearchives.nseindia.in/content/equities/EQUITY_L.csv",
    "sme": "https://nsearchives.nseindia.in/emerge/corporates/content/SME_EQUITY_L.csv",
    "price_band_hitters": "https://www.nseindia.in/api/live-analysis-price-band-hitter",
    "event_calendar": "https://www.nseindia.in/api/event-calendar",
    "volume_gainers": "https://www.nseindia.in/api/live-analysis-volume-gainers",
    "corporate_announcements": "https://www.nseindia.in/api/corporate-announcements",
    "security_list": "https://nsearchives.nseindia.in/content/equities/sec_list_{}.csv",
}
EVENT_CALENDAR_URL = REPORTS["event_calendar"]
CORPORATE_URL = REPORTS["corporate_announcements"]
SECURITY_LIST_URL = REPORTS["security_list"]
# The .com archive mirrors still answer on their own, but after a .in API call in the same session they can
# return nothing. Keep .in as the common host and use these only if it fails.
FALLBACKS = {
    "https://nsearchives.nseindia.in/content/equities/EQUITY_L.csv":
        "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://nsearchives.nseindia.in/emerge/corporates/content/SME_EQUITY_L.csv":
        "https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv",
}
REPORT_HEADERS = {
    "equity": {"Accept": "text/csv,*/*", "Referer": HOME},
    "sme": {"Accept": "text/csv,*/*", "Referer": HOME},
    "price_band_hitters": {"Accept": "application/json,text/plain,*/*",
                           "Referer": "https://www.nseindia.in/"},
    "event_calendar": {"Accept": "application/json,text/plain,*/*",
                       "Referer": "https://www.nseindia.in/"},
    "volume_gainers": {"Accept": "application/json,text/plain,*/*",
                       "Referer": "https://www.nseindia.in/"},
    "corporate_announcements": {"Accept": "application/json,text/plain,*/*",
                                "Referer": "https://www.nseindia.in/"},
    "security_list": {"Accept": "text/csv,*/*", "Referer": HOME},
}
# Pages whose cookies the report hosts look for, tried in order until one sets them.
WARM_URLS = (HOME, "https://www.nseindia.com/")
RETRY_STATUS = {401, 403, 429}


def _core():
    """The protocol core, imported lazily: nse/companymeta/plugins all load before it is ready."""
    import plugin
    return plugin


class Session:
    """A tiny cookie jar: warm the site once, then send its cookies on every report GET."""

    def __init__(self, timeout=15):
        self.timeout = timeout
        self.cookies = {}
        self.warmed = False
        self.last_status = 0  # status of the latest report GET, for the plugin's log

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
            self._once(url, {"Accept": "text/html,application/xhtml+xml,*/*"})
            if self.cookies:
                return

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
    """Report registry + session, with a per-report single-flight for callers on several threads."""

    def __init__(self, timeout=15):
        self.session = Session(timeout)
        self._locks = {}
        self._guard = threading.Lock()
        self.reports = dict(REPORTS)  # a source may point a report at another host

    def get(self, name, url=None, headers=None, timeout=None):
        """Fetch one report by registry name (or an explicit URL). A new NSE API needs only a REPORTS entry."""
        url = url or self.reports.get(name)
        if not url:
            return ""
        registered = self.reports.get(name)
        fallback = FALLBACKS.get(registered) if url == registered else None
        request_headers = headers or REPORT_HEADERS.get(name)

        def fetch(target):
            text = self.session.get(target, request_headers)
            return text or (self.session.get(fallback, request_headers) if fallback else "")

        with self._guard:
            lock = self._locks.setdefault(name, threading.Lock())
        with lock:
            if timeout is not None and timeout != self.session.timeout:
                old, self.session.timeout = self.session.timeout, timeout
                try:
                    return fetch(url)
                finally:
                    self.session.timeout = old
            return fetch(url)


def listing_date(text):
    """A listing date as UNIX seconds at IST midnight, or None."""
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%Y-%m-%d"):
        try:
            day = datetime.strptime(str(text).strip(), fmt).date()
            return int(datetime(day.year, day.month, day.day, tzinfo=TZ_IST).timestamp())
        except (ValueError, TypeError):
            pass
    return None


def parse_listings(text):
    """CSV rows → {SYMBOL: {date, isin, face, series}}."""
    out = {}
    for raw in csv.DictReader(io.StringIO(text)):
        row = {str(k).strip(): str(v or "").strip() for k, v in raw.items() if k}
        symbol = row.get("SYMBOL") or ""
        date_text = row.get("DATE OF LISTING") or row.get("DATE_OF_LISTING") or ""
        when = listing_date(date_text) if symbol else None
        if when:
            out[symbol.upper()] = {
                "date": when,
                "isin": row.get("ISIN NUMBER") or row.get("ISIN_NUMBER") or row.get("ISIN") or "",
                "face": row.get("FACE VALUE") or row.get("FACE_VALUE") or "",
                "series": row.get("SERIES") or "",
            }
    return out


def security_list_url(day):
    """The dated price-band CSV URL; `day` is a date, written ddmmyyyy as NSE names the file."""
    return SECURITY_LIST_URL.format(day.strftime("%d%m%Y"))


def previous_trading_day(day):
    """The day before `day`, skipping Saturday and Sunday (Monday gives Friday)."""
    previous = day - timedelta(days=1)
    while previous.weekday() >= 5:
        previous -= timedelta(days=1)
    return previous


def parse_security_list(text):
    """The price-band CSV → {symbol, series, band, remarks} rows; band may be 'No Band'."""
    out = []
    for raw in csv.DictReader(io.StringIO(text)):
        symbol = str(raw.get("Symbol") or "").strip().upper()
        if not symbol:
            continue
        out.append({
            "symbol": symbol,
            "series": str(raw.get("Series") or "").strip().upper(),
            "band": str(raw.get("Band") or "").strip(),
            "remarks": str(raw.get("Remarks") or "").strip(),
        })
    return out


def event_calendar_url(index=None, from_date=None, to_date=None):
    """The calendar URL with optional segment and date window (dd-mm-yyyy, NSE's format)."""
    params = {}
    if index:
        params["index"] = index
    if from_date:
        params["from_date"] = from_date
    if to_date:
        params["to_date"] = to_date
    return EVENT_CALENDAR_URL + ("?" + urllib.parse.urlencode(params) if params else "")


def event_calendar_rows(text):
    """Unique (symbol, purpose) pairs from a calendar answer. Equities use `symbol`, SME uses `bm_symbol`."""
    try:
        rows = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol") or row.get("bm_symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            continue
        symbol = symbol.strip().upper()
        purpose = row.get("purpose") or row.get("bm_purpose") or "Event"
        purpose = str(purpose).strip() or "Event"
        if (symbol, purpose) in seen:
            continue
        seen.add((symbol, purpose))
        out.append({"symbol": symbol, "purpose": purpose})
    return out


def corporate_announcements_url(index="equities"):
    """The announcements URL for an NSE segment (`equities` or `sme`)."""
    return CORPORATE_URL + "?" + urllib.parse.urlencode({"index": index})


def parse_volume_gainers(text):
    """Tickers from the volume-gainers report, unique and sorted."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    rows = data.get("data") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    return sorted({r["symbol"].strip().upper() for r in rows
                   if isinstance(r, dict) and isinstance(r.get("symbol"), str) and r["symbol"].strip()})


def parse_corporate_announcements(text):
    """Unique (symbol, purpose, date) rows from NSE's announcements feed."""
    try:
        rows = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = row.get("symbol") or row.get("bm_symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            continue
        symbol = symbol.strip().upper()
        purpose = str(row.get("desc") or "Announcement").strip() or "Announcement"
        when = str(row.get("an_dt") or "").strip()
        key = (symbol, purpose, when)
        if key not in seen:
            seen.add(key)
            out.append({"symbol": symbol, "purpose": purpose, "date": when})
    return out


def parse_event_calendar(text):
    """Tickers from a calendar answer, unique and sorted."""
    return sorted({row["symbol"] for row in event_calendar_rows(text)})


def parse_price_band_hitters(text):
    """Tickers in the price-band-hitter report, unique and sorted.

    The API groups rows under `upper`, `lower` and `both`, each with an `AllSec.data` list and two
    subsets of it. Only AllSec is read to avoid duplicates.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    out = set()
    for side in ("upper", "lower", "both"):
        group = data.get(side)
        if not isinstance(group, dict):
            continue
        all_sec = group.get("AllSec")
        rows = all_sec.get("data") if isinstance(all_sec, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            symbol = row.get("symbol") if isinstance(row, dict) else None
            if isinstance(symbol, str) and symbol.strip():
                out.add(symbol.strip().upper())
    return sorted(out)


def load_listings(client, path, urls=None, timeout=5):
    """Today's parsed listing rows, read from cache or fetched over the shared session.

    `urls` maps report names to URLs; the caller may override the registry (the test harness points
    these at its local server).
    """
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = None
    if data is None:
        data = {}
        for name, url in (urls or REPORTS).items():
            text = client.get(name, url=url, timeout=timeout)
            if text:
                data.update(parse_listings(text))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
        except OSError:
            pass
    return data


class NseDataMixin:
    @staticmethod
    def _resolve_nse_map(names, rows):
        """Bare NSE tickers → clean app symbols from our master.

        Kite stores many cash symbols as NAME-SM / NAME-BE / NAME-ST while NSE's reports use bare names;
        match exact first, then the ticker with its last series suffix removed.
        """
        exact = {r["ticker"].upper(): r for r in rows if r["exchange"] == "NSE"}
        prefixed = {}
        for r in rows:
            if r["exchange"] == "NSE" and "-" in r["ticker"]:
                prefixed.setdefault(r["ticker"].upper().rsplit("-", 1)[0], r)
        out = {}
        for name in names:
            row = exact.get(name) or prefixed.get(name)
            if row:
                out[name] = f"NSE:{row['symbol']}"
        return out

    def _resolve_nse_symbols(self, names, rows):
        """Bare tickers → clean symbols, with the number that could not be resolved."""
        found = self._resolve_nse_map(names, rows)
        return [found[n] for n in names if n in found][:1000], len(names) - len(found)

    def _refresh_price_band(self):
        """Read NSE's live price-band-hitter report and keep its tickers for the watchlist."""
        started = time.monotonic()
        url = REPORTS.get("price_band_hitters", "")
        text = self._nse.get("price_band_hitters", timeout=8)
        status = self._nse.session.last_status
        elapsed = int((time.monotonic() - started) * 1000)
        if not text:
            self.log(f"Price Band Hitters: check FAILED — no body from {url} "
                     f"(HTTP {status or 'no response'}, {elapsed}ms)", "warn", "nse")
            return False
        hitters = parse_price_band_hitters(text)
        if not hitters:
            self.log(f"Price Band Hitters: check FAILED — no tickers parsed from {url} "
                     f"(HTTP {status}, {elapsed}ms)", "warn", "nse")
            return False
        rows = self.instruments.rows
        if not rows:
            self.log(f"Price Band Hitters: {len(hitters)} tickers from NSE, instrument master not loaded yet "
                     f"— validation deferred (HTTP {status}, {elapsed}ms)", category="nse")
            return False
        symbols, skipped = self._resolve_nse_symbols(hitters, rows)
        if not symbols:
            self.log(f"Price Band Hitters: check FAILED — none of the {len(hitters)} tickers is an NSE symbol "
                     f"in our instrument master (HTTP {status}, {elapsed}ms)", "warn", "nse")
            return False
        with self.lock:
            changed = symbols != self.price_band_symbols
            if changed:
                self.price_band_symbols = symbols
        state = "CHANGED" if changed else "unchanged"
        example = ", ".join(symbols[:5])
        self.log(f"Price Band Hitters: {len(symbols)} validated symbols, {state} "
                 f"({skipped} skipped — not in our NSE master; "
                 f"HTTP {status}, {elapsed}ms; e.g. {example})", category="nse")
        return changed

    def _refresh_nse_calendars(self):
        """Two watchlists from NSE's event calendar: all forthcoming, and today's, equities + SME."""
        rows = self.instruments.rows
        if not rows:
            self.log("NSE event calendar: instrument master not loaded yet — validation deferred", category="nse")
            return False
        day = datetime.now(TZ_IST).strftime("%d-%m-%Y")
        groups = (
            ("NSE all Forthcomming", "nse_upcoming_sections",
             (event_calendar_url(), event_calendar_url(index="sme"))),
            ("NSE Today Events", "nse_today_sections",
             (event_calendar_url(index="equities", from_date=day, to_date=day),
              event_calendar_url(index="sme", from_date=day, to_date=day))),
        )
        changed_any = False
        for label, field, urls in groups:
            events = []
            seen = set()
            for url in urls:
                started = time.monotonic()
                text = self._nse.get("event_calendar", url=url, timeout=8)
                status = self._nse.session.last_status
                elapsed = int((time.monotonic() - started) * 1000)
                if not text:
                    self.log(f"{label}: check FAILED — no body from {url} "
                             f"(HTTP {status or 'no response'}, {elapsed}ms)", "warn", "nse")
                    continue
                for event in event_calendar_rows(text):
                    key = (event["symbol"], event["purpose"])
                    if key not in seen:
                        seen.add(key)
                        events.append(event)
            if not events:
                continue
            found = self._resolve_nse_map({e["symbol"] for e in events}, rows)
            grouped = {}
            for event in events:
                symbol = found.get(event["symbol"])
                if not symbol:
                    continue
                names = grouped.setdefault(event["purpose"], [])
                if symbol not in names:
                    names.append(symbol)
            sections = [{"name": purpose, "symbols": sorted(names)[:1000]}
                        for purpose, names in sorted(grouped.items())]
            sections = sections[:1000]
            total = sum(len(s["symbols"]) for s in sections)
            skipped = sum(1 for e in events if e["symbol"] not in found)
            with self.lock:
                changed = sections != getattr(self, field)
                if changed:
                    setattr(self, field, sections)
            changed_any = changed or changed_any
            self.log(f"{label}: {total} validated symbols in {len(sections)} purposes, "
                     f"{'CHANGED' if changed else 'unchanged'} "
                     f"({skipped} skipped — not in our NSE master; "
                     f"e.g. {', '.join(sorted(found.values())[:5])})", category="nse")
        return changed_any

    def _refresh_volume_gainers(self):
        """NSE's volume-gainers list, validated against our master."""
        started = time.monotonic()
        text = self._nse.get("volume_gainers", timeout=8)
        status, elapsed = self._nse.session.last_status, int((time.monotonic() - started) * 1000)
        if not text:
            self.log(f"NSE Volume Gainers: check FAILED — no body "
                     f"(HTTP {status or 'no response'}, {elapsed}ms)", "warn", "nse")
            return False
        rows = self.instruments.rows
        if not rows:
            self.log("NSE Volume Gainers: instrument master not loaded yet — validation deferred", category="nse")
            return False
        symbols, skipped = self._resolve_nse_symbols(parse_volume_gainers(text), rows)
        with self.lock:
            changed = symbols != self.volume_gainers_symbols
            if changed:
                self.volume_gainers_symbols = symbols
        self.log(f"NSE Volume Gainers: {len(symbols)} validated symbols, "
                 f"{'CHANGED' if changed else 'unchanged'} ({skipped} skipped; HTTP {status}, {elapsed}ms)"
                 f"{'; e.g. ' + ', '.join(symbols[:5]) if symbols else ''}", category="nse")
        return changed

    def _refresh_corporate_announcements(self):
        """Latest NSE announcements (equities + SME), grouped by the announcement's purpose."""
        events, seen = [], set()
        for index in ("equities", "sme"):
            url = corporate_announcements_url(index)
            started = time.monotonic()
            text = self._nse.get("corporate_announcements", url=url, timeout=8)
            status, elapsed = self._nse.session.last_status, int((time.monotonic() - started) * 1000)
            if not text:
                self.log(f"NSE Corporate Announcements: check FAILED for {index} — no body "
                         f"(HTTP {status or 'no response'}, {elapsed}ms)", "warn", "nse")
                continue
            for event in parse_corporate_announcements(text):
                key = (event["symbol"], event["purpose"], event["date"])
                if key not in seen:
                    seen.add(key)
                    events.append(event)
        rows = self.instruments.rows
        if not rows or not events:
            return False
        found = self._resolve_nse_map({e["symbol"] for e in events}, rows)
        grouped = {}
        for event in events:
            symbol = found.get(event["symbol"])
            if not symbol:
                continue
            names = grouped.setdefault(event["purpose"], [])
            if symbol not in names:
                names.append(symbol)
        sections = [{"name": purpose, "symbols": sorted(names)[:1000]}
                    for purpose, names in sorted(grouped.items())][:1000]
        with self.lock:
            changed = sections != self.corporate_announcements_sections
            if changed:
                self.corporate_announcements_sections = sections
        total = sum(len(s["symbols"]) for s in sections)
        skipped = sum(1 for e in events if e["symbol"] not in found)
        self.log(f"NSE Corporate Announcements: {total} validated symbols in {len(sections)} purposes, "
                 f"{'CHANGED' if changed else 'unchanged'} ({skipped} skipped)", category="nse")
        return changed

    def _refresh_newly_listed(self):
        """Symbols first listed in the last 90 / 180 days, from today's cached listing CSVs."""
        now_mono = time.monotonic()
        if now_mono - self._newly_listed_at < 86400:
            return False
        day = datetime.now(TZ_IST).strftime("%Y-%m-%d")
        path = _core().plugin_data_dir() / "cache" / f"nse-listings-{day}.json"
        try:
            with open(path, encoding="utf-8") as handle:
                listings = json.load(handle)
        except (OSError, ValueError):
            return False
        rows = self.instruments.rows
        if not rows or not listings:
            return False
        self._newly_listed_at = now_mono
        now = time.time()
        sections = []
        for label, days in (("Last 90 days", 90), ("Last 180 days", 180)):
            names = sorted(k for k, v in listings.items()
                           if v.get("date") and now - v["date"] <= days * 86400)
            symbols, _ = self._resolve_nse_symbols(names, rows)
            if symbols:
                sections.append({"name": label, "symbols": symbols})
        with self.lock:
            changed = sections != self.newly_listed_sections
            if changed:
                self.newly_listed_sections = sections
        self.log(f"NSE Newly Listed: {sum(len(s['symbols']) for s in sections)} symbols in "
                 f"{len(sections)} windows, {'CHANGED' if changed else 'unchanged'}", category="nse")
        return changed

    def _refresh_nse_fno(self):
        """NSE cash stocks that have an NFO future or option, from today's master."""
        now_mono = time.monotonic()
        if now_mono - self._nse_fno_at < 86400:
            return False
        rows = self.instruments.rows
        if not rows:
            return False
        self._nse_fno_at = now_mono
        names = {str(r.get("name") or "").strip().upper() for r in rows
                 if r["exchange"] == "NFO" and r.get("type") in ("futures", "option")}
        symbols, _ = self._resolve_nse_symbols(sorted(names), rows)
        with self.lock:
            changed = symbols != self.nse_fno_symbols
            if changed:
                self.nse_fno_symbols = symbols
        self.log(f"NSE FNO: {len(symbols)} cash stocks with derivatives, "
                 f"{'CHANGED' if changed else 'unchanged'}", category="nse")
        return changed

    def _refresh_holdings_events(self):
        """Our holdings that appear in the upcoming event calendar, grouped by purpose (local join)."""
        now_mono = time.monotonic()
        if now_mono - self._holdings_events_at < 3600:
            return False
        self._holdings_events_at = now_mono
        rows = self.instruments.rows
        if not rows:
            return False
        held = set()
        with self.lock:
            holdings = list(self.holdings)
        for holding in holdings:
            symbol = holding.get("symbol")
            if not isinstance(symbol, str) or not symbol:
                continue
            row = self.instruments.row(symbol)
            exchange, _, ticker = symbol.partition(":")
            held.add(f"{exchange}:{row['symbol'] if row else ticker}".upper())
        sections = []
        for section in self.nse_upcoming_sections:
            symbols = [s for s in section["symbols"] if s.upper() in held]
            if symbols:
                sections.append({"name": section["name"], "symbols": symbols})
        with self.lock:
            changed = sections != self.holdings_event_sections
            if changed:
                self.holdings_event_sections = sections
        self.log(f"My Holdings upcoming events: {sum(len(s['symbols']) for s in sections)} in "
                 f"{len(sections)} purposes, {'CHANGED' if changed else 'unchanged'}", category="nse")
        return changed

    def _refresh_security_lists(self):
        """NSE's dated security list describes the NEXT day, so read the previous trading day's file."""
        today = datetime.now(TZ_IST).date()
        stamp = today.strftime("%Y-%m-%d")
        if self._security_list_day == stamp:
            return False
        day = previous_trading_day(today)
        text = ""
        for _ in range(7):
            url = security_list_url(day)
            started = time.monotonic()
            text = self._nse.get("security_list", url=url, timeout=8)
            status, elapsed = self._nse.session.last_status, int((time.monotonic() - started) * 1000)
            if text:
                self.log(f"NSE price bands: read {day:%d-%m-%Y} list (HTTP {status}, {elapsed}ms)",
                         category="nse")
                break
            self.log(f"NSE price bands: no list for {day:%d-%m-%Y} (HTTP {status or 'no response'}) "
                     f"— trying an earlier trading day", "warn", "nse")
            day = previous_trading_day(day)
        if not text:
            return False
        master = self.instruments.rows
        if not master:
            self.log("NSE price bands: instrument master not loaded yet — validation deferred", category="nse")
            return False
        parsed = parse_security_list(text)
        bands, gsm = {"2": [], "5": [], "10": [], "20": []}, []
        for row in parsed:
            if "GSM" in row["remarks"].upper():
                gsm.append(row)
            if row["band"] in bands:
                bands[row["band"]].append(row)

        plain = lambda band: self._resolve_nse_symbols([r["symbol"] for r in bands[band]], master)[0][:1000]
        band2, band5, band10 = plain("2"), plain("5"), plain("10")
        # Ordinary EQ is the only class above 1000; split it alphabetically into two halves.
        eq_names = sorted({r["symbol"] for r in bands["20"] if r["series"] == "EQ"})
        eq_map = self._resolve_nse_map(eq_names, master)
        eq_all = [eq_map[n] for n in eq_names if n in eq_map]
        middle = (len(eq_all) + 1) // 2
        eq1, eq2 = eq_all[:middle], eq_all[middle:]
        sm_names = sorted({r["symbol"] for r in bands["20"] if r["series"] == "SM"})
        eq_sm = self._resolve_nse_symbols(sm_names, master)[0][:1000]

        gsm_map = self._resolve_nse_map({r["symbol"] for r in gsm}, master)
        stages = {}
        for row in gsm:
            symbol = gsm_map.get(row["symbol"])
            if not symbol:
                continue
            names = stages.setdefault(row["remarks"] or "GSM", [])
            if symbol not in names:
                names.append(symbol)
        gsm_sections = [{"name": stage, "symbols": sorted(names)[:1000]}
                        for stage, names in sorted(stages.items())]

        with self.lock:
            changed = (band2 != self.band_2_symbols or band5 != self.band_5_symbols
                       or band10 != self.band_10_symbols or eq1 != self.band_20_eq1
                       or eq2 != self.band_20_eq2 or eq_sm != self.band_20_sm
                       or gsm_sections != self.gsm_sections)
            if changed:
                self.band_2_symbols, self.band_5_symbols, self.band_10_symbols = band2, band5, band10
                self.band_20_eq1, self.band_20_eq2 = eq1, eq2
                self.band_20_sm, self.gsm_sections = eq_sm, gsm_sections
            self._security_list_day = stamp
        self.log(f"NSE price bands {day:%d-%m-%Y}: 2%={len(band2)} 5%={len(band5)} 10%={len(band10)} "
                 f"20% EQ={len(eq_all)} in 2 lists, SM={len(eq_sm)}; "
                 f"GSM={sum(len(s['symbols']) for s in gsm_sections)} in {len(gsm_sections)} stages, "
                 f"{'CHANGED' if changed else 'unchanged'}", category="nse")
        return changed

    # ── per-symbol history depth from NSE's listing lists (fetched by py over one session) ──
    def _load_listings(self):
        """Single-flight: a watchlist must not make 30 symbolInfo threads fetch the same two CSVs at once."""
        today = datetime.now(TZ_IST).strftime("%Y-%m-%d")
        with self.lock:
            if self._listings_day == today:
                return
            if self._listings_loading is None:
                self._listings_loading = threading.Event()
                mine = True
            else:
                mine = False
        if not mine:
            # This is optional enrichment: never block a symbolInfo request for it. The single fetch fills the cache
            # in a moment, and the app asks again shortly; an empty listing row just means fewer extra fields.
            return
        try:
            path = _core().plugin_data_dir() / "cache" / f"nse-listings-{today}.json"
            data = load_listings(self._nse, path, urls={
                "equity": getattr(self, "_equity_list_url", "") or _core().NSE_EQUITY_LIST_URL,
                 "sme": getattr(self, "_sme_list_url", "") or _core().NSE_SME_LIST_URL,
            }, timeout=5)
            with self.lock:
                self._listings, self._listings_day = data, today
        except Exception as e:  # noqa: BLE001 - the listing data is optional
            self.log(f"NSE listing lists not read: {e}", "warn", "nse")
        finally:
            with self.lock:
                event, self._listings_loading = self._listings_loading, None
                if event is not None:
                    event.set()

    def _listing_of(self, symbol, listings=None):
        """The cached NSE listing row: {date, isin, face, series}. `listings` is a snapshot taken once per request."""
        if not symbol:
            return None
        if listings is None:
            self._load_listings()
            with self.lock:
                listings = self._listings
        entry = listings.get(symbol.upper())
        if entry is None:
            return None
        return entry if isinstance(entry, dict) else {"date": entry}

    def _listed_text(self, symbol, listings=None):
        """dd/mm/yyyy listing date of an NSE symbol, or None (used in longDescription and the Listed field)."""
        entry = self._listing_of(symbol, listings)
        when = entry.get("date") if entry else None
        return datetime.fromtimestamp(when, TZ_IST).strftime("%d/%m/%Y") if when else None

    def _listing_fields(self, symbol, listings=None):
        """The other NSE listing CSV columns we keep: ISIN, face value and series."""
        entry = self._listing_of(symbol, listings) or {}
        return {key: entry[key] for key in ("isin", "face", "series") if entry.get(key)}

    def _history_depth(self, row, listings=None):
        """Per-symbol `history` for data.symbolInfo: the app's hard clamp on history requests and scroll-back.

        NOT the same as the manifest's historyDays* settings: those decide how many days we fetch from Kite in
        one bars() call; this decides how far back the app is allowed to ask at all. The two work together:
        this caps the range, bars() serves it one chunk at a time as the app scrolls.

        NSE equities get min(plugin.HISTORY_DAYS_MAX, days since their DATE OF LISTING) from the listing lists loaded by
        _load_listings(), so an IPO listed last month declares 30 days instead of 30 years. Other exchanges and
        symbols with no listing row get the maxima. NCO has no minute history at Kite, so only `day` is declared.
        """
        listed = None
        if row["exchange"] == "NSE":
            entry = self._listing_of(row["ticker"], listings) or {}
            when = entry.get("date")
            if when:
                listed = max(1, int((time.time() - when) / 86400))
        day = min(_core().HISTORY_DAYS_MAX["day"], listed) if listed else _core().HISTORY_DAYS_MAX["day"]
        minute = min(_core().HISTORY_DAYS_MAX["minute"], listed) if listed else _core().HISTORY_DAYS_MAX["minute"]
        if row["exchange"] == "NCO":
            return {"day": day}
        return {"minute": minute, "day": day}


    @staticmethod
    def _map_event(raw):
        """Kite corporate action → the app's chart-event shape (dividend / split markers)."""
        action = str(raw.get("action_type") or "").lower()
        meta = raw.get("meta") or {}
        first, second = _core().num(meta.get("ratio_1")), _core().num(meta.get("ratio_2"))
        if action == "dividend":
            # Kite's meta: ratio_1 is the face value, ratio_2 is the dividend per share. ratio_1/ratio_2 is the
            # percentage denominator (often 10), which made every dividend read "10.00".
            amount = second if second is not None else _core().num(meta.get("amount"))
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

    def corporate_events(self, ticker):
        """Corporate actions for `ticker`, fetched on a daily-bars request and cached for the day.

        The app's chart-event fields aren't in the plugin protocol yet, but the result carries them so an
        upstream app change only has to read `events` from `data.bars`. Kite already serves adjusted prices;
        these are markers only, never applied to OHLC.
        """
        row = self.instruments.row(ticker)
        if row is None or not self.enctoken:
            return []
        token = row["token"]
        today = datetime.now(TZ_IST).strftime("%Y-%m-%d")
        with self.lock:
            hit = self._events.get(token)
            fresh = hit is not None and hit[0] == today
            if fresh and time.time() - self._events_at.get(token, 0) < EVENTS_REFRESH_SEC:
                return hit[1]
            previous = hit[1] if fresh else None
        path = _core().plugin_data_dir() / "cache" / "events" / f"{token}-{today}.json"
        events = None
        if not fresh:  # a periodic re-check must go to the source, or it can never see a new event
            try:
                with open(path, encoding="utf-8") as f:
                    events = json.load(f)
            except (OSError, ValueError):
                pass
        if events is None:
            merged, start, end = [], EVENTS_FROM, datetime.now(TZ_IST).date()
            while start <= end:
                stop = min(start + timedelta(days=EVENTS_CHUNK_DAYS - 1), end)
                path_q = (f"/oms/instruments/events/{token}"
                          f"?from={start.isoformat()}&to={stop.isoformat()}")
                try:
                    data = self._json(path_q, timeout=15)
                except _core().PluginError as e:
                    self.log(f"corporate events {ticker}: {e}", "warn")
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
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(events, f)
            except OSError:
                pass
        with self.lock:
            self._events[token] = (today, events)
            self._events_at[token] = time.time()
        if previous is not None and previous != events:
            p = self.plugin
            if p and p.alive:
                p.notify("data.eventsChanged", {"tickers": [ticker]})
            self.log(f"corporate events {ticker}: changed, told the app to re-read", "info")
        if events:
            self.log(f"corporate events {ticker}: {len(events)} actions — "
                     + ", ".join(f"{e['action']} {e['date']} {e['label']}" for e in events[-4:]))
        return events

    def watchlists(self):
        """Sample lists from the master plus today's delivery holdings (Plugin API 4), as whole symbols."""
        lists = []
        held = []
        seen = set()
        for h in self.holdings:
            sym = h.get("symbol")
            if isinstance(sym, str) and sym and sym not in seen:
                seen.add(sym)
                held.append(sym)
        if held:
            lists.append({"id": "zerodha-holdings", "name": "Holdings (zerodha)",
                          "symbols": held[:1000], "sections": []})
        if self.price_band_symbols:
            lists.append({"id": "zerodha-price-band-hitters", "name": "NSE Price Band Hitters",
                          "symbols": list(self.price_band_symbols), "sections": []})
        if self.nse_upcoming_sections:
            lists.append({"id": "zerodha-nse-upcoming", "name": "NSE all Forthcomming",
                          "symbols": [], "sections": self.nse_upcoming_sections})
        if self.nse_today_sections:
            lists.append({"id": "zerodha-nse-today-events", "name": "NSE Today Events",
                          "symbols": [], "sections": self.nse_today_sections})
        if self.volume_gainers_symbols:
            lists.append({"id": "zerodha-volume-gainers", "name": "NSE Volume Gainers",
                          "symbols": list(self.volume_gainers_symbols)[:1000], "sections": []})
        if self.corporate_announcements_sections:
            lists.append({"id": "zerodha-corporate-announcements", "name": "NSE Corporate Announcements",
                          "symbols": [], "sections": self.corporate_announcements_sections})
        if self.newly_listed_sections:
            lists.append({"id": "zerodha-newly-listed", "name": "NSE Newly Listed",
                          "symbols": [], "sections": self.newly_listed_sections})
        if self.nse_fno_symbols:
            lists.append({"id": "zerodha-nse-fno", "name": "NSE FNO",
                          "symbols": list(self.nse_fno_symbols)[:1000], "sections": []})
        if self.holdings_event_sections:
            lists.append({"id": "zerodha-holdings-events", "name": "My Holdings — Upcoming Events",
                          "symbols": [], "sections": self.holdings_event_sections})
        bands = (
            ("zerodha-band-2", "NSE 2% Price band", self.band_2_symbols),
            ("zerodha-band-5", "NSE 5% Price band", self.band_5_symbols),
            ("zerodha-band-10", "NSE 10% Price band", self.band_10_symbols),
            ("zerodha-band-20-eq-1", "NSE 20% Price band EQ (1/2)", self.band_20_eq1),
            ("zerodha-band-20-eq-2", "NSE 20% Price band EQ (2/2)", self.band_20_eq2),
            ("zerodha-band-20-sm", "NSE 20% Price band SM", self.band_20_sm),
        )
        for wid, name, symbols in bands:
            if symbols:
                lists.append({"id": wid, "name": name, "symbols": list(symbols)[:1000], "sections": []})
        if self.gsm_sections:
            lists.append({"id": "zerodha-gsm-stage", "name": "NSE GSM STAGE",
                          "symbols": [], "sections": self.gsm_sections})
        rows = self.instruments.rows
        if not rows:
            return lists
        by_ticker = {r["ticker"].upper(): r for r in rows if r["exchange"] == "NSE"}

        def whole(names):
            out = []
            for name in names:
                row = by_ticker.get(name.upper())
                if row is not None:
                    out.append(f"{row['exchange']}:{row['ticker']}")
            return out[:1000]

        blue = whole(_core().SAMPLE_BLUE_CHIPS)
        nse_idx = [f"NSE_INDEX:{r['symbol']}" for r in rows
                   if r["type"] == "index" and r["exchange"] == "NSE_INDEX"][:1000]
        bse_idx = [f"BSE_INDEX:{r['symbol']}" for r in rows
                   if r["type"] == "index" and r["exchange"] == "BSE_INDEX"][:1000]
        if blue:
            lists.append({"id": "zerodha-blue-chips", "name": "NSE blue chips (sample)",
                          "symbols": blue, "sections": []})
        if nse_idx or bse_idx:
            sections = []
            if nse_idx:
                sections.append({"name": "NSE Index", "symbols": nse_idx})
            if bse_idx:
                sections.append({"name": "BSE Index", "symbols": bse_idx})
            lists.append({"id": "zerodha-indices", "name": "Indices",
                          "symbols": [], "sections": sections})
        if nse_idx:
            lists.append({"id": "zerodha-nse-indices", "name": "NSE Indices", "symbols": [],
                          "sections": [{"name": "NSE Index", "symbols": nse_idx}]})
        if bse_idx:
            lists.append({"id": "zerodha-bse-indices", "name": "BSE Indices", "symbols": [],
                          "sections": [{"name": "BSE Index", "symbols": bse_idx}]})
        return lists

    def events_for(self, ticker):
        """Corporate actions in the Plugin API 5 shape the app draws on the chart."""
        row = self.instruments.row(ticker)
        if row is None or row["type"] != "stock":
            return []  # indices and derivatives have no corporate actions on Kite
        events = self.corporate_events(ticker)
        out = []
        for e in events:
            action, date = e.get("action"), e.get("date")
            if not date:
                continue
            meta = e.get("meta") or {}
            first, second = _core().num(meta.get("ratio_1")), _core().num(meta.get("ratio_2"))
            if action == "dividend":
                # Kite's ratio_2 is the rupees-per-share paid; ratio_1 is the face value. Using ratio_1/ratio_2 made
                # every dividend read 10.00 regardless of the actual payout.
                amount = second if second is not None else _core().num(meta.get("amount"))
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
        return out[:5000]

