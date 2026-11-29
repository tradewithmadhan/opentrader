"""The FYERS plugin against the fake deployment: data, trading and browser login."""
import base64
import json
import os
import unittest
import urllib.parse
import webbrowser
from unittest.mock import Mock, patch

import fake_fyers
import harness
import plugin


class Connection(unittest.TestCase):
    def test_the_app_environment_is_host_port_plus_separate_id_and_token(self):
        env = {"OPENTRADER_PLUGIN_ADDR": "127.0.0.1:9123",
               "OPENTRADER_PLUGIN_ID": "fyers", "OPENTRADER_PLUGIN_TOKEN": "secret-token"}
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual(plugin.connection(), ("127.0.0.1", 9123, "fyers", "secret-token"))


class Data(unittest.TestCase):
    def setUp(self):
        self.fake = fake_fyers.Fake()
        harness.point_at(self.fake)
        self.source = harness.make_source(self.fake)
        self.app = harness.make_plugin(self.source)

    def tearDown(self):
        self.app.alive = False
        self.fake.close()

    def test_master_search_and_symbol_info(self):
        self.source.instruments.rows_for("NSE_CM")
        hits = self.source.search("SBIN")
        self.assertIn("NSE:SBIN-EQ", [h["ticker"] for h in hits])
        info = self.source.symbol_info("NSE:SBIN-EQ")
        self.assertEqual(info["type"], "stock")
        self.assertEqual(info["pricescale"], 20)
        self.assertEqual(info["country"], "IN")
        self.assertEqual(info["isin"], "INE000000001")
        self.assertIn("1D", info["intervals"])  # the app's day timeframe; "D" would not appear
        self.assertNotIn("D", info["intervals"])
        self.assertEqual(self.fake.count("/sym_details/NSE_CM"), 1)

    def test_history_asks_for_the_whole_symbol(self):
        self.source.bars("NSE:SBIN-EQ", "1", 1700000000, 1700000100, 10)
        call = next(p for _, p in self.fake.calls if p.startswith("/data/history"))
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(call).query)
        self.assertEqual(params["symbol"], ["NSE:SBIN-EQ"])

    def test_daily_bars_are_stamped_at_ist_midnight(self):
        bars = self.source.bars("NSE:SBIN-EQ", "1D", 1700000000, 1700000100, 10)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0][0], plugin.ist_midnight(1700000000))

    def test_seconds_history_uses_short_chunks(self):
        end = 1700000000 + 100 * 86400
        self.source.bars("NSE:SBIN-EQ", "5S", 1700000000, end, 200)
        call = next(p for _, p in self.fake.calls if p.startswith("/data/history"))
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(call).query)
        self.assertEqual(params["resolution"], ["5S"])
        self.assertLessEqual(int(params["range_to"][0]) - int(params["range_from"][0]), 29 * 86400)

    def test_a_zero_history_row_is_not_a_bar(self):
        bars = self.source.bars("NSE:SBIN-EQ", "1", 1700000000, 1700000100, 10)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0][1:5], [100, 102, 99, 101])

    def test_quotes_poll_builds_forming_bars(self):
        self.source.subscribed = {"NSE:RELIANCE-EQ"}
        self.source.poll_quotes(self.source.subscribed)
        call = next(p for _, p in self.fake.calls if p.startswith("/data/quotes"))
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(call).query)
        self.assertEqual(params["symbols"], ["NSE:RELIANCE-EQ"])
        self.assertEqual(self.source.quote("NSE:RELIANCE-EQ")["price"], 101.5)
        q = self.source.quote("NSE:RELIANCE-EQ")
        self.assertEqual(q["price"], 101.5)
        self.assertEqual(q["bid"], 101.4)
        self.assertEqual(q["minute"][1], 101.5)
        self.assertEqual(q["day"][3], 99)

    def test_start_ws_includes_subscribed_and_watched_symbols(self):
        self.source.subscribed = {"NSE:SBIN-EQ"}
        self.source.watched = {"NSE:RELIANCE-EQ"}
        with patch.object(plugin.fyers_ws, "HsmClient") as client, \
                patch.object(self.source, "_ws_conversion", return_value={}):
            self.source.start_ws()
        symbols = client.return_value.start.call_args[0][0]
        self.assertEqual(symbols, {"NSE:SBIN-EQ", "NSE:RELIANCE-EQ"})

    def test_a_network_failure_is_transient(self):
        plugin.REST_HOST = "http://127.0.0.1:1"
        with self.assertRaises(plugin.PluginError) as raised:
            self.source.api("GET", "/api/v3/funds")
        self.assertEqual(raised.exception.code, plugin.BUSY)


