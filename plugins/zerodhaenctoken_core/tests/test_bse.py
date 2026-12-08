"""BSE reports: one session warms the site and its cookies are sent on every report GET."""

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import harness  # noqa: F401 - puts the plugin directory on sys.path
import bse


PAYLOAD = ('{"Table":['
           '{"SCRIP_CD":543748,"ScripName":"AARTIPHARM","Cur52wkHigh":1153.75,"ALLTimeHigh":1153.75},'
           '{"SCRIP_CD":500325,"ScripName":"RELIANCE","Cur52wkHigh":1602.0,"ALLTimeHigh":1608.8},'
           '{"SCRIP_CD":500325,"ScripName":"RELIANCE","Cur52wkHigh":1602.0,"ALLTimeHigh":1608.8}'
           '],"Table1":['
           '{"SCRIP_CD":544850,"ScripName":"AARVI","Cur52wkLow":107.4,"ALLTimeLow":107.4},'
           '{"SCRIP_CD":500002,"ScripName":"ABC","Cur52wkLow":50.0,"ALLTimeLow":10.0}'
           ']}')


class Handler(BaseHTTPRequestHandler):
    homes = 0
    pages = 0
    reports = 0
    refuse_first = False

    def do_GET(self):
        if self.path == "/":
            type(self).homes += 1
            self.send_response(200)
            self.send_header("Set-Cookie", f"bse_session=h{type(self).homes}; Path=/")
            self.end_headers()
            self.wfile.write(b"home")
        elif self.path == "/page":
            type(self).pages += 1
            self.send_response(200)
            self.send_header("Set-Cookie", f"ak_bmsc=p{type(self).pages}; Path=/")
            self.end_headers()
            self.wfile.write(b"page")
        elif self.path.startswith("/report"):
            type(self).reports += 1
            cookie = self.headers.get("Cookie") or ""
            if "bse_session=" not in cookie or "ak_bmsc=" not in cookie:
                self.send_response(403)
                self.end_headers()
                return
            if type(self).refuse_first and "bse_session=h1" in cookie:
                self.send_response(403)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(PAYLOAD.encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


class BseReports(unittest.TestCase):
    def setUp(self):
        Handler.homes = Handler.pages = Handler.reports = 0
        Handler.refuse_first = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_port}"
        self.saved = (bse.WARM_URLS, bse.REPORTS, bse.REPORT_HEADERS)
        bse.WARM_URLS = (base + "/", base + "/page")
        bse.REPORTS = {"week52": base + "/report?flag=H"}
        bse.REPORT_HEADERS = {"week52": {"Accept": "application/json, text/plain, */*",
                                         "Referer": base + "/"}}

    def tearDown(self):
        bse.WARM_URLS, bse.REPORTS, bse.REPORT_HEADERS = self.saved
        self.server.shutdown()
        self.server.server_close()

    def test_parse_circuit(self):
        payload = '{"Table":[{"SCRIPNAME":"COSMOFE","SCRIP_CD":523100},{"SCRIPNAME":"UNRYLMA","SCRIP_CD":526113},{"SCRIPNAME":"COSMOFE","SCRIP_CD":523100}]}'
        self.assertEqual(bse.parse_circuit(payload), ["COSMOFE", "UNRYLMA"])
        self.assertEqual(bse.parse_circuit("bad"), [])

    def test_parse_52week(self):
        parsed = bse.parse_52week(PAYLOAD)
        self.assertEqual(parsed["high"], ["AARTIPHARM", "RELIANCE"])
        self.assertEqual(parsed["low"], ["AARVI", "ABC"])
        self.assertEqual(parsed["all_time_high"], ["AARTIPHARM"])  # equals ALLTimeHigh
        self.assertEqual(parsed["all_time_low"], ["AARVI"])        # equals ALLTimeLow
        # date match also counts as all-time (price may differ slightly)
        by_date = bse.parse_52week('{"Table":[{"ScripName":"X","Cur52wkHigh":100,"ALLTimeHigh":101,'
                                   '"Cur52wkHighDT":"2026-12-07T09:15:00","ALLTimeHighDT":"2026-12-07T09:15:00"}],'
                                   '"Table1":[{"ScripName":"Y","Cur52wkLow":50,"ALLTimeLow":49,'
                                   '"Cur52wkLowDT":"2026-12-07T10:00:00","ALLTimeLowDT":"2026-12-07T09:00:00"}]}')
        self.assertEqual(by_date["all_time_high"], ["X"])
        self.assertEqual(by_date["all_time_low"], ["Y"])
        empty = bse.parse_52week("bad")
        self.assertEqual(empty, {"high": [], "low": [], "all_time_high": [], "all_time_low": []})
        empty2 = bse.parse_52week('{"Table":[],"Table1":[]}')
        self.assertEqual(empty2["high"], [])

    def test_session_warms_and_fetches_report(self):
        client = bse.Client(timeout=5)
        text = client.get("week52")
        self.assertIn("AARTIPHARM", text)
        self.assertEqual(Handler.homes, 1)
        self.assertEqual(Handler.pages, 1)
        self.assertEqual(Handler.reports, 1)
        # second call reuses the warmed session
        text = client.get("week52")
        self.assertIn("AARVI", text)
        self.assertEqual(Handler.homes, 1)
        self.assertEqual(Handler.pages, 1)
        self.assertEqual(Handler.reports, 2)

    def test_refused_report_rewarms_session(self):
        Handler.refuse_first = True
        client = bse.Client(timeout=5)
        text = client.get("week52")
        self.assertIn("AARTIPHARM", text)
        self.assertEqual(Handler.homes, 2)
        self.assertEqual(Handler.pages, 2)
        self.assertEqual(Handler.reports, 2)


