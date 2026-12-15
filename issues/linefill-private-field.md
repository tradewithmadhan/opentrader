> **UPSTREAM STATUS:** FIXED upstream — `linefill.new()` in the release build was fixed in `bc6bfa80` (oakscriptJS 0.26.3, issue #449), synced into this fork as `2375ba6`. No issue was filed from this draft.

﻿## Summary

`linefill.new(line1, line2, color)` compiles but fails at runtime in the app with `Cannot write to private field`. A small case (2 lines + 1 fill) can run, but the same call fails when many drawing objects exist, and it also fails when the color is `color.new(color.white, 85)`.

## Steps to reproduce

1. Open a chart: `NSE_INDEX:NIFTY`, interval `5`, chart type candle (ETH session).
2. Add the script below as an OakScript indicator (`Linefill Many`) with default settings (no input changes).
3. Observe: the study is added but reports runtime error `Cannot write to private field` (`add_script_to_chart` returned `runError: "Cannot write to private field"`).

Minimal repro script (fails in app when many drawings exist):

```js
indicator("Linefill Many", { overlay: true, max_lines_count: 500, max_labels_count: 500 });
eachBar((c) => {
  if (c.i !== c.n - 1) return;
  const s = c.time * 1000;
  const e = s + 3600 * 1000;
  let first = null, second = null;
  for (let i = 0; i < 30; i++) {
    const l1 = line.new(s, c.close + i, e, c.close + i, "bar_time", "none", "#FFD700", "solid", 1);
    const l2 = line.new(s, c.close - i, e, c.close - i, "bar_time", "none", "#FFD700", "solid", 1);
    if (i === 1) { first = l1; }
    if (i === 2) { second = l1; }
  }
  linefill.new(first, second, "#FFFFFF26");
});
```

Also observed (same runtime error / same symptom):
- A 2-line + 1-fill case with color `"#2962FF55"` ran (no error).
- The same 2-line + 1-fill case with `linefill.new(l1, l2, color.new(color.white, 85))` failed with `Cannot write to private field`.
- Running the "many drawings + linefill" script locally with oakscriptjs 0.23.0 (node, synthetic bars) produced no error (the small case returned 1 linefill, 2 lines).

## Expected

`linefill.new()` fills the area between the two lines (Pine-style line fill), as the OakScript API documents.

## Actual

Runtime error: `Cannot write to private field` (study shows the error; no line fill drawn).

## Diagnostics

### Diagnostic info

- App: OpenTrader 0.5.9 (built 07/12/2026), desktop
- System: Windows 10 Pro (kernel 19045), x86_64, Intel(R) Core(TM) i5-4590 CPU @ 3.30GHz (4 threads), 8.5 GB RAM, web view 158.0.4370.61
- Window: 1536×824 at 125% scaling (screen 1536×864), app zoom 100%, language en
- Tabs: 3 open; this tab: layout s, 1 chart
- Chart 1 (focused): NSE_INDEX:NIFTY, 5, candle, ETH session, plugin Zerodha (enctoken) 0.9.0, 745 bars loaded
  - Studies: Volume; Exponential moving average [hidden]; Syminfo Fields [hidden]; Pivot points std_custom [hidden]; MadhaN Pivot (Study) (p_ohlc=true, transparency=50) [hidden]; Time price opportunity [hidden]; 5s Volume Spike (symbol=NFO:NIFTY1!, current_day_only=false, show_volume_in_lots=false) [hidden]; AreaTarget [hidden]; PK_Indices_Levels_Open (show_1_041_lines=false, show_1_041_labels=false, show_1_11_lines=false, show_1_11_labels=false, show_1_23_lines=false, show_1_23_labels=false, show_1_5_lines=false, show_1_5_labels=false, show_1_61_lines=false, show_1_61_labels=false, show_1_618_lines=false, show_1_618_labels=false, show_1_78_lines=false, show_1_78_labels=false, show_1_88_lines=false, show_1_88_labels=false, show_2_0_lines=false, show_2_0_labels=false, show_2_5_lines=false, show_2_5_labels=false, show_2_6_lines=false, show_2_6_labels=false, show_2_618_lines=false, show_2_618_labels=false, show_2_7_lines=false, show_2_7_labels=false, show_2_8_lines=false, show_2_8_labels=false, show_2_88_lines=false, show_2_88_labels=false, show_3_0_lines=false, show_3_0_labels=false, line_width=1); Linefill_Many
- Bar Replay: off
- Plugins: NSE (official charting API) 0.8.0 (datafeed; connected); Zerodha (enctoken) 0.9.0 (datafeed, broker; connected)
- Clock: 0.1 s ahead of the server (plugin)
- Proxy: none; app update: up-to-date
- Recent errors: none
- Taken: 08/12/2026 15:02:35

## Screenshot

(attach a screenshot of the chart showing the Linefill_Many study error)