class Broker(unittest.TestCase):
    def setUp(self):
        self.fake = fake_fyers.Fake()
        harness.point_at(self.fake)
        self.source = harness.make_source(self.fake)
        self.app = harness.make_plugin(self.source)

    def tearDown(self):
        self.app.alive = False
        self.fake.close()

    def test_state_is_safe_before_the_first_books_refresh(self):
        self.source.rest_ok = False
        state = self.app.handle("broker.getState", {})
        self.assertFalse(state["connected"])
        self.assertEqual(state["account"]["balance"], 0.0)
        self.assertEqual(state["positions"], [])

    def test_broker_state_reads_funds_positions_and_orders(self):
        self.source.refresh_books()
        state = self.app.handle("broker.getState", {})
        self.assertTrue(state["connected"])
        self.assertEqual(state["account"]["balance"], 80000.0)
        self.assertEqual(state["account"]["marginUsed"], 20000.0)
        self.assertEqual(state["positions"][0]["ticker"], "NSE:SBIN-EQ")
        self.assertEqual(state["orders"][0]["status"], "working")

    def test_place_and_cancel(self):
        oid, events = self.source.place({"ticker": "NSE:SBIN-EQ", "side": "buy", "type": "market",
                                         "qty": 1, "fields": {"product": "MIS"}})
        self.assertEqual(oid, "NEW1")
        self.assertEqual(events[0]["kind"], "placed")
        events = self.source.cancel("O1")
        self.assertEqual(events[0]["kind"], "cancelled")
        self.assertEqual(self.fake.count("/api/v3/orders/sync"), 2)


class Expiry(unittest.TestCase):
    def test_expired_token_starts_a_new_browser_login(self):
        fake = fake_fyers.Fake()
        harness.point_at(fake)
        source = harness.make_source(fake)
        payload = base64.urlsafe_b64encode(json.dumps(
            {"hsm_key": "old", "exp": 1}).encode()).decode().rstrip("=")
        source.token = f"header.{payload}.signature"
        try:
            with patch.object(source, "start_login") as login, \
                    patch.object(plugin.fyers_ws, "HsmClient") as client:
                source.start_ws()
            login.assert_called_once()
            client.assert_not_called()
            self.assertIsNone(source.token)
        finally:
            fake.close()

    def test_forgetting_the_token_closes_the_socket(self):
        source = harness.make_source()
        old = Mock()
        source.ws = old
        with patch.object(source, "start_login"):
            source.forget_token()
        old.close.assert_called_once()
        self.assertIsNone(source.ws)


class Login(unittest.TestCase):
    def test_loopback_oauth_flow(self):
        fake = fake_fyers.Fake()
        harness.point_at(fake)
        port = harness.free_port()
        source = harness.make_source(fake, redirectUri=f"http://127.0.0.1:{port}/callback")
        source.token = None
        app = harness.make_plugin(source)
        try:
            def browser(url):
                # A real browser is a separate process: do the redirect in a thread so the plugin's
                # login thread can keep serving the loopback listener.
                import http.client
                import threading as th
                import urllib.parse as up

                def visit():
                    parts = up.urlsplit(url)
                    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
                    conn.request("GET", parts.path + "?" + parts.query)
                    response = conn.getresponse()
                    location = response.getheader("Location")
                    response.read()
                    conn.close()
                    if location:
                        target = up.urlsplit(location)
                        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=5)
                        conn.request("GET", target.path + "?" + target.query)
                        conn.getresponse().read()
                        conn.close()

                th.Thread(target=visit, daemon=True).start()

            with patch.object(source, "start_ws"), patch.object(webbrowser, "open", side_effect=browser):
                source.start_login()
                self.assertTrue(harness.wait_until(lambda: bool(source.token), 10.0))
            prompts = app.sock.payloads("plugin.prompt")
            self.assertEqual(len(prompts), 1)
            self.assertTrue(harness.wait_until(lambda: app.sock.payloads("plugin.promptDone"), 5.0))
            self.assertEqual(app.sock.payloads("plugin.promptDone"), [{"id": "fyers-login"}])
            self.assertEqual(json.loads(source.token_path().read_text())["access_token"], fake.token)
        finally:
            app.alive = False
            fake.close()


if __name__ == "__main__":
    unittest.main()
