"""History windows: one honest call unless the request has to be chunked, and Kite's IST timestamps intact."""

import unittest
import urllib.parse
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

import fake_kite
import harness
import kiteenctoken
import plugin

IST = timezone(timedelta(hours=5, minutes=30))
SYMBOL = "NSE:RELIANCE"


def midnight(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=IST).timestamp())


class Intervals(unittest.TestCase):
    def setUp(self):
        self.source = harness.make_source()

    def test_resolutions_map_to_kite_tokens(self):
        self.assertEqual(self.source._interval_for("1"), "minute")
        self.assertEqual(self.source._interval_for("15"), "15minute")
        self.assertEqual(self.source._interval_for("30"), "30minute")
        self.assertEqual(self.source._interval_for("1D"), "day")
        self.assertEqual(self.source._interval_for("5S"), "5second")
        self.assertEqual(self.source._interval_for("2"), "2minute")
        self.assertEqual(self.source._interval_for("120"), "2hour")
        self.assertEqual(self.source._interval_for("180"), "3hour")

    def test_an_unserved_resolution_is_refused(self):
        with self.assertRaises(plugin.PluginError) as raised:
            self.source._interval_for("1S")
        self.assertEqual(raised.exception.code, -32602)


class Windows(unittest.TestCase):
    def setUp(self):
        self.fake = fake_kite.FakeKite()
        self.source = harness.make_source(self.fake)

    def tearDown(self):
        self.fake.close()

    def test_one_call_serves_a_window_inside_the_cap(self):
        frm, to = midnight("2026-10-01"), midnight("2026-10-06")
        bars = self.source.bars(SYMBOL, "15", frm, to, 0)

        self.assertEqual(self.fake.count("/oms/instruments/historical/738561/15minute"), 1)
        expected = self.fake.history_rows("15minute", datetime.fromtimestamp(frm, IST),
                                          datetime.fromtimestamp(to, IST))
        self.assertEqual(len(bars), len(expected))
        self.assertEqual(bars[0][0], int(datetime(2026, 10, 1, 9, 15, tzinfo=IST).timestamp()))
        self.assertEqual(bars[0][4], 105.0)
        self.assertEqual([b[0] for b in bars], sorted({b[0] for b in bars}))

    def test_only_the_newest_chunk_loads_first_and_scroll_loads_older_pages(self):
        frm, to = midnight("2026-10-01"), midnight("2026-10-05")
        with patch.dict(plugin.CHUNK_DAYS, {"minute": 2}):
            first = self.source.bars(SYMBOL, "15", frm, to, 0)
        self.assertEqual(self.fake.count("/oms/instruments/historical/738561/15minute"), 1,
                         "one Kite call on the initial load, not one per chunk")
        self.assertTrue(first)

        first_day = datetime.fromtimestamp(first[0][0], IST).date()
        older_to = int(datetime(first_day.year, first_day.month, first_day.day, tzinfo=IST).timestamp()) - 86400
        with patch.dict(plugin.CHUNK_DAYS, {"minute": 2}):
            older = self.source.bars(SYMBOL, "15", frm, older_to, 0)
        self.assertEqual(self.fake.count("/oms/instruments/historical/738561/15minute"), 2,
                         "the next page is fetched when the chart scrolls back")
        self.assertTrue(older)
        self.assertLess(older[-1][0], first[0][0])
        stamps = [b[0] for b in older + first]
        self.assertEqual(stamps, sorted(set(stamps)), "pages never repeat a bar")

    def test_day_requests_fill_the_whole_window(self):
        frm, to = midnight("2026-06-01"), midnight("2026-11-01")
        with patch.dict(plugin.CHUNK_DAYS, {"day": 100}):
            first = self.source.bars("NSE:RELIANCE", "1D", frm, to, 0)
        self.assertGreater(self.fake.count("/oms/instruments/historical/738561/day"), 1,
                           "a wide daily window is filled in several pages so 3M/12M charts have full history")
        self.assertEqual([b[0] for b in first], sorted({b[0] for b in first}))

    def test_a_day_window_uses_the_day_endpoint_at_ist_midnight(self):
        frm, to = midnight("2026-10-01"), midnight("2026-10-30")
        bars = self.source.bars(SYMBOL, "1D", frm, to, 0)

        self.assertEqual(self.fake.count("/oms/instruments/historical/738561/day"), 1)
        self.assertEqual(bars[0], [midnight("2026-10-01"), 100.0, 110.0, 90.0, 105.0, 10])

    def test_count_back_keeps_the_newest_bars(self):
        frm, to = midnight("2026-10-01"), midnight("2026-10-06")
        bars = self.source.bars(SYMBOL, "15", frm, to, 20)

        self.assertEqual(len(bars), 20)
        self.assertEqual(bars[-1][0], self.source.bars(SYMBOL, "15", frm, to, 0)[-1][0])

    def test_a_rate_limit_is_retryable_not_a_silent_empty_chart(self):
        self.fake.history_status = 429
        with self.assertRaises(plugin.PluginError) as raised:
            self.source.bars(SYMBOL, "15", midnight("2026-10-01"), midnight("2026-10-02"), 0)
        self.assertEqual(raised.exception.code, -32005)

    def test_unknown_symbol_is_final(self):
        with self.assertRaises(plugin.PluginError) as raised:
            self.source.bars("NSE:NOPE", "15", midnight("2026-10-01"), midnight("2026-10-02"), 0)
        self.assertEqual(raised.exception.code, -32004)


