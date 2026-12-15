"""Realtime: a tick on Kite's binary stream reaches the app at once, with the right divisor and field order."""

import json
import time
import unittest

import fake_kite
import harness
import plugin


class Stream(unittest.TestCase):
    def setUp(self):
        self.fake = fake_kite.FakeKite()
        self.source = harness.make_source(self.fake)
        self.app = harness.make_plugin(self.source)
        self.source.instruments.ensure()  # token map in memory before the stream starts
        self.source.configure(harness.settings(self.fake))
        self.assertTrue(harness.wait_until(lambda: self.source.ws and self.source.ws.connected, 5.0))

    def tearDown(self):
        for timer in list(self.source._watch_timers.values()):
            timer.cancel()
        self.source._watch_timers.clear()
        self.source.ws_generation += 1
        if self.source.ws is not None:
            self.source.ws.stop.set()
        self.app.alive = False
        self.fake.close()

    def subscribed(self, ticker):
        self.source.set_subscriptions([ticker])
        token = self.source.instruments.row(ticker)["token"]
        self.assertTrue(harness.wait_until(
            lambda: any(a.get("a") == "subscribe" and token in (a.get("v") or [])
                        for a in self.fake.ws.actions()), 5.0))

    def test_subscribes_the_tokens_of_the_app_symbols(self):
        self.app.on_notification("data.subscribe", {"tickers": ["NSE:RELIANCE", "NSE_INDEX:NIFTY"]})
        self.assertTrue(harness.wait_until(
            lambda: any(a.get("a") == "subscribe" and set(a.get("v") or []) == {738561, 256265}
                        for a in self.fake.ws.actions()), 5.0))
        self.assertTrue(any(a.get("a") == "mode" and a.get("v", [None])[0] == "quote"
                            for a in self.fake.ws.actions()))

    def test_one_ltp_tick_is_one_quote(self):
        self.subscribed("NSE:RELIANCE")
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_ltp(738561, 2500.0)])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        quotes = self.app.sock.payloads("data.quote")
        self.assertEqual(len(quotes), 1)
        self.assertEqual(quotes[0]["price"], 2500.0)
        self.assertEqual(quotes[0]["ticker"], "NSE:RELIANCE")

    def test_perf_counters_track_ticks_quotes_and_batches(self):
        self.subscribed("NSE:RELIANCE")
        before = dict(self.source._perf)
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_ltp(738561, 2500.0)])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        self.assertGreater(self.source._perf["ticks"], before["ticks"])
        self.assertGreater(self.source._perf["quotes"], before["quotes"])
        self.assertGreaterEqual(self.source._perf["batches"], before["batches"] + 1)

    def test_quote_interval_throttles_chart_updates(self):
        self.source.quote_interval = 1000
        self.subscribed("NSE:RELIANCE")
        self.app.sock.lines.clear()
        skipped_before = self.source._perf["skipped"]
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_ltp(738561, 2500.0)])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_ltp(738561, 2501.0)])
        time.sleep(0.3)
        self.assertEqual(len(self.app.sock.payloads("data.quote")), 1,
                         "the second tick inside the interval updates the cache, not the chart")
        self.assertGreater(self.source._perf["skipped"], skipped_before)

    def test_configure_parses_the_new_settings(self):
        self.source.configure(harness.settings(self.fake, quoteIntervalMs="150",
                                              maxQuotesPerSecond="75"), ["datafeed"])
        self.assertEqual(self.source.quote_interval, 150)
        self.assertEqual(self.source.max_quotes_per_second, 75)

    def test_a_new_token_reuses_the_existing_subscriptions(self):
        # The daily enctoken update arrives as plugin.configure, without a new data.subscribe from the app.
        token = self.source.instruments.row("NSE:RELIANCE")["token"]
        self.subscribed("NSE:RELIANCE")
        before = len(self.fake.ws.actions())
        self.source.configure(harness.settings(self.fake, enctoken="daily-fresh-token"))
        self.assertEqual(self.source.enctoken, "daily-fresh-token")
        # The replaced stream must hold the ticker we already had and subscribe it on connect.
        self.assertTrue(harness.wait_until(
            lambda: self.source.ws is not None and self.source.ws.connected and token in self.source.ws.tokens,
            5.0))
        self.assertTrue(any(a.get("a") == "subscribe" and token in (a.get("v") or [])
                            for a in self.fake.ws.actions()[before:]))

    def test_global_quote_budget_caps_a_frame_and_counts_the_drops(self):
        self.source.max_quotes_per_second = 2
        self.source._quote_tokens = 2.0
        self.source._quote_refill_at = time.monotonic()
        self.source.set_subscriptions(["NSE:RELIANCE", "NSE:TCS", "NSE_INDEX:NIFTY"])
        self.app.sock.lines.clear()
        skipped = self.source._perf["budget_skipped"]
        self.fake.ws.push_ticks([
            fake_kite.FakeWs.packet_ltp(738561, 2500.0),
            fake_kite.FakeWs.packet_ltp(3045, 3000.0),
            fake_kite.FakeWs.packet_index(256265, 25000.0),
        ])
        self.assertTrue(harness.wait_until(lambda: len(self.app.sock.payloads("data.quote")) == 2, 3.0))
        self.assertEqual(len(self.app.sock.payloads("data.quote")), 2, "three ticks, two budget slots")
        self.assertGreater(self.source._perf["budget_skipped"], skipped)

    def test_quote_budget_prefers_symbols_not_sent_recently(self):
        self.source.max_quotes_per_second = 1
        self.source._quote_tokens = 1.0
        self.source._quote_refill_at = time.monotonic()
        self.source.set_subscriptions(["NSE:RELIANCE", "NSE:TCS"])
        self.source.quotes["NSE:RELIANCE"]["_last_sent"] = time.time() * 1000
        self.app.sock.lines.clear()
        self.fake.ws.push_ticks([
            fake_kite.FakeWs.packet_ltp(738561, 2500.0),
            fake_kite.FakeWs.packet_ltp(3045, 3000.0),
        ])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        self.assertEqual([q["ticker"] for q in self.app.sock.payloads("data.quote")], ["NSE:TCS"])

    def test_brief_empty_watch_keeps_full_mode_and_does_not_churn(self):
        self.app.on_notification("broker.watchQuote", {"tickers": ["NSE:RELIANCE"]})
        self.assertTrue(harness.wait_until(
            lambda: any(a.get("a") == "mode" and (a.get("v") or [None])[0] == "full"
                        for a in self.fake.ws.actions()), 3.0))
        modes = len([a for a in self.fake.ws.actions() if a.get("a") == "mode"])
        self.app.on_notification("broker.watchQuote", {"tickers": []})
        time.sleep(0.2)
        self.assertEqual(self.source.watched, {"NSE:RELIANCE"}, "an empty watch is held briefly")
        self.app.on_notification("broker.watchQuote", {"tickers": ["NSE:RELIANCE"]})
        time.sleep(plugin.WATCH_GRACE_SEC + 0.3)
        self.assertEqual(self.source.watched, {"NSE:RELIANCE"})
        self.assertEqual(len([a for a in self.fake.ws.actions() if a.get("a") == "mode"]), modes,
                         "the chart switch must not send mode frames")

    def test_first_tick_after_a_restart_keeps_day_volume_out_of_the_minute_bar(self):
        ticker = "NSE:RELIANCE"
        self.subscribed(ticker)
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_quote(738561, 2500.0, volume=50000)])
        self.assertTrue(harness.wait_until(lambda: self.source.quotes.get(ticker, {}).get("minute"), 3.0))
        q = self.source.quotes[ticker]
        self.assertEqual(q["day"][5], 50000, "the day bar keeps Kite's cumulative volume")
        self.assertEqual(q["minute"][5], 0, "the first forming minute cannot inherit the whole day")

        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_quote(738561, 2501.0, volume=50010)])
        self.assertTrue(harness.wait_until(lambda: self.source.quotes[ticker]["minute"][5] == 10, 3.0))
        self.assertEqual(self.source.quotes[ticker]["minute"][5], 10)

    def test_current_daily_bar_is_served_from_the_tick_cache(self):
        self.subscribed("NSE:RELIANCE")
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_quote(
            738561, 2500.0, open_=2490.0, high=2510.0, low=2480.0, close=2495.0, volume=5000)])
        self.assertTrue(harness.wait_until(lambda: self.source.quotes.get("NSE:RELIANCE", {}).get("day"), 3.0))
        path = "/oms/instruments/historical/738561/day"
        before = self.fake.count(path)
        now = int(time.time())
        bars = self.source.bars("NSE:RELIANCE", "1D", plugin.ist_midnight(now), now, 1)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0][1:5], [2490.0, 2510.0, 2480.0, 2500.0])
        self.assertEqual(bars[0][5], 5000)
        self.assertEqual(self.fake.count(path), before, "the newest-bar refresh makes no Kite history call")
        self.assertGreater(self.source._perf["cached_bars"], 0)
        older = now - 10 * 86400
        self.assertTrue(self.source.bars("NSE:RELIANCE", "1D", older, now, 10))
        self.assertGreater(self.fake.count(path), before, "a real history window still goes to Kite")

    def test_oi_series_current_bar_uses_the_live_oi_cache(self):
        ticker = "NFO:NIFTY25NOVFUT_OI"
        self.source.set_subscriptions([ticker])
        token = self.source.instruments.row("NFO:NIFTY25NOVFUT")["token"]
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_full(token, 250.0, oi=12345)])
        self.assertTrue(harness.wait_until(lambda: self.source.quotes.get(ticker, {}).get("day"), 3.0))
        path = f"/oms/instruments/historical/{token}/day"
        before = self.fake.count(path)
        now = int(time.time())
        bars = self.source.bars(ticker, "1D", plugin.ist_midnight(now), now, 1)
        self.assertEqual(bars[0][4], 12345)
        self.assertEqual(self.fake.count(path), before, "the OI refresh needs no second history call")

    def test_intraday_oi_forming_bar_uses_day_stats_from_the_ticks(self):
        ticker = "NFO:NIFTY25NOVFUT_OI"
        self.source.set_subscriptions([ticker])
        token = self.source.instruments.row("NFO:NIFTY25NOVFUT")["token"]
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_full(token, 250.0, oi=100),
                                 fake_kite.FakeWs.packet_full(token, 250.0, oi=150)])
        self.assertTrue(harness.wait_until(
            lambda: self.source.quotes.get(ticker, {}).get("oi_live", {}).get("5"), 3.0))
        state = self.source.quotes[ticker]["oi_live"]["5"]
        self.assertEqual(state["first"], 100)
        self.assertEqual(state["high"], 150)
        self.assertEqual(state["low"], 100)
        self.assertEqual(state["last"], 150)
        self.assertEqual(state["close"], 150)
        now = int(time.time())
        bars = self.source._live_bar(ticker, "5", 0, now + 60, 1)
        self.assertEqual(len(bars), 1)
        self.assertEqual(len(bars[0]), 6)
        self.assertEqual(bars[0][1:], [100, 150, 100, 150, 150])

    def test_customone_series_answer_has_five_values_on_the_base_grid(self):
        ticker = "NSE_INDEX:NIFTY_CUSTOMONE"
        now = int(time.time())
        bars = self.source.bars(ticker, "1D", plugin.ist_midnight(now - 10 * 86400), now, 10)
        self.assertTrue(bars)
        for bar in bars:
            self.assertEqual(len(bar), 6)
            step = float((bar[0] // 60) % 1000)
            self.assertEqual(bar[1:], [step + 10, step + 20, step + 30, step + 40, step + 50])

    def test_customone_series_quote_carries_the_five_values(self):
        ticker = "NSE_INDEX:NIFTY_CUSTOMONE"
        self.source.set_subscriptions([ticker])
        token = self.source.instruments.row("NSE_INDEX:NIFTY")["token"]
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_index(token, 25000.0)])
        self.assertTrue(harness.wait_until(lambda: self.source.quotes.get(ticker, {}).get("day"), 3.0))
        bar = self.source.quotes[ticker]["day"]
        self.assertEqual(len(bar), 6)
        self.assertEqual([b - a for a, b in zip(bar[1:5], bar[2:5])], [10.0, 10.0, 10.0])
        self.assertTrue(any(p.get("ticker") == ticker for p in self.app.sock.payloads("data.quote")))

    def test_an_empty_watch_does_clear_after_the_grace_period(self):
        self.app.on_notification("broker.watchDepth", {"tickers": ["NSE:RELIANCE"]})
        self.assertTrue(harness.wait_until(
            lambda: any(a.get("a") == "mode" and (a.get("v") or [None])[0] == "full"
                        for a in self.fake.ws.actions()), 3.0))
        self.app.on_notification("broker.watchDepth", {"tickers": []})
        self.assertTrue(harness.wait_until(lambda: self.source.watched_depth == set(),
                                           plugin.WATCH_GRACE_SEC + 2.0))

    def test_quote_packet_builds_the_forming_bars(self):
        self.subscribed("NSE:RELIANCE")
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_quote(
            738561, 2500.0, open_=2490.0, high=2510.0, low=2480.0, close=2495.0, volume=5000)])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        q = self.app.sock.payloads("data.quote")[-1]
        self.assertEqual(q["price"], 2500.0)
        self.assertEqual(q["prevClose"], 2495.0)
        self.assertEqual(q["minute"][0], int(time.time()) // 60 * 60)
        self.assertEqual(q["minute"][4], 2500.0)
        self.assertEqual(q["day"][4], 2500.0)
        self.assertEqual(q["day"][5], 5000)

    def test_index_packet_uses_its_own_field_order(self):
        self.subscribed("NSE_INDEX:NIFTY")
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_index(
            256265, 25000.0, open_=24900.0, high=25100.0, low=24800.0, close=24950.0)])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        q = self.app.sock.payloads("data.quote")[-1]
        self.assertEqual(q["price"], 25000.0)
        self.assertEqual(q["prevClose"], 24950.0)
        self.assertEqual(q["day"][2], 25100.0)
        self.assertEqual(q["day"][3], 24800.0)

    def test_cds_prices_use_the_ten_million_divisor(self):
        self.subscribed("CDS:USDINR25NOVFUT")
        self.fake.ws.push_ticks([fake_kite.FakeWs.packet_quote(
            4127297, 83.125, open_=83.0, high=83.5, low=82.9, close=83.0, divisor=10_000_000)])
        self.assertTrue(harness.wait_until(lambda: self.app.sock.payloads("data.quote"), 3.0))
        self.assertAlmostEqual(self.app.sock.payloads("data.quote")[-1]["price"], 83.125, places=3)

    def test_an_empty_subscription_unsubscribes(self):
        self.subscribed("NSE:RELIANCE")
        self.source.set_subscriptions([])
        self.assertTrue(harness.wait_until(
            lambda: any(a.get("a") == "unsubscribe" and 738561 in (a.get("v") or [])
                        for a in self.fake.ws.actions()), 3.0))

    def test_the_secret_never_reaches_the_log(self):
        self.source.log("using " + harness.KEY)
        joined = " ".join(self.app.sock.log_lines())
        self.assertNotIn(harness.KEY, joined)
        self.assertIn("…", joined)


