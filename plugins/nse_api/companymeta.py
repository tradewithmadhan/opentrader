"""Company metadata from the published GitHub JSON, with a day-stamped per-ticker cache.

Not a Zerodha data source: the company service is independent of the broker. The URLs stay in
plugin.py so tests can point them at a fake server.
"""
import hashlib
import json
import os
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path


TZ_IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")


def _core():
    """The protocol core, imported lazily: nse/companymeta/plugins all load before it is ready."""
    import plugin
    return plugin


class CompanyMetaMixin:
    @staticmethod
    def _profile_cache_path():
        return _core().plugin_data_dir() / "cache" / "company-profiles.json"

    @staticmethod
    def _read_profile_file():
        """The derived per-ticker cache and the day it was built; a bad file never stops the plugin."""
        try:
            with open(CompanyMetaMixin._profile_cache_path(), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            return {}, ""
        if not isinstance(data, dict):
            return {}, ""
        day = str(data.get("date") or "")
        rows = data.get("profiles", data)  # tolerate the old flat cache of earlier versions
        profiles = {str(k): v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}
        return profiles, day

    @staticmethod
    def _read_profile_cache():
        """Just the profiles, for callers that don't care when they were fetched."""
        return CompanyMetaMixin._read_profile_file()[0]

    @staticmethod
    def _read_profile_day():
        return CompanyMetaMixin._read_profile_file()[1]

    def _profile_worker(self):
        """Fetch profiles one at a time. A large watchlist queues its symbols instead of spawning a thread each."""
        while True:
            ticker = self._profile_queue.get()
            try:
                self._company_profile(ticker)
            except Exception:  # noqa: BLE001 - enrichment is optional
                pass
            finally:
                self._profile_queue.task_done()

    _PROFILE_WRITE_LOCK = threading.Lock()

    def _write_profile_cache(self):
        """Write to a private temp file first: two threads can never fight over the same name."""
        path = self._profile_cache_path()
        tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"date": self._profile_day, "profiles": self._profiles}, f)
            with self._PROFILE_WRITE_LOCK:
                os.replace(tmp, path)
        except (OSError, TypeError, ValueError) as e:
            self.log(f"company profile cache not saved: {e}", "warn")
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _load_company_metadata(self):
        """Single-flight wrapper: the startup worker and the profile worker can both ask for it."""
        with self.lock:
            if self._metadata_loading:
                return
            self._metadata_loading = True
        try:
            self._do_load_company_metadata()
        finally:
            with self.lock:
                self._metadata_loading = False

    def _do_load_company_metadata(self):
        """One download of the published company JSON a day, instead of a call per symbol. The JSON
        has all 5,000+ cash equities; the derived per-ticker cache is then reused across restarts."""
        day = datetime.now(TZ_IST).strftime("%Y-%m-%d")
        if self._profiles and self._profile_day == day:
            return
        answer = self._external_json(_core().COMPANY_METADATA_URL, timeout=30)
        rows = answer.get("logos") if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            with self.lock:
                self._profile_failed_until = time.monotonic() + 300.0
            return
        profiles = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            _, sep, ticker = str(row.get("id") or "").partition(":")
            if not (sep and ticker):
                continue
            profile = {key: str(row[field]).strip() for key, field in (
                ("name", "company_name"), ("sector", "sector"),
                ("industry", "industry"), ("oneLine", "one_liner")) if row.get(field)}
            if profile:
                profiles[ticker] = profile  # symbol_info looks these up by the bare ticker
        with self.lock:
            self._profiles = profiles
            self._profile_day = day
        self._write_profile_cache()
        # A late load (settings changed, or the first symbol asked after startup) still needs to
        # invalidate the app's cached infos. During startup the completion point sends the one signal.
        if self._startup_ready.is_set():
            p = self.plugin
            if p and p.alive:
                p.notify("data.symbolInfoChanged", {})

    def _company_profile(self, ticker):
        """Sector/industry/name from the published metadata, fetched once a day in the background."""
        with self.lock:
            hit = self._profiles.get(ticker)
            if hit is not None:
                return hit
            if time.monotonic() < self._profile_failed_until:
                return None
        self._load_company_metadata()
        with self.lock:
            return self._profiles.get(ticker)

