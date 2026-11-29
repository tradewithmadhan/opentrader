"""An in-process fake of the FYERS v3 REST API: no credentials, no internet."""
import base64
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def master(symbol, name, kind="EQ", lot=1, tick=0.05, **extra):
    row = {"symTicker": symbol, "exSymName": name, "minLotSize": lot, "tickSize": tick,
           "optType": "XX", "strikePrice": -1, "expiryDate": "", "isin": "INE000000001",
           "segment": 10, "exchange": 10, "fyToken": "1010000001"}
    row.update(extra)
    return row


MASTERS = {
    "NSE_CM": [master("NSE:SBIN-EQ", "STATE BANK OF INDIA"), master("NSE:RELIANCE-EQ", "RELIANCE INDUSTRIES")],
    "NSE_FO": [master("NSE:NIFTY25OCTFUT", "NIFTY 25 OCT FUT", lot=75, tick=0.05,
                      expiryDate=str(int(time.time()) + 30 * 86400))],
    "BSE_CM": [], "BSE_FO": [], "MCX_COM": [], "NSE_CD": [], "NSE_COM": [],
}


def make_token():
    payload = base64.urlsafe_b64encode(json.dumps(
        {"hsm_key": "fake-hsm", "exp": int(time.time()) + 86400}).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


class Fake:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.handler = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.token = make_token()
        self.orders = [{"id": "O1", "symbol": "NSE:SBIN-EQ", "qty": 2, "side": 1, "type": 1,
                        "productType": "MIS", "limitPrice": 100, "stopPrice": 0, "filledQty": 0,
                        "status": 6, "validity": "DAY"}]
        self.positions = [{"symbol": "NSE:SBIN-EQ", "netqty": 2, "avgPrice": 98}]
        self.auth_code = "code-123"

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, value, ctype="application/json"):
                body = value if isinstance(value, bytes) else json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _record(self):
                with fake.lock:
                    fake.calls.append((self.command, self.path))

            def do_GET(self):
                self._record()
                path, _, query = self.path.partition("?")
                params = urllib.parse.parse_qs(query)
                if path.startswith("/sym_details/"):
                    name = path.split("/")[-1].replace("_sym_master.json", "")
                    rows = MASTERS.get(name)
                    if rows is None:
                        return self._send(404, {"s": "error", "code": -50, "message": "no master"})
                    return self._send(200, {r["symTicker"]: r for r in rows})
                if path == "/data/history":
                    return self._send(200, {"s": "ok", "candles": [
                        [1700000000, 100, 102, 99, 101, 500],
                        [1700000060, 0, 0, 0, 0, 0],
                    ]})
                if path == "/data/quotes":
                    symbols = (params.get("symbols") or [""])[0].split(",")
                    return self._send(200, {"s": "ok", "d": [
                        {"symbol": s, "v": {"lp": 101.5, "prev_close_price": 100, "open_price": 100,
                                            "high_price": 102, "low_price": 99, "volume": 500,
                                            "bid": 101.4, "ask": 101.6}}
                        for s in symbols]})
                if path == "/api/v3/funds":
                    return self._send(200, {"s": "ok", "fund_limit": [
                        {"id": 1, "equityAmount": 100000}, {"id": 10, "equityAmount": 80000},
                        {"id": 2, "equityAmount": 20000}, {"id": 4, "equityAmount": 500}]})
                if path == "/api/v3/positions":
                    return self._send(200, {"s": "ok", "positions": fake.positions})
                if path == "/api/v3/orders":
                    return self._send(200, {"s": "ok", "orderBook": fake.orders})
                if path == "/api/v3/tradebook":
                    return self._send(200, {"s": "ok", "tradeBook": []})
                if path == "/api/v3/profile":
                    return self._send(200, {"s": "ok", "name": "Test"})
                if path == "/login":
                    state = (params.get("state") or [""])[0]
                    target = (params.get("redirect_uri") or [""])[0]
                    sep = "&" if "?" in target else "?"
                    self.send_response(302)
                    self.send_header("Location", f"{target}{sep}auth_code={fake.auth_code}&state={state}")
                    self.end_headers()
                    return
                return self._send(404, {"s": "error", "code": -50, "message": "unknown"})

            def do_POST(self):
                self._record()
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                if self.path == "/api/v3/validate-authcode":
                    return self._send(200, {"s": "ok", "code": 200, "access_token": fake.token})
                if self.path == "/api/v3/orders/sync":
                    return self._send(200, {"s": "ok", "code": 1101, "id": "NEW1"})
                return self._send(200, {"s": "ok", "code": 200})

            def do_PATCH(self):
                self._record()
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                return self._send(200, {"s": "ok", "code": 1102, "id": "O1"})

            def do_DELETE(self):
                self._record()
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                return self._send(200, {"s": "ok", "code": 1103, "id": "O1"})

        return Handler

    def count(self, path):
        with self.lock:
            return sum(1 for _, p in self.calls if p.startswith(path))

    def close(self):
        self.server.shutdown()
        self.server.server_close()
