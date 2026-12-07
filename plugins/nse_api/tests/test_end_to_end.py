"""End to end: master → search → symbolInfo → bars, with no auth and no stream."""
import json
import time
import unittest

import fake_api
import harness
import nse_api
import plugin


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.fake = fake_api.FakeAPI()
        self.source = harness.make_source(self.fake)
        self.app = harness.make_plugin(self.source)

    def tearDown(self):
        self.app.alive = False
        self.fake.close()

    def test_master_is_fetched_with_a_warmed_session(self):
        rows = self.source.instruments.ensure()
        tickers = {r["ticker"] for r in rows}
        self.assertIn("NSEAPI:RELIANCE", {f"{r['exchange']}:{r['ticker']}" for r in rows})
        self.assertIn("NSEAPI:NIFTY", {f"{r['exchange']}:{r['ticker']}" for r in rows})
        self.assertIn("/", self.fake.paths())
        self.assertIn("/v1/exchanges/allSymbols", self.fake.paths())

    def test_old_shape_cache_is_ignored(self):
        day = plugin.datetime.now(plugin.TZ_IST).strftime("%Y-%m-%d")
        cache = plugin.plugin_data_dir() / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        stale = cache / f"master-v1-{day}.json"
        stale.write_text(json.dumps([
            {"exchange": "NSE", "ticker": "RELIANCE", "token": 1, "symbol": "RELIANCE",
             "type": "stock", "tick": 0.05, "lot": 1, "name": "Stale", "description": "Stale"}
        ]), encoding="utf-8")
        rows = self.source.instruments.ensure()
        self.assertEqual(self.source.exchanges, ["NSEAPI"])
        self.assertTrue(all(r["exchange"] == "NSEAPI" for r in rows))
        self.assertTrue(any(r["ticker"] == "NIFTY" and r["type"] == "index" for r in rows))

    def test_search_and_symbol_info(self):
        found = self.app.handle("data.search", {"query": "RELIANCE"})
        self.assertTrue(any(r["ticker"] == "NSEAPI:RELIANCE" and r["type"] == "stock"
                            for r in found["symbols"]))
        index_rows = self.app.handle("data.search", {"query": "NIFTY"})["symbols"]
        self.assertTrue(any(r["ticker"] == "NSEAPI:NIFTY" and r["type"] == "index" for r in index_rows))
        self.assertTrue(any(r["ticker"].endswith("FUT") and r["type"] == "futures" for r in index_rows))
        stocks = self.app.handle("data.search", {"query": "RELIANCE", "type": "stock"})["symbols"]
        self.assertTrue(all(r["type"] == "stock" for r in stocks))
        indices = self.app.handle("data.search", {"query": "NIFTY", "type": "index"})["symbols"]
        self.assertTrue(indices)
        self.assertTrue(all(r["type"] == "index" for r in indices))
        info = self.app.handle("data.symbolInfo", {"ticker": "NSEAPI:RELIANCE"})
        self.assertEqual(info["type"], "stock")
        self.assertIn("1", info["intervals"])
        self.assertIn("1D", info["intervals"])
        self.assertIn("1W", info["intervals"])
        self.assertIn("1M", info["intervals"])
        self.assertEqual(info["currency"], "INR")
        self.assertEqual(info["session"], "0915-1530")

    def test_daily_history(self):
        now = int(time.time())
        bars = self.app.handle("data.bars", {"ticker": "NSEAPI:RELIANCE", "resolution": "1D",
                                              "from": now - 10 * 86400, "to": now})["bars"]
        self.assertEqual(len(bars), 4)
        self.assertEqual(len(bars[0]), 6)
        self.assertTrue(all(bars[i][0] < bars[i + 1][0] for i in range(3)))
        self.assertEqual(bars[0][4], 101)
        query = self.fake.history_queries()[-1]
        self.assertEqual(query["chartType"], ["D"])
        self.assertEqual(query["symbol"], ["RELIANCE-EQ"])
        self.assertTrue(query["token"][0])

    def test_weekly_and_monthly_are_served_directly(self):
        now = int(time.time())
        for resolution, chart_type in (("1W", "W"), ("1M", "M")):
            bars = self.app.handle("data.bars", {"ticker": "NSEAPI:RELIANCE", "resolution": resolution,
                                                  "from": now - 400 * 86400, "to": now})["bars"]
            self.assertEqual(len(bars), 4)
            query = self.fake.history_queries()[-1]
            self.assertEqual(query["chartType"], [chart_type])

    def test_intraday_history_uses_the_interval_and_session(self):
        now = int(time.time())
        bars = self.app.handle("data.bars", {"ticker": "NSEAPI:RELIANCE", "resolution": "5",
                                              "from": now - 3600, "to": now})["bars"]
        self.assertEqual(len(bars), 4)
        query = self.fake.history_queries()[-1]
        self.assertEqual(query["chartType"], ["I"])
        self.assertEqual(query["timeInterval"], ["300"])
        want = int(plugin.datetime(2026, 12, 4, 10, 0, tzinfo=plugin.TZ_IST).timestamp())
        self.assertEqual(bars[0][0], want)  # API sends 10:00 IST as 10:00 UTC, not 04:30 UTC

    def test_no_credentials_and_no_broker(self):
        self.assertEqual(self.source.credential_state(), "no credentials required")
        self.assertEqual(self.source.secret_values(), ())
        state = self.app.handle("broker.getState", {})
        self.assertFalse(state["connected"])
        self.assertEqual(state["capabilities"]["orderTypes"], [])
        with self.assertRaises(plugin.PluginError):
            self.app.handle("broker.place", {"ticker": "NSEAPI:RELIANCE"})
        self.assertEqual(self.source.broker_watchlists(), [])

    def test_watchlists_are_disabled(self):
        self.assertEqual(self.source.watchlists(), [])
        self.assertFalse(self.source.send_watchlists())
        self.app.push_watchlists()
        self.assertEqual(self.app.sock.payloads("data.watchlists"), [])

    def test_indicators_are_disabled(self):
        self.assertEqual(self.source.merged_scripts(), [])
        self.assertFalse(self.source.send_scripts())
        self.assertEqual(self.app.sock.payloads("data.scripts"), [])

    def test_quote_poll_emits_recent_bars_oldest_first(self):
        self.source.instruments.ensure()
        self.source.set_subscriptions(["NSEAPI:RELIANCE"])
        self.app._poll_quotes_once()
        quotes = self.app.sock.payloads("data.quote")
        self.assertEqual(len(quotes), 4)  # fake history returns 4 bars; emit one quote per bar
        times = [q["minute"][0] for q in quotes]
        self.assertEqual(times, sorted(times))  # oldest first, so the app appends gaps in order
        for q in quotes:
            self.assertEqual(q["ticker"], "NSEAPI:RELIANCE")
            self.assertIsInstance(q["price"], float)
            self.assertEqual(len(q["minute"]), 6)
            self.assertIn("prevClose", q)
        # Every quote carries the newest price/stamp, but only the newest one re-stamps the day bar.
        self.assertEqual(len({q["time"] for q in quotes}), 1)
        self.assertEqual(len({q["price"] for q in quotes}), 1)
        self.assertEqual(sum("day" in q for q in quotes), 1)
        self.assertIn("day", quotes[-1])
        self.assertEqual(len(quotes[-1]["day"]), 6)
        h = self.fake.history_queries()
        self.assertTrue(any(qs.get("chartType") == ["I"] for qs in h))
        self.assertTrue(any(qs.get("chartType") == ["D"] for qs in h))
        minute = [qs for qs in h if qs.get("chartType") == ["I"]][-1]
        frm = int(minute["fromDate"][0])
        to = int(minute["toDate"][0])
        self.assertLessEqual(to - frm, 15 * 60 + 1)  # wide enough to catch a late-published minute

    def test_poll_uses_the_app_synced_clock(self):
        self.source.instruments.ensure()
        self.source.set_subscriptions(["NSEAPI:RELIANCE"])
        self.source.set_clock({"offset": 3600000, "source": "gateway"})  # PC one hour behind
        self.app._poll_quotes_once()
        history = self.fake.history_queries()
        to = int([q for q in history if q.get("chartType") == ["I"]][-1]["toDate"][0])
        # The source adds IST_OFFSET to the window; the synced clock shifts it by one hour.
        self.assertGreaterEqual(to, int(time.time()) + 19800 + 3600 - 5)
        self.assertLessEqual(to, int(time.time()) + 19800 + 3600 + 5)

    def test_market_hours_and_minute_boundary(self):
        open_day = plugin.datetime(2026, 12, 4, 9, 16, 2, tzinfo=plugin.TZ_IST)  # Fri
        self.assertTrue(self.app._market_open_now(open_day))
        boundary = self.app._next_ist_boundary(open_day)
        self.assertEqual((boundary.hour, boundary.minute, boundary.second), (9, 16, plugin.POLL_OFFSET_SEC))
        closed = plugin.datetime(2026, 12, 4, 15, 31, 0, tzinfo=plugin.TZ_IST)
        self.assertFalse(self.app._market_open_now(closed))
        weekend = plugin.datetime(2026, 12, 5, 10, 0, 0, tzinfo=plugin.TZ_IST)  # Sat
        self.assertFalse(self.app._market_open_now(weekend))

    def test_master_parser(self):
        rows = nse_api.parse_master_csv(json.dumps(fake_api.MASTER))
        by_symbol = {r["ticker"]: r for r in rows}
        self.assertEqual(by_symbol["RELIANCE"]["exchange"], "NSEAPI")
        self.assertEqual(by_symbol["NIFTY"]["exchange"], "NSEAPI")
        self.assertEqual(by_symbol["NIFTY26DECFUT"]["type"], "futures")
        self.assertEqual(by_symbol["RELIANCE"]["api_symbol"], "RELIANCE-EQ")


    def test_history_call_budget_is_50_per_second(self):
        client = nse_api.Client()
        for _ in range(nse_api.HISTORY_CALLS_PER_SEC):
            client.take_history_token()
        started = time.monotonic()
        client.take_history_token()  # the 51st call in the same second must be paced
        self.assertGreaterEqual(time.monotonic() - started, 0.015)


if __name__ == "__main__":
    unittest.main()
