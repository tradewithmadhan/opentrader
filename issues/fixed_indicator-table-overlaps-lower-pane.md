# Bug report — a script's table in the price pane overlaps the pane below (Syminfo Fields + RSI)

> **FIXED upstream** in `c682c3d7 / 432` (issue #432), adopted in this fork. Kept for reference.

<!-- Filed as https://github.com/deepentropy/opentrader/issues/432 (30/11/2026) as a bug report, using the shape of `.github/ISSUE_TEMPLATE/bug_report.yml` (label: bug — the account cannot add labels, so it is unlabeled). User explicitly approved filing. File-only marker: the published body starts after the `---` and is exactly what was filed. No screenshot image was attached (the agent capture showed the setup but not the overlap). -->

**Area:** Chart (candles, scales, scrolling, zoom) · **How often:** Every time · **Data source:** A data plugin (Zerodha (enctoken) 0.7.8)

---

### What happened

An indicator that draws a table in the price pane extends past the bottom of that pane and covers the indicator pane below it.

In the attached setup, the **Syminfo Fields** study draws a two-column, 41-row table at the top right of the price pane. With a **Relative strength index** study in the pane below, the Syminfo table overlaps the RSI pane and makes it hard to read and interact with the RSI plot.

This is the same kind of boundary problem as issue #404 (the main chart's legend and controls overlapping lower panes), but here it is a **table drawn by a script**, not the chart's own legend.

### What you expected

A table drawn by an indicator should be clipped to, or fit inside, the pane its study belongs to. It should never cover another study's pane.

Lower panes (RSI here) must remain fully visible and usable. The behaviour should stay correct when panes are added, removed or resized, and at different window sizes — in the same way the fix for #404 keeps the chart's own legend inside its pane.

### Steps to reproduce

1. In the desktop app, open `NSE:BOMDYEING` on **1 day**, candles, **ETH** session, with the Zerodha (enctoken) 0.7.8 data plugin connected (layout `s`, one chart).
2. Add the **Syminfo Fields** user script (source below): an overlay indicator whose `table.new(position.top_right, 2, 41, …)` fills two columns with the Pine v6 `syminfo.*` field names and their values. No settings changed.
3. Add **Relative strength index** (length 14, source close, MA type SMA, MA length 14). It opens in its own pane below the price pane.
4. Look at the boundary between the price pane and the RSI pane: the Syminfo table runs past the price pane's bottom edge and over the RSI pane.
5. Resize the panes or add another lower-pane study and repeat: the table follows the price pane's content rather than its bounds.

The same happens with any long table drawn by a script in a shared price pane, not only with this script.

### How often does it happen?

Every time

### Where the chart's data comes from

A data plugin — Zerodha (enctoken) 0.7.8, connected as datafeed and broker.

### Area of the app

Chart (candles, scales, scrolling, zoom) — rendering of script tables relative to chart panes.

### Diagnostic info

```markdown
### Diagnostic info

- App: OpenTrader 0.5.3 (built 28/11/2026), desktop
- System: Windows 10 Pro (kernel 19045), x86_64, Intel(R) Core(TM) i5-4590 CPU @ 3.30GHz (4 threads), 8.5 GB RAM, web view 158.0.4370.45
- Window: 1536×824 at 125% scaling (screen 1536×864), app zoom 100%, language en
- Tabs: 2 open; this tab: layout s, 1 chart
- Chart 1 (focused): NSE:BOMDYEING, 1D, candle, ETH session, plugin Zerodha (enctoken) 0.7.8, 5878 bars loaded
  - Studies: Volume; Exponential moving average [hidden]; MadhaN Pivot (Study) (daily_data=On, prices=true, fibo_t=true, p_ohlc=true, cam_2=true, cam_t_2=true, fibo_t_2=true, p_ohlc_2=true) [hidden]; Monthly Levels (Expiry H/L); Pivot points standard [hidden]; MadhaN Pivot (Study) (tf=Weekly, history=true) [hidden]; OI Chain Profile (atm_source=Day open, value=Prev day OI, max_bar_length_bars=28, bar_height_of_strike_step=18, call_put_separation_of_strike_step=28, call_green_left=#00E676, put_green_right=#00E676, atm_price_0_chart_close=0, show_current_price_line=true, positive_colour_right=#00E676, negative_colour_left=#FF4B4B, anchor_bars_past_last_bar=30, expiry_yymmm=26DEC, ce_colour_right=#00E676, pe_colour_left=#FF4B4B) [hidden]; 5s Volume Spike (volume_threshold=6500, current_day_only=false) [hidden]; Time price opportunity [hidden]; Syminfo Fields; Volume-weighted average price (showBand1=false) [hidden]; Relative strength index
- Bar Replay: off
- Plugins: Zerodha (enctoken) 0.7.8 (datafeed, broker; connected)
- Clock: 0.8 s behind the server (plugin)
- Proxy: none; app update: up-to-date
- Recent errors: none
- Taken: 30/11/2026 14:51:00
```

### App version

OpenTrader 0.5.3

### Screenshots or video

The reproduction chart was captured with the app's `screenshot` tool on 30/11/2026 (chart: `NSE:BOMDYEING`, 1D, showing the Syminfo legend in the price pane and the RSI pane below). **Attach a screenshot taken on your screen that shows the table actually overlapping the RSI pane** before filing — the agent capture shows the setup but the table is not visible in it.

### Script source (if a script is involved)

```js
/*
 * Syminfo Fields — every Pine Script v6 syminfo.* field and its value, in two bordered columns
 * at the top right of the price pane. A missing value shows "na"; a field the app does not
 * supply shows "not supplied". syminfo.expiration_date is shown as a UTC date.
 */

indicator("Syminfo Fields", { shorttitle: "Syminfo", overlay: true });

const FIELDS = [
  "tickerid", "ticker", "prefix", "main_tickerid", "root", "description", "type", "currency",
  "basecurrency", "country", "sector", "industry", "isin", "volumetype", "session", "timezone",
  "mintick", "minmove", "pricescale", "pointvalue", "mincontract", "current_contract", "expiration_date",
  "employees", "shareholders", "shares_outstanding_total", "shares_outstanding_float",
  "recommendations_buy", "recommendations_buy_strong", "recommendations_hold", "recommendations_sell",
  "recommendations_sell_strong", "recommendations_total", "recommendations_date",
  "target_price_average", "target_price_high", "target_price_low", "target_price_median",
  "target_price_estimates", "target_price_date",
];

const showValue = (field, v) => {
  if (v === null || v === undefined || (typeof v === "number" && !Number.isFinite(v))) return "na";
  if (v === "") return "(empty)";
  if (field === "expiration_date") return str.format_time(v, "yyyy-MM-dd");
  return typeof v === "number" ? str.tostring(v, "#.##########") : String(v);
};

const BORDER = "#787B86";
const t = table.new(position.top_right, 2, FIELDS.length + 1, "#131722E6", BORDER, 1, BORDER, 1);

table.cell(t, 0, 0, "field", { bgcolor: "#2A2E39", text_color: color.white, text_size: size.small });
table.cell(t, 1, 0, "value", { bgcolor: "#2A2E39", text_color: color.white, text_size: size.small });

for (let r = 0; r < FIELDS.length; r++) {
  const field = FIELDS[r];
  let value;
  try { value = showValue(field, syminfo[field]); }
  catch (_) { value = "not supplied"; }
  const bg = r % 2 === 0 ? "#1E222D" : "#131722";
  table.cell(t, 0, r + 1, field, { bgcolor: bg, text_color: color.white, text_size: size.tiny });
  table.cell(t, 1, r + 1, value, { bgcolor: bg, text_color: color.lime, text_size: size.tiny });
}

plot(close, "Close", { display: "none" });
```

### Anything else

- Issue #404 already covered the chart's own legend/controls escaping the price pane. This report is about a **script-drawn table** escaping its pane, which is a different rendering path.
- The app version is 0.5.3 (built 28/11/2026), the same release in which the #404 legend fix is present.
- No error was reported by the app for the study; the diagnostic block lists "Recent errors: none".
- **Guess (one line):** the table is sized from the pane's content or the full chart height rather than the pane's own rectangle, so it is not clipped when it is taller than the price pane.
