"""FYERS' binary HSM data socket, implemented with the standard library.

The official SDK uses `websocket-client`; an OpenTrader plugin must stay stdlib-only, so this is a
small port of the frames the SDK builds. One channel, SymbolUpdate and DepthUpdate, with the
snapshot/full field maps from the SDK's map.json.
"""
import base64
import binascii
import json
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse

WS_HOST = "socket.fyers.in"
WS_PATH = "/hsm/v1-5/prod"
SYMBOL_TOKEN_PATH = "/data/symbol-token"

DATA_VAL = ["ltp", "vol_traded_today", "last_traded_time", "exch_feed_time", "bid_size", "ask_size",
            "bid_price", "ask_price", "last_traded_qty", "tot_buy_qty", "tot_sell_qty", "avg_trade_price",
            "OI", "low_price", "high_price", "Yhigh", "Ylow", "lower_ckt", "upper_ckt", "open_price",
            "prev_close_price", "type", "symbol"]
INDEX_VAL = ["ltp", "prev_close_price", "exch_feed_time", "high_price", "low_price", "open_price", "type", "symbol"]
DEPTH_VAL = ["bid_price1", "bid_price2", "bid_price3", "bid_price4", "bid_price5",
             "ask_price1", "ask_price2", "ask_price3", "ask_price4", "ask_price5",
             "bid_size1", "bid_size2", "bid_size3", "bid_size4", "bid_size5",
             "ask_size1", "ask_size2", "ask_size3", "ask_size4", "ask_size5",
             "bid_order1", "bid_order2", "bid_order3", "bid_order4", "bid_order5",
             "ask_order1", "ask_order2", "ask_order3", "ask_order4", "ask_order5", "type", "symbol"]
PRICE_FIELDS = {"ltp", "bid_price", "ask_price", "avg_trade_price", "low_price", "high_price",
                "open_price", "prev_close_price"}
EXCH_SEG = {"1010": "nse_cm", "1011": "nse_fo", "1012": "cde_fo", "1020": "nse_com",
            "1120": "mcx_fo", "1210": "bse_cm", "1211": "bse_fo", "1212": "bcs_fo"}
INDEX_NAMES = {"NSE:NIFTY50-INDEX": "NIFTY 50", "NSE:NIFTYBANK-INDEX": "Nifty Bank",
               "NSE:NIFTYIT-INDEX": "Nifty IT", "NSE:INDIAVIX-INDEX": "India VIX",
               "NSE:NIFTYNEXT50-INDEX": "Nifty Next 50", "BSE:SENSEX-INDEX": "SENSEX",
               "BSE:BANKEX-INDEX": "BANKEX"}


def hsm_key(token):
    """The JWT payload carries the socket's hsm_key and its expiry."""
    parts = token.split(".")
    if len(parts) < 2:
        raise ValueError("not a FYERS access token")
    pad = "=" * (-len(parts[1]) % 4)
    payload = json.loads(base64.urlsafe_b64decode(parts[1] + pad).decode("utf-8"))
    if num(payload.get("exp")) and payload["exp"] < time.time():
        raise ValueError("the FYERS token has expired")
    return str(payload["hsm_key"])


def num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _field(fid, value):
    if isinstance(value, str):
        value = value.encode("ascii")
    elif isinstance(value, int):
        value = bytes([value])
    return bytes([fid]) + struct.pack("!H", len(value)) + value


def auth_frame(key, source="OpenTraderPlugin"):
    """Request 1: authenticate with the hsm_key from the token."""
    body = bytes([1])  # request type
    body += bytes([4])  # field count
    body += _field(1, key)
    body += _field(2, "P")  # mode: paranja (full market data)
    body += _field(3, 1)
    body += _field(4, source)
    return struct.pack("!H", len(body)) + body


def mode_frame(channel=11, full=True):
    """Request 12: full or lite mode on a channel."""
    bits = 1 << channel
    body = bytes([12, 2])
    body += _field(1, struct.pack("!Q", bits))
    body += _field(2, 70 if full else 76)
    return struct.pack("!H", 0) + body  # the SDK sends a zero length prefix for mode frames


def subscribe_frame(tokens, channel=11, unsubscribe=False, access_token="", source="OpenTraderPlugin"):
    """Request 4 (subscribe) or 5 (unsubscribe) with HSM topic tokens."""
    scrips = struct.pack("!H", len(tokens))
    for token in tokens:
        raw = token.encode("ascii")
        scrips += bytes([len(raw)]) + raw
    body = bytes([5 if unsubscribe else 4, 2])
    body += _field(1, scrips)
    body += _field(2, channel)
    # The SDK's length includes the token and source even though they are not in this frame.
    return struct.pack("!H", 18 + len(scrips) + len(access_token) + len(source)) + body


def ack_frame(number):
    body = bytes([3, 1]) + _field(1, struct.pack("!I", number))
    return struct.pack("!H", len(body) + 2) + body