class Logging(unittest.TestCase):
    def test_bars_requests_and_failures_are_logged(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            app = harness.make_plugin(source)
            source.instruments.ensure()
            app.sock.lines.clear()
            app.handle("data.bars", {"ticker": "NSE:RELIANCE", "resolution": "15",
                                     "from": midnight("2026-10-01"), "to": midnight("2026-10-06"),
                                     "countBack": 20})
            self.assertTrue(any("data.bars NSE:RELIANCE 15:" in line
                                for line in app.sock.log_lines()))
            app.sock.lines.clear()
            fake.history_status = 429
            with self.assertRaises(plugin.PluginError):
                app.handle("data.bars", {"ticker": "NSE:RELIANCE", "resolution": "15",
                                         "from": midnight("2026-10-01"), "to": midnight("2026-10-06"),
                                         "countBack": 20})
            self.assertTrue(any("history NSE:RELIANCE 15:" in line
                                for line in app.sock.log_lines()))
        finally:
            fake.close()


class Events(unittest.TestCase):
    def test_data_events_answer_the_plugin_api_shape(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            app = harness.make_plugin(source)
            source.instruments.ensure()
            answer = app.handle("data.events", {"ticker": "NSE:RELIANCE"})
            events = answer["events"]
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0], {"type": "dividend", "date": "2024-08-19", "amount": 10.0})
            self.assertEqual(events[1], {"type": "split", "date": "2024-10-28", "from": 1, "to": 2})

            calls = fake.count("/oms/instruments/events/738561")
            self.assertGreater(calls, 0)
            app.handle("data.events", {"ticker": "NSE:RELIANCE"})
            self.assertEqual(fake.count("/oms/instruments/events/738561"), calls, "events are cached per day")
            bars = app.handle("data.bars", {"ticker": "NSE:RELIANCE", "resolution": "1D",
                                            "from": midnight("2024-08-01"), "to": midnight("2024-11-01"),
                                            "countBack": 5})
            self.assertNotIn("events", bars)
        finally:
            fake.close()

    def test_dividend_amounts_are_the_actual_per_share_payouts(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            raws = [
                {"action_type": "dividend", "ex_date": "2024-01-01", "meta": {"ratio_1": 100, "ratio_2": 5.5}},
                {"action_type": "dividend", "ex_date": "2025-01-01", "meta": {"ratio_1": 100, "ratio_2": 12.5}},
            ]
            source.corporate_events = lambda t: [plugin.Source._map_event(r) for r in raws]
            events = source.events_for("NSE:RELIANCE")
            self.assertEqual([e["amount"] for e in events], [5.5, 12.5])
            self.assertEqual([plugin.Source._map_event(r)["label"] for r in raws], ["5.50", "12.50"])
        finally:
            fake.close()

    def test_changed_events_notify_the_app_with_the_whole_symbol(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            app = harness.make_plugin(source)
            source.instruments.ensure()
            source.events_for("NSE:RELIANCE")
            self.assertEqual(app.sock.payloads("data.eventsChanged"), [])
            token = plugin.wire_id(source.instruments.row("NSE:RELIANCE"))
            source._events_at[token] -= 2 * plugin.nse.EVENTS_REFRESH_SEC  # due for a re-check
            fake.event_rows_changed = True
            answer = source.events_for("NSE:RELIANCE")
            self.assertEqual(len(answer), 3)
            self.assertEqual(app.sock.payloads("data.eventsChanged"),
                             [{"tickers": ["NSE:RELIANCE"]}])
        finally:
            fake.close()

    def test_open_interest_series_bars_and_quote(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            app = harness.make_plugin(source)
            source.instruments.ensure()
            frm, to = midnight("2026-10-01"), midnight("2026-10-06")
            bars = app.handle("data.bars", {"ticker": "NFO:NIFTY25NOVFUT_OI", "resolution": "1D",
                                            "from": frm, "to": to, "countBack": 5})
            self.assertTrue(bars["bars"])
            self.assertEqual(len(bars["bars"][0]), 5, "an OI bar has one repeated value")
            self.assertGreater(bars["bars"][0][1], 0)

            app.on_notification("data.subscribe", {"tickers": ["NFO:NIFTY25NOVFUT_OI"]})
            self.assertIn("NFO:NIFTY25NOVFUT_OI", source.oi_subscribed)
            packet = fake_kite.FakeWs.packet_full(779521, 250.0, oi=12345)
            tick = kiteenctoken.ZerodhaWS._parse_packet(packet, 100)
            self.assertEqual(tick["oi"], 12345)
            source.on_ticks([tick])
            oi_quotes = [q for q in app.sock.payloads("data.quote")
                         if q["ticker"] == "NFO:NIFTY25NOVFUT_OI"]
            self.assertTrue(oi_quotes)
            self.assertEqual(oi_quotes[-1]["price"], 12345)
            self.assertEqual(len(oi_quotes[-1]["minute"]), 6)
        finally:
            fake.close()

    def test_intraday_oi_uses_the_requested_timeframes_day_stats(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            app = harness.make_plugin(source)
            source.instruments.ensure()
            base = midnight("2026-10-05")  # a Monday
            minutes = [9 * 60 + 15, 9 * 60 + 20, 9 * 60 + 25, 9 * 60 + 30]
            ois = [100, 150, 120, 130]

            def rows(interval, frm, to):
                self.assertEqual(interval, "5minute")
                return [[datetime.fromtimestamp(base + m * 60, IST).strftime("%Y-%m-%dT%H:%M:%S+0530"),
                         1.0, 1.0, 1.0, 1.0, 1.0, oi] for m, oi in zip(minutes, ois)]

            fake.history_rows = rows
            answer = app.handle("data.bars", {"ticker": "NFO:NIFTY25NOVFUT_OI", "resolution": "5",
                                              "from": base, "to": base + 8 * 3600, "countBack": 10})
            bars = answer["bars"]
            self.assertEqual(len(bars), 4)
            for i, (bar, oi) in enumerate(zip(bars, ois)):
                self.assertEqual(len(bar), 6)
                self.assertEqual(bar[0], base + minutes[i] * 60)
                self.assertEqual(bar[1], 100)  # first OI of the day
                self.assertEqual(bar[2], 150)  # highest OI of the day
                self.assertEqual(bar[3], 100)  # lowest OI of the day
                self.assertEqual(bar[4], oi)   # this bar's OI
                self.assertEqual(bar[5], 130)  # last OI of the day, not a sum
        finally:
            fake.close()

    def test_daily_oi_bar_is_unchanged(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            app = harness.make_plugin(source)
            source.instruments.ensure()
            ois = [1000, 1001]

            def rows(interval, frm, to):
                self.assertEqual(interval, "day")
                return [[f"2026-10-{5 + i:02d}T00:00:00+0530", 1.0, 1.0, 1.0, 1.0, 1.0, oi]
                        for i, oi in enumerate(ois)]

            fake.history_rows = rows
            answer = app.handle("data.bars", {"ticker": "NFO:NIFTY25NOVFUT_OI", "resolution": "1D",
                                              "from": midnight("2026-10-05"),
                                              "to": midnight("2026-10-06") + 86399, "countBack": 10})
            bars = answer["bars"]
            self.assertEqual(len(bars), 2)
            for bar, oi in zip(bars, ois):
                self.assertEqual(len(bar), 5)
                self.assertEqual(bar[1:], [oi] * 4)
        finally:
            fake.close()


class FullDaily(unittest.TestCase):
    def test_a_wide_daily_request_fetches_all_pages(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            to = datetime(2026, 11, 24, tzinfo=IST)
            frm = datetime(2014, 1, 1, tzinfo=IST)
            bars = source.bars("NSE:RELIANCE", "1D", int(frm.timestamp()), int(to.timestamp()), 20000)
            self.assertGreater(fake.count("/oms/instruments/historical/738561/day"), 1)
            self.assertLess(bars[0][0], int(datetime(2015, 1, 1, tzinfo=IST).timestamp()),
                            "the answer must reach the old part of the window for 3M/12M aggregation")
            self.assertGreater(len(bars), 2500)
        finally:
            fake.close()

    def test_a_small_daily_window_stays_one_kite_call(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            to = datetime(2026, 11, 24, tzinfo=IST)
            frm = to - timedelta(days=200)
            source.bars("NSE:RELIANCE", "1D", int(frm.timestamp()), int(to.timestamp()), 401)
            self.assertEqual(fake.count("/oms/instruments/historical/738561/day"), 1)
        finally:
            fake.close()


class Seconds(unittest.TestCase):
    def test_second_bars_use_kite_history_when_it_serves_them(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            at = datetime(2026, 11, 27, 9, 15, tzinfo=IST)  # a weekday: the fake feed has no weekend bars
            frm, to = int(at.timestamp()), int(at.timestamp()) + 300
            bars = source.bars("NSE:RELIANCE", "5S", frm, to, 10)
            self.assertEqual(len(bars), 10)
            self.assertEqual(bars[1][0] - bars[0][0], 5)
            self.assertEqual(fake.count("/oms/instruments/historical/738561/5second"), 1)
        finally:
            fake.close()

    def test_two_four_and_sixty_minute_come_from_kite_directly(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            at = datetime(2026, 11, 27, 9, 15, tzinfo=IST)  # a weekday: the fake feed has no weekend bars
            frm, to = int(at.timestamp()), int(at.timestamp()) + 3600
            for resolution, token in (("2", "2minute"), ("4", "4minute"), ("60", "60minute"),
                                      ("120", "2hour"), ("180", "3hour"), ("240", "4hour")):
                bars = source.bars("NSE:RELIANCE", resolution, frm, to, 5)
                self.assertTrue(bars)
                self.assertEqual(fake.count(f"/oms/instruments/historical/738561/{token}"), 1)
        finally:
            fake.close()

    def test_request_windows_are_clamped_to_kite_limits(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            to = datetime.now(IST)
            for resolution, days in (("1", 60), ("60", 400), ("120", 400), ("5S", 2)):
                frm = int((to - timedelta(days=200)).timestamp())
                source.bars("NSE:RELIANCE", resolution, frm, int(to.timestamp()), 10)
                req = fake.sent("/oms/instruments/historical/738561/" + kiteenctoken.INTERVALS[resolution])[-1]
                asked = datetime.strptime(urllib.parse.unquote(req["query"]["from"]),
                                          "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
                self.assertLessEqual((to - asked).days, days + 1)
        finally:
            fake.close()

    def test_seconds_pages_back_past_a_weekend(self):
        fake = fake_kite.FakeKite()
        try:
            source = harness.make_source(fake)
            source.instruments.ensure()
            bar = [100, 1.0, 2.0, 0.5, 1.5, 10]
            with patch.object(source, "_history_one", side_effect=[[], [bar]]) as history:
                out = source.bars("NSE:RELIANCE", "5S", 0, 3 * 86400, 10)
            self.assertEqual(history.call_count, 2, "the newest weekend window must be retried one page older")
            self.assertEqual(out, [bar])
        finally:
            fake.close()



if __name__ == "__main__":
    unittest.main()
