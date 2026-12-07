"""A local stand-in for the exchange charting API and the two listing CSVs."""
import json
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IST = timezone(timedelta(hours=5, minutes=30))

MASTER = {
    "status": True,
    "data": [
        {"symbol": "RELIANCE-EQ", "scripcode": "738561", "description": "Reliance Industries Limited",
         "type": "Equity", "instrumentType": 1, "exchange": "NSE", "fullname": "NSE:RELIANCE-EQ"},
        {"symbol": "NIFTY 50", "scripcode": "999900", "description": "Nifty 50",
         "type": "Equity", "instrumentType": 0, "exchange": "NSE", "fullname": "NSE:NIFTY 50"},
        {"symbol": "NIFTY26DECFUT", "scripcode": "112233", "description": "NIFTY 31 Dec 2026 FUT",
         "type": "Future and Options", "instrumentType": 0, "exchange": "NSE",
         "fullname": "NSE:NIFTY26DECFUT"},
    ],
}
LISTING = ("SYMBOL,DATE OF LISTING,ISIN NUMBER,FACE VALUE,SERIES\n"
           "RELIANCE,06-OCT-2008,INE002A01018,10,EQ\n")


class Handler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def _send(self, body, content_type="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query)
        type(self).requests.append((parts.path, query))
        if parts.path == "/":
            self.send_response(200)
            self.send_header("Set-Cookie", "nse_session=fake; Path=/")
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"warm")
        elif parts.path == "/v1/exchanges/allSymbols":
            self._send(json.dumps(MASTER))
        elif parts.path == "/v1/charts/symbolHistoricalData":
            start = int(query.get("fromDate", ["0"])[0]) - 19800
            chart = query.get("chartType", ["D"])[0]
            step = max(int(query.get("timeInterval", ["1"])[0]), 60)
            if chart == "I":
                base = int(datetime(2026, 12, 4, 10, 0, tzinfo=IST).timestamp()) + 19800
            else:
                base = start + 19800
                step = 86400
            rows = [{"time": (base + i * step) * 1000,
                     "open": 100 + i, "high": 102 + i, "low": 99 + i,
                     "close": 101 + i, "volume": 1000 + i} for i in range(4)]
            self._send(json.dumps({"status": True, "data": rows}))
        elif parts.path in ("/equity.csv", "/sme.csv"):
            self._send(LISTING, "text/csv")
        else:
            self.send_response(404)
            self.end_headers()


class FakeAPI:
    def __init__(self):
        Handler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self):
        return [p for p, _ in list(Handler.requests)]

    def history_queries(self):
        return [q for p, q in list(Handler.requests)
                if p == "/v1/charts/symbolHistoricalData"]