PING = bytes([0, 1, 11])


def hsm_tokens(symbols, conversion, depth=False):
    """Turn the symbol-token reply into HSM topics, exactly as the SDK's SymbolConversion does."""
    out = {}
    for symbol, token in (conversion or {}).items():
        seg = str(token)[:4]
        if seg not in EXCH_SEG:
            continue
        segment = EXCH_SEG[seg]
        is_index = symbol.upper().endswith("-INDEX")
        if is_index and not depth:
            bare = INDEX_NAMES.get(symbol) or symbol.split(":", 1)[-1].split("-")[0]
            topic = f"if|{segment}|{bare}"
        elif depth and not is_index:
            topic = f"dp|{segment}|{str(token)[10:]}"
        elif not depth:
            topic = f"sf|{segment}|{str(token)[10:]}"
        else:
            continue  # the SDK reports that index depth is unavailable
        out[topic] = symbol
    return out


def _scaled(fields, names, precision, multiplier, indices):
    out = {}
    for i, name in enumerate(names):
        if i not in fields:
            continue
        value = fields[i]
        if i in indices:
            value = value / ((10 ** precision) * multiplier)
        out[name] = value
    return out


def parse_datafeed(data, topics, snapshots):
    """Parse one response-6 frame: [(symbol, quote), ...] and {symbol: depth}."""
    if len(data) < 10:
        return [], {}, None
    ack = None
    count = struct.unpack("!H", data[7:9])[0]
    offset = 9
    quotes, depth = [], {}
    for _ in range(count):
        if offset >= len(data):
            break
        kind = data[offset]
        offset += 1
        if kind == 83:  # snapshot
            if offset + 3 > len(data):
                break
            topic_id = struct.unpack("!H", data[offset:offset + 2])[0]
            offset += 2
            length = data[offset]
            offset += 1
            topic = data[offset:offset + length].decode("utf-8", "ignore")
            offset += length
            field_count = data[offset]
            offset += 1
            fields = {}
            for i in range(field_count):
                value = struct.unpack(">i", data[offset:offset + 4])[0]
                offset += 4
                if value != -2147483648:
                    fields[i] = value
            offset += 2
            multiplier = struct.unpack("!H", data[offset:offset + 2])[0]
            offset += 2
            precision = data[offset]
            offset += 1
            for _ in range(3):  # exchange, exchange_token, symbol
                length = data[offset]
                offset += 1 + length
            snapshots[topic_id] = dict(fields)
            snapshots[topic_id]["_topic"] = topic
            symbol = topics.get(topic, topic)
            if topic.startswith("dp|"):
                names = DEPTH_VAL
                indices = set(range(10))
                bid = [{"price": fields.get(i) / ((10 ** precision) * multiplier),
                        "size": fields.get(i + 10, 0), "orders": fields.get(i + 20, 0)}
                       for i in range(5) if i in fields]
                ask = [{"price": fields.get(i + 5) / ((10 ** precision) * multiplier),
                        "size": fields.get(i + 15, 0), "orders": fields.get(i + 25, 0)}
                       for i in range(5) if i + 5 in fields]
                depth[symbol] = {"buy": bid, "sell": ask}
            elif topic.startswith("if|"):
                names, indices = INDEX_VAL, {0, 1, 3, 4, 5}
            else:
                # Only price fields are scaled; volume, OI and quantities are already integers.
                names, indices = DATA_VAL, {0, 6, 7, 11, 13, 14, 19, 20}
            value = _scaled(fields, names, precision, multiplier, indices)
            value["type"] = topic[:2]
            value["symbol"] = symbol
            quotes.append((symbol, value))
        elif kind in (85, 76):  # full / lite update
            if offset + 3 > len(data):
                break
            topic_id = struct.unpack("!H", data[offset:offset + 2])[0]
            offset += 2
            field_count = data[offset]
            offset += 1
            fields = snapshots.get(topic_id, {}).copy()
            for i in range(field_count):
                value = struct.unpack(">i", data[offset:offset + 4])[0]
                offset += 4
                if value != -2147483648:
                    fields[i] = value
            snapshots[topic_id] = fields
            topic = snapshots.get(topic_id, {}).get("_topic")
            if not topic:
                continue  # a snapshot with the topic name must have come first
            symbol = topics.get(topic, topic)
            if topic.startswith("dp|"):
                # depth snapshots carry multiplier/precision only in the snapshot; updates are raw ints.
                continue
            names = DATA_VAL if topic.startswith("sf|") else INDEX_VAL
            indices = ({0, 6, 7, 11, 13, 14, 19, 20} if names is DATA_VAL else {0, 1, 3, 4, 5})
            value = _scaled(fields, names, 2, 1, indices)  # precision from the snapshot is not repeated
            value["type"] = topic[:2]
            value["symbol"] = symbol
            quotes.append((symbol, value))
        else:
            break
    return quotes, depth, ack


