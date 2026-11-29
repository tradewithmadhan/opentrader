"""The binary HSM frames: builders and the snapshot parser, without a live socket."""
import base64
import json
import struct
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fyers_ws  # noqa: E402


def token():
    payload = base64.urlsafe_b64encode(json.dumps(
        {"hsm_key": "hsm-123", "exp": int(time.time()) + 3600}).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


class Frames(unittest.TestCase):
    def test_hsm_key_from_the_token(self):
        self.assertEqual(fyers_ws.hsm_key(token()), "hsm-123")

    def test_auth_frame_has_the_four_fields(self):
        frame = fyers_ws.auth_frame("hsm-123")
        self.assertEqual(struct.unpack("!H", frame[:2])[0], len(frame) - 2)
        body = frame[2:]
        self.assertEqual((body[0], body[1]), (1, 4))
        self.assertIn(b"hsm-123", body)
        self.assertIn(b"P", body)

    def test_subscribe_frame_namesThe_topics(self):
        frame = fyers_ws.subscribe_frame(["sf|nse_cm|11536"])
        body = frame[2:]
        self.assertEqual((body[0], body[1]), (4, 2))
        self.assertIn(b"sf|nse_cm|11536", body)

    def test_symbol_conversion_uses_the_exchange_segment_and_token_tail(self):
        topics = fyers_ws.hsm_tokens(["NSE:SBIN-EQ"], {"NSE:SBIN-EQ": "101025112511536"})
        self.assertEqual(topics, {"sf|nse_cm|11536": "NSE:SBIN-EQ"})
        index = fyers_ws.hsm_tokens(["NSE:NIFTY50-INDEX"], {"NSE:NIFTY50-INDEX": "1010111234"})
        self.assertIn("if|nse_cm|", next(iter(index)))


class Parser(unittest.TestCase):
    def test_snapshot_scales_prices_but_not_volume(self):
        topic = "sf|nse_cm|11536"
        frame = struct.pack("!HBIH", 0, 6, 0, 1)  # length, response 6, message 0, 1 scrip
        frame += bytes([83])
        frame += struct.pack("!H", 1) + bytes([len(topic)]) + topic.encode()
        frame += bytes([2])  # two fields: ltp and volume
        frame += struct.pack(">i", 10150) + struct.pack(">i", 500)
        frame += bytes([0, 0]) + struct.pack("!H", 1) + bytes([2])  # multiplier 1, precision 2
        for text in ("NSE", "11536", "SBIN-EQ"):
            frame += bytes([len(text)]) + text.encode()
        quotes, depth, _ = fyers_ws.parse_datafeed(frame, {topic: "NSE:SBIN-EQ"}, {})
        self.assertEqual(len(quotes), 1)
        symbol, value = quotes[0]
        self.assertEqual(symbol, "NSE:SBIN-EQ")
        self.assertEqual(value["ltp"], 101.5)
        self.assertEqual(value["vol_traded_today"], 500)


if __name__ == "__main__":
    unittest.main()