class Logs(unittest.TestCase):
    def test_api_and_ws_log_files_are_written_with_the_token_redacted(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            harness.make_plugin(source)
            source.log("using " + harness.KEY)
            source.log("stream up", "info", "ws")
            api = (plugin.plugin_data_dir() / "zerodha-api.log").read_text(encoding="utf-8")
            ws = (plugin.plugin_data_dir() / "zerodha-ws.log").read_text(encoding="utf-8")
            self.assertIn("using …", api)
            self.assertNotIn(harness.KEY, api)
            self.assertIn("stream up", ws)
        finally:
            fake.close()


class Url(unittest.TestCase):
    def test_the_app_supplied_ws_url_gets_the_token_and_user_id(self):
        fake = fake_kite.FakeKite()
        try:
            # The broker module owns the plain Kite URL; the plugin must add auth itself.
            source = harness.make_source(fake)
            source.user_id = ""
            source.enctoken = "tok+en/token=="
            source._ws_url_override = "wss://ws.kite.trade"
            url = source.ws_url()
            self.assertTrue(url.startswith("wss://ws.kite.trade?api_key=kitefront"))
            self.assertIn("access_token=tok%2Ben%2Ftoken%3D%3D", url)  # '+' and '/' must be encoded
            self.assertIn("user_id=FAKE123", url)
            self.assertEqual(source.user_id, "FAKE123")
        finally:
            fake.close()


class Auth(unittest.TestCase):
    def test_authtoken_can_replace_enctoken_and_is_redacted(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        try:
            source.configure(harness.settings(fake, enctoken="", authtoken="alt-token"))
            self.assertEqual(source.enctoken, "alt-token")
            self.assertEqual(source.auth_field, "authtoken")
            self.assertIn("enctoken=empty", source.credential_state())
            self.assertIn("authtoken=set", source.credential_state())
            self.assertIn("alt-token", source.secret_values())
            self.assertNotIn("alt-token", source.clean("token alt-token leaked"))
        finally:
            fake.close()

    def test_a_refused_enctoken_asks_the_user_and_recovers(self):
        fake = fake_kite.FakeKite()
        fake.ws.reject = True
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        source.instruments.ensure()
        source.configure(harness.settings(fake))
        try:
            self.assertTrue(harness.wait_until(
                lambda: any(p.get("method") == "plugin.prompt" for p in app.sock.notifications()), 5.0))
            prompt = [p for p in app.sock.notifications("plugin.prompt")][0]["params"]
            self.assertEqual(prompt["input"], "password")
            notices = [n["params"] for n in app.sock.notifications("broker.notice")]
            self.assertTrue(any(n["level"] == "error" and "enctoken" in n["message"] for n in notices))
            fake.ws.reject = False
            app.on_notification("plugin.promptAnswer", {"id": prompt["id"], "value": "fresh-token"})
            self.assertEqual(source.enctoken, "fresh-token")
            self.assertTrue(harness.wait_until(lambda: source.ws and source.ws.connected, 5.0))
        finally:
            source.ws_generation += 1
            if source.ws is not None:
                source.ws.stop.set()
            app.alive = False
            fake.close()


class Api8(unittest.TestCase):
    def test_the_plugin_ships_indicators_and_a_strategy(self):
        scripts = {s["id"]: s for s in plugin.Source.plugin_scripts()}
        names = {s["name"] for s in scripts.values()}
        self.assertIn("Monthly Levels (Expiry H/L)", names)
        self.assertIn("MA Cloud", names)
        self.assertNotIn("CustomOne 5 values", names)
        self.assertIn("EMA Cross Strategy", names)
        self.assertEqual(scripts["EMA_Cross_Strategy"]["kind"], "strategy")
        self.assertTrue(all(s["kind"] == "indicator" for sid, s in scripts.items()
                            if sid != "EMA_Cross_Strategy"))

    def test_customone_is_declared_only_for_the_sample_symbols(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        try:
            source.instruments.ensure()

            def names(symbol):
                return [s["name"] if isinstance(s, dict) else s
                        for s in plugin.Source.series_for(source.instruments.row(symbol))]

            self.assertIn("CUSTOMONE", names("NSE_INDEX:NIFTY"))
            self.assertNotIn("CUSTOMONE", names("NSE:RELIANCE"))
            self.assertIn("OI", names("NFO:NIFTY25NOVFUT"))
            self.assertNotIn("CUSTOMONE", names("NFO:NIFTY25NOVFUT"))
            self.assertEqual(source._series_row("NSE_INDEX:NIFTY_CUSTOMONE")[1], "CUSTOMONE")
            self.assertIsNone(source._series_row("NFO:NIFTY25NOVFUT_CUSTOMONE"))
        finally:
            fake.close()

    def test_continuous_and_contract_share_one_quote(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            source.set_subscriptions(["NFO:NIFTY1!", "NFO:NIFTY26DECFUT"])
            source.on_ticks([{"instrument_token": 779523, "last_price": 25000.0,
                              "ohlc": {"close": 24900.0}, "volume": 100}])
            sent = {q["ticker"]: q for q in app.sock.payloads("data.quote")}
            self.assertIn("NFO:NIFTY1!", sent)
            self.assertIn("NFO:NIFTY26DECFUT", sent)
            self.assertEqual(sent["NFO:NIFTY1!"]["price"], 25000.0)
            self.assertEqual(sent["NFO:NIFTY1!"]["prevClose"], 24900.0)
        finally:
            app.alive = False
            fake.close()

    def test_nse_fno_watchlist(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            own = {w["id"]: w for w in source.broker_watchlists()}
            self.assertEqual(own["zerodha-nse-fno"]["symbols"], ["NSE:RELIANCE"])
            self.assertTrue(source.send_watchlists())
            sent = {w["id"]: w["name"] for w in app.sock.payloads("data.watchlists")[-1]["watchlists"]}
            self.assertEqual(sent["zerodha-nse-fno"], "NSE FNO")
        finally:
            app.alive = False
            fake.close()

    def test_52_week_high_becomes_a_watchlist(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            source._nse.get = lambda name, **kw: (
                json.dumps({"data": [{"symbol": "RELIANCE"}, {"symbol": "TCS"}]})
                if name == "week52_high" else "")
            self.assertTrue(source._refresh_52week_high())
            self.assertEqual(source.week52_high_symbols, ["NSE:RELIANCE", "NSE:TCS"])
            self.assertTrue(source.send_watchlists())
            sent = {w["id"]: w for w in app.sock.payloads("data.watchlists")[-1]["watchlists"]}
            self.assertEqual(sent["zerodha-52week-high"]["name"], "NSE 52 Week High")
            self.assertEqual(sent["zerodha-52week-high"]["symbols"], source.week52_high_symbols)
            self.assertFalse(source._refresh_52week_high(), "an unchanged list sends nothing")
        finally:
            app.alive = False
            fake.close()

    def test_price_band_and_gsm_watchlists(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            csv_text = (
                "Symbol,Series,Security Name,Band,Remarks\n"
                "RELIANCE,EQ,RELIANCE INDUSTRIES,20,-\n"
                "TCS,EQ,TATA CONSULTANCY SERVICES,20,-\n"
                "NEWCO,SM,NEW CO,20,-\n"
                "RELIANCE,EQ,RELIANCE INDUSTRIES,5,-\n"
                "TCS,EQ,TATA CONSULTANCY SERVICES,10,-\n"
                'NEWCO,SM,NEW CO,2,"GSM STAGE - 0"\n'
            )
            source._nse.get = lambda name, url=None, **kw: csv_text if name == "security_list" else ""
            self.assertTrue(source._refresh_security_lists())
            self.assertEqual(source.band_2_symbols, ["NSE:NEWCO"])
            self.assertEqual(source.band_5_symbols, ["NSE:RELIANCE"])
            self.assertEqual(source.band_10_symbols, ["NSE:TCS"])
            self.assertEqual(source.band_20_eq1, ["NSE:RELIANCE"])
            self.assertEqual(source.band_20_eq2, ["NSE:TCS"])
            self.assertEqual(source.band_20_sm, ["NSE:NEWCO"])
            self.assertEqual(source.gsm_sections,
                             [{"name": "GSM STAGE - 0", "symbols": ["NSE:NEWCO"]}])
            self.assertFalse(source._refresh_security_lists(), "one file per IST day")
            self.assertTrue(source.send_watchlists())
            sent = {w["id"]: w["name"] for w in app.sock.payloads("data.watchlists")[-1]["watchlists"]}
            self.assertEqual(sent["zerodha-band-2"], "NSE 2% Price band")
            self.assertEqual(sent["zerodha-band-20-eq-1"], "NSE 20% Price band EQ (1/2)")
            self.assertEqual(sent["zerodha-band-20-eq-2"], "NSE 20% Price band EQ (2/2)")
            self.assertEqual(sent["zerodha-band-20-sm"], "NSE 20% Price band SM")
            self.assertEqual(sent["zerodha-gsm-stage"], "NSE GSM STAGE")
        finally:
            app.alive = False
            fake.close()

    def test_four_dynamic_watchlists(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()

            def answer(name, url=None, **kw):
                if name == "volume_gainers":
                    return json.dumps({"data": [{"symbol": "RELIANCE"}, {"symbol": "TCS"}]})
                return ""

            source._nse.get = answer
            self.assertTrue(source._refresh_volume_gainers())
            self.assertEqual(source.volume_gainers_symbols, ["NSE:RELIANCE", "NSE:TCS"])

            day = plugin.datetime.now(plugin.TZ_IST).strftime("%Y-%m-%d")
            cache = plugin.plugin_data_dir() / "cache"
            cache.mkdir(parents=True, exist_ok=True)
            now = time.time()
            with open(cache / f"nse-listings-{day}.json", "w", encoding="utf-8") as handle:
                json.dump({"RELIANCE": {"date": now - 10 * 86400},
                           "TCS": {"date": now - 100 * 86400}}, handle)
            self.assertTrue(source._refresh_newly_listed())
            sections = {s["name"]: s["symbols"] for s in source.newly_listed_sections}
            self.assertEqual(sections["Last 90 days"], ["NSE:RELIANCE"])
            self.assertEqual(sections["Last 180 days"], ["NSE:RELIANCE", "NSE:TCS"])

            source.holdings = [{"symbol": "NSE:RELIANCE"}]
            source.nse_upcoming_sections = [{"name": "Dividend", "symbols": ["NSE:RELIANCE"]}]
            sections = {w["id"]: w["sections"] for w in source.broker_watchlists()}
            self.assertEqual(sections["zerodha-holdings-events"],
                             [{"name": "Dividend", "symbols": ["NSE:RELIANCE"]}])

            self.assertTrue(source.send_watchlists())
            sent = {w["id"]: w["name"] for w in app.sock.payloads("data.watchlists")[-1]["watchlists"]}
            self.assertEqual(sent["zerodha-volume-gainers"], "NSE Volume Gainers")
            self.assertEqual(sent["zerodha-newly-listed"], "NSE Newly Listed")
            self.assertEqual(sent["zerodha-holdings-events"], "My Holdings — Upcoming Events")
            self.assertNotIn("zerodha-corporate-announcements", sent)
        finally:
            app.alive = False
            fake.close()

    def test_nse_event_calendars_become_watchlists(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()

            def answer(name, url=None, **kw):
                url = url or ""
                sme = "index=sme" in url
                if name == "event_calendar":
                    return json.dumps([{"bm_symbol": "NEWCO", "bm_purpose": "Board Meeting"}] if sme
                                      else [{"symbol": "RELIANCE", "purpose": "Dividend"},
                                            {"symbol": "TCS", "purpose": "Fund Raising"}])
                if name == "board_meetings":
                    return json.dumps([{"bm_symbol": "TCS", "bm_purpose": "Board Meeting"}] if sme
                                      else [{"symbol": "RELIANCE", "purpose": "Board Meeting"}])
                return ""

            source._nse.get = answer
            self.assertTrue(source._refresh_nse_calendars())
            expected = [
                {"name": "Board Meeting", "symbols": ["NSE:NEWCO"]},
                {"name": "Board Meeting/Dividend", "symbols": ["NSE:RELIANCE"]},
                {"name": "Board Meeting/Fund Raising", "symbols": ["NSE:TCS"]},
            ]
            self.assertEqual(source.nse_upcoming_sections, expected)
            self.assertEqual(source.nse_today_sections, expected)
            self.assertTrue(source.send_watchlists())
            sent = {w["id"]: w for w in app.sock.payloads("data.watchlists")[-1]["watchlists"]}
            self.assertEqual(sent["zerodha-nse-upcoming"]["name"], "NSE Forthcomming Announcements")
            self.assertEqual(sent["zerodha-nse-upcoming"]["sections"], expected)
            self.assertEqual(sent["zerodha-nse-today-events"]["name"], "NSE Today Events")
            self.assertEqual(sent["zerodha-nse-today-events"]["sections"], expected)
            self.assertNotIn("zerodha-corporate-announcements", sent)
        finally:
            app.alive = False
            fake.close()

    def test_token_refresh_reissues_symbol_info(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            source._load_listings = lambda: None
            source.awaiting_token = True
            source.prompt_id = "prompt-1"
            source._start_ws = lambda gen: None
            source.on_prompt_answer("prompt-1", "fresh-token")
            self.assertTrue(harness.wait_until(
                lambda: bool(app.sock.payloads("data.symbolInfoChanged")), 3.0))
            self.assertIn({}, app.sock.payloads("data.symbolInfoChanged"))
        finally:
            app.alive = False
            fake.close()

    def test_server_clock_offset_and_server_time(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.set_clock({"offset": 5000, "source": "gateway"})
            before = time.time()
            q = source._quote_of("NSE:RELIANCE", {"price": 100})
            after = time.time()
            self.assertGreaterEqual(q["time"], before + 4.5)
            self.assertLessEqual(q["time"], after + 5.5)
            source.note_server_time(1795783190223)
            self.assertIn({"time": 1795783190223}, app.sock.payloads("data.serverTime"))
        finally:
            app.alive = False
            fake.close()

    def test_quote_carries_bid_ask_and_sizes(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            source.set_subscriptions(["NSE:RELIANCE"])
            token = source.instruments.row("NSE:RELIANCE")["token"]
            depth = {"buy": [{"price": 99.9, "quantity": 5}], "sell": [{"price": 100.1, "quantity": 7}]}
            source.on_ticks([{"instrument_token": token, "last_price": 100, "volume": 10,
                              "ohlc": {"close": 99}, "depth": depth}])
            q = app.sock.payloads("data.quote")[-1]
            self.assertEqual(q["bid"], 99.9)
            self.assertEqual(q["ask"], 100.1)
            self.assertEqual(q["bidSize"], 5)
            self.assertEqual(q["askSize"], 7)
        finally:
            app.alive = False
            fake.close()

    def test_three_index_watchlists_replace_the_sample_list(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        try:
            source.instruments.ensure()
            lists = {w["id"]: w for w in source.watchlists()}
            self.assertNotIn("Indices (sample)", {w["name"] for w in lists.values()})
            both = lists["zerodha-indices"]
            self.assertEqual(both["name"], "Indices")
            sections = {s["name"]: s["symbols"] for s in both["sections"]}
            self.assertIn("NSE_INDEX:NIFTY", sections["NSE Index"])
            self.assertIn("BSE_INDEX:SENSEX", sections["BSE Index"])
            self.assertEqual(lists["zerodha-nse-indices"]["name"], "NSE Indices")
            self.assertEqual(lists["zerodha-nse-indices"]["sections"][0]["name"], "NSE Index")
            self.assertEqual(lists["zerodha-bse-indices"]["name"], "BSE Indices")
            self.assertEqual(lists["zerodha-bse-indices"]["sections"][0]["name"], "BSE Index")
        finally:
            fake.close()

    def test_nse_requests_have_their_own_log_file(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        try:
            self.assertEqual(source._log_path("nse").name, "zerodha-nse.log")
            self.assertTrue(source._log_enabled("nse"))
            source.log("probe", category="nse")
            self.assertTrue(source._log_path("nse").exists())
        finally:
            fake.close()

    def test_price_band_hitters_become_a_watchlist(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()  # validation needs the instrument master
            payload = json.dumps({
                "upper": {"AllSec": {"data": [{"symbol": "RELIANCE"}, {"symbol": "TCS"}]}},
                "lower": {"AllSec": {"data": [{"symbol": "INFY"}]}},
            })
            source._nse.get = lambda name, **kw: payload
            self.assertTrue(source._refresh_price_band())
            # INFY is not an NSE row in the fake master, so it is dropped.
            self.assertEqual(source.price_band_symbols, ["NSE:RELIANCE", "NSE:TCS"])
            self.assertTrue(source.send_watchlists())
            sent = {w["id"]: w for w in app.sock.payloads("data.watchlists")[-1]["watchlists"]}
            self.assertEqual(sent["zerodha-price-band-hitters"]["name"], "NSE Price Band Hitters")
            self.assertEqual(sent["zerodha-price-band-hitters"]["symbols"], source.price_band_symbols)
            logs = [t["message"] for t in app.sock.payloads("log")]
            self.assertTrue(any("Price Band Hitters" in m and "CHANGED" in m for m in logs))
            self.assertFalse(source._refresh_price_band(), "an unchanged list sends nothing")
            source._nse.get = lambda name, **kw: ""
            self.assertFalse(source._refresh_price_band())
            self.assertTrue(any("Price Band Hitters: check FAILED" in m for m in
                                [t["message"] for t in app.sock.payloads("log")]))
        finally:
            app.alive = False
            fake.close()

    def test_price_band_symbols_resolve_to_kite_tickers_with_series_suffix(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        try:
            source.instruments.ensure()
            source.instruments.rows.append({"exchange": "NSE", "ticker": "STLTECH-BE", "token": 9999,
                                            "symbol": "STLTECH", "type": "stock"})
            payload = json.dumps({"upper": {"AllSec": {"data": [
                {"symbol": "STLTECH"}, {"symbol": "NOPE"},
            ]}}})
            source._nse.get = lambda name, **kw: payload
            self.assertTrue(source._refresh_price_band())
            self.assertEqual(source.price_band_symbols, ["NSE:STLTECH"])
        finally:
            fake.close()

    def test_remote_poll_runs_only_while_a_url_is_configured(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            # No remote URL: no poll thread at all.
            source.configure(harness.settings(fake))
            self.assertIsNone(source._script_poll_thread)
            # With a URL: the thread starts.
            source.configure(harness.settings(fake, pluginDataUrl="http://example.test/plugin-indicators"))
            thread = source._script_poll_thread
            stop_event = source._script_stop
            self.assertIsNotNone(thread)
            # Clearing the URL stops the thread.
            source.configure(harness.settings(fake))
            self.assertTrue(stop_event.is_set())
            self.assertIsNone(source._script_poll_thread)
        finally:
            source._script_stop.set()
            source._price_band_stop.set()
            app.alive = False
            fake.close()

    def test_remote_manifest_overrides_local_and_only_notifies_on_change(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.plugin_data_url = "http://example.test/plugin-indicators"
            manifest = {"schema": 1, "scripts": [
                {"id": "MA_Cloud", "name": "Remote MA Cloud", "kind": "indicator", "source": 'indicator("Remote")'},
                {"id": "new_study", "name": "New Study", "kind": "indicator", "source": 'indicator("New")'},
                {"id": "bad id", "name": "bad", "source": "x"},
            ]}
            source._external_json = lambda url, timeout=5: manifest
            source._remote_scripts = source._fetch_remote_scripts()
            self.assertNotIn("bad id", source._remote_scripts)
            merged = {s["id"]: s for s in source.merged_scripts()}
            self.assertEqual(merged["MA_Cloud"]["name"], "Remote MA Cloud")

            self.assertTrue(source.send_scripts())
            self.assertEqual(len(app.sock.payloads("data.scripts")), 1)
            self.assertIn("new_study", merged)
            self.assertEqual(self_payloads(app, "plugin.toast"), [], "indicator sends stay silent")
            self.assertFalse(source.send_scripts(), "an unchanged set is not sent again")
            self.assertEqual(len(app.sock.payloads("data.scripts")), 1)
        finally:
            app.alive = False
            fake.close()

    def test_one_folder_url_finds_both_manifests(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.plugin_data_url = "https://example.test/plugin-indicators?ref=main"
            self.assertEqual(source._data_url(), "https://example.test/plugin-indicators/?ref=main")
            seen = []

            def fake_manifest(url, timeout=5):
                seen.append(url)
                if url.endswith("/watchlists.json?ref=main"):
                    return {"watchlists": [
                        {"id": "remote-list", "name": "Remote list", "symbols": ["NSE:TCS"], "sections": []},
                        {"id": "", "name": "bad", "symbols": []}]}
                return {"scripts": [{"id": "remote_script", "name": "Remote", "kind": "indicator", "source": "x"}]}

            source._external_json = fake_manifest
            source._remote_scripts = source._fetch_remote_scripts()
            source._remote_watchlists = source._fetch_remote_watchlists()
            self.assertEqual(len(seen), 2)
            self.assertIn("remote_script", source._remote_scripts)
            self.assertIn("remote-list", source._remote_watchlists)
            self.assertNotIn("", source._remote_watchlists)

            self.assertTrue(source.send_watchlists())
            lists = app.sock.payloads("data.watchlists")[-1]["watchlists"]
            self.assertIn("remote-list", [w["id"] for w in lists])
            self.assertEqual(self_payloads(app, "plugin.toast"), [], "watchlist sends stay silent")
            self.assertFalse(source.send_watchlists(), "unchanged watchlists send nothing")
        finally:
            app.alive = False
            fake.close()

    def test_pasted_enctoken_quotes_are_trimmed(self):
        token = "R17APWJPCxBw0MWt1bQ3OHUKzbXGVVs4ICiECpayoFYRQ=="
        self.assertEqual(plugin.Source.clean_credential(f'"{token}"'), token)
        self.assertEqual(plugin.Source.clean_credential(f" '{token}' "), token)
        self.assertEqual(plugin.Source.clean_credential(token), token)

    def test_holdings_are_offered_as_a_plugin_watchlist(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.instruments.ensure()
            source.holdings = [{"id": "NSE:RAILTEL", "symbol": "NSE:RAILTEL", "qty": 1}]
            lists = {w["id"]: w for w in source.watchlists()}
            self.assertIn("zerodha-holdings", lists)
            self.assertEqual(lists["zerodha-holdings"]["name"], "Holdings (Zerodha)")
            self.assertEqual(lists["zerodha-holdings"]["symbols"], ["NSE:RAILTEL"])
            self.assertTrue(source.send_watchlists())
            sent = app.sock.payloads("data.watchlists")[-1]["watchlists"]
            self.assertIn("zerodha-holdings", [w["id"] for w in sent])
            self.assertEqual(self_payloads(app, "plugin.toast"), [], "watchlist sends stay silent")
        finally:
            app.alive = False
            fake.close()

    def test_toast_and_symbol_info_changed_are_sent_to_the_app(self):
        fake = fake_kite.FakeKite()
        source = harness.make_source(fake)
        app = harness.make_plugin(source)
        try:
            source.toast("warn", "sample warning", True)
            source.plugin.notify("data.symbolInfoChanged", {})
            toasts = self_payloads(app, "plugin.toast")
            self.assertEqual(toasts, [{"level": "warn", "message": "sample warning", "sound": True,
                                       "position": "top-right"}])
            self.assertEqual(self_payloads(app, "data.symbolInfoChanged"), [{}])
        finally:
            app.alive = False
            fake.close()

    def test_toast_position_setting(self):
        fake = fake_kite.FakeKite()
        settings = harness.settings(fake, toastPosition="bottom-center")
        source = harness.make_source(fake, toastPosition="bottom-center")
        app = harness.make_plugin(source)
        try:
            source.configure(settings)
            source.toast("info", "where")
            payload = self_payloads(app, "plugin.toast")[-1]
            self.assertEqual(payload["position"], "bottom-center")
        finally:
            app.alive = False
            fake.close()


def self_payloads(app, method):
    return [m.get("params") for m in app.sock.notifications(method)]


if __name__ == "__main__":
    unittest.main()