class HsmClient:
    """A minimal binary WebSocket client for one FYERS HSM channel."""

    def __init__(self, token, on_quote, on_depth=None, on_log=None, host=WS_HOST):
        self.token = token
        self.on_quote = on_quote
        self.on_depth = on_depth
        self.on_log = on_log or (lambda message: None)
        self.host = host
        self.sock = None
        self.stop = threading.Event()
        self.thread = None
        self.topics = {}  # hsm topic -> symbol
        self.symbols = {}  # symbol -> hsm topic
        self.snapshots = {}
        self.connected = threading.Event()
        self.last_tick = 0.0
        self._logged = set()

    def log(self, message):
        self.on_log(message)

    def _handshake(self):
        raw = socket.create_connection((self.host, 443), timeout=10)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (f"GET {WS_PATH} HTTP/1.1\r\nHost: {self.host}\r\n"
                   f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        sock.sendall(request.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("the socket closed during the handshake")
            response += chunk
        if b"101" not in response.split(b"\r\n", 1)[0]:
            raise OSError("the WebSocket upgrade was refused")
        self.sock = sock
        self.connected.set()

    def _send(self, payload):
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            head = bytes([0x82, 0x80 | size])
        elif size < 65536:
            head = bytes([0x82, 0xFE]) + struct.pack("!H", size)
        else:
            head = bytes([0x82, 0xFF]) + struct.pack("!Q", size)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def _read(self, size):
        out = b""
        while len(out) < size:
            chunk = self.sock.recv(size - len(out))
            if not chunk:
                raise OSError("the socket closed")
            out += chunk
        return out

    def _recv_frame(self):
        head = self._read(2)
        size = head[1] & 0x7F
        if size == 126:
            size = struct.unpack("!H", self._read(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", self._read(8))[0]
        payload = self._read(size)
        return head[0] & 0x0F, payload

    def subscribe(self, symbols, conversion, depth=False):
        """Add topics; send the frame immediately when the socket is already up."""
        topics = hsm_tokens(symbols, conversion, depth)
        for topic, symbol in topics.items():
            self.topics[topic] = symbol
            self.symbols[symbol] = topic
        if topics and self.connected.is_set():
            self._send(subscribe_frame(list(topics), access_token=self.token))
        return topics

    def start(self, symbols, conversion):
        self.stop.clear()
        self.subscribe(symbols, conversion)  # remember the topics; the frame is sent after auth
        self.thread = threading.Thread(target=self._run, daemon=True, name="FyersHsm")
        self.thread.start()

    def _run(self):
        next_ping = time.monotonic() + 10
        try:
            self._handshake()
            self._send(auth_frame(hsm_key(self.token)))
            self._send(mode_frame(full=True))
            if self.symbols:
                self._send(subscribe_frame(list(self.symbols), access_token=self.token))
            while not self.stop.is_set():
                self.sock.settimeout(1.0)
                try:
                    opcode, payload = self._recv_frame()
                except socket.timeout:
                    opcode, payload = None, None
                if opcode == 9:  # ping -> pong
                    self._send_frame_op(10, payload)
                elif opcode == 8:
                    break
                elif opcode == 2:
                    self._handle(payload)
                if time.monotonic() >= next_ping:
                    self._send(PING)
                    next_ping = time.monotonic() + 10
        except Exception as e:  # noqa: BLE001 - the run loop reports and exits; the caller can restart
            self.log(f"socket: {e}")
        finally:
            self.connected.clear()
            if self.sock:
                try:
                    self.sock.close()
                except OSError:
                    pass
                self.sock = None

    def _send_frame_op(self, opcode, payload):
        mask = os.urandom(4)
        head = bytes([0x80 | opcode, 0x80 | len(payload)])
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _handle(self, data):
        if len(data) < 3:
            return
        kind = struct.unpack("!HB", data[:3])[1]
        if kind == 6:  # datafeed
            quotes, depth, ack = parse_datafeed(data, self.topics, self.snapshots)
            if ack is not None:
                self._send(ack_frame(ack))
            if quotes or depth:
                self.last_tick = time.time()
                for symbol, value in quotes[:2]:
                    if symbol not in self._logged:
                        self._logged.add(symbol)
                        self.log(f"socket tick {symbol} ltp={value.get('ltp')}")
                for symbol in depth:
                    if f"depth:{symbol}" not in self._logged:
                        self._logged.add(f"depth:{symbol}")
                        self.log(f"socket depth {symbol}")
            for symbol, value in quotes:
                self.on_quote(symbol, value)
            if depth and self.on_depth:
                for symbol, book in depth.items():
                    self.on_depth(symbol, book)
        elif kind == 1:
            self.log("socket authenticated")
        elif kind == 4:
            self.log("socket subscribed")
        elif f"kind:{kind}" not in self._logged:
            self._logged.add(f"kind:{kind}")
            self.log(f"socket frame kind={kind} len={len(data)}")

    def close(self):
        self.stop.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