class BseWatchlist(unittest.TestCase):
    def test_resolve_and_watchlist(self):
        class P:
            pass

        p = P()
        p.bse_week52_high_symbols = []
        p.bse_week52_low_symbols = []
        p.bse_all_time_high_symbols = []
        p.bse_all_time_low_symbols = []
        p._bse = bse.Client(timeout=5)
        p.lock = threading.Lock()
        logs = []
        p.log = lambda msg, level="info", category="api": logs.append((level, category, msg))
        p.instruments = type("I", (), {"rows": [
            {"exchange": "BSE", "ticker": "AARTIPHARM", "symbol": "AARTIPHARM"},
            {"exchange": "BSE", "ticker": "RELIANCE", "symbol": "RELIANCE"},
            {"exchange": "BSE", "ticker": "AARVI", "symbol": "AARVI"},
            {"exchange": "BSE", "ticker": "ABC", "symbol": "ABC"},
            {"exchange": "NSE", "ticker": "RELIANCE", "symbol": "RELIANCE"},
        ]})()

        symbols, skipped = bse.BseDataMixin._resolve_bse_symbols(p, ["AARTIPHARM", "RELIANCE", "MISSING"],
                                                                 p.instruments.rows)
        self.assertEqual(symbols, ["BSE:AARTIPHARM", "BSE:RELIANCE"])
        self.assertEqual(skipped, 1)

        # watchlist shape
        real_core = bse._core
        bse._core = lambda: type("M", (), {"Identity": type("I", (), {"log_prefix": "zerdha"})})()
        try:
            p.bse_week52_high_symbols = ["BSE:AARTIPHARM", "BSE:RELIANCE"]
            p.bse_all_time_high_symbols = ["BSE:AARTIPHARM"]
            p.bse_week52_low_symbols = ["BSE:AARVI", "BSE:ABC"]
            p.bse_all_time_low_symbols = ["BSE:AARVI"]
            lists = bse.BseDataMixin.bse_watchlists(p)
        finally:
            bse._core = real_core
        self.assertEqual(len(lists), 2)
        self.assertEqual(lists[0]["id"], "zerdha-bse-52week-high")
        self.assertEqual(lists[0]["name"], "BSE 52 Week High")
        self.assertEqual(lists[0]["symbols"], [])
        # All-time-high stocks belong only to "All time High"; the 52W section holds the rest.
        self.assertEqual(lists[0]["sections"], [
            {"name": "All time High", "symbols": ["BSE:AARTIPHARM"]},
            {"name": "52 Week High", "symbols": ["BSE:RELIANCE"]},
        ])
        self.assertEqual(lists[1]["id"], "zerdha-bse-52week-low")
        self.assertEqual(lists[1]["name"], "BSE 52 Week Low")
        self.assertEqual(lists[1]["symbols"], [])
        self.assertEqual(lists[1]["sections"], [
            {"name": "All time Low", "symbols": ["BSE:AARVI"]},
            {"name": "52 Week Low", "symbols": ["BSE:ABC"]},
        ])
