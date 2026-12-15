> **UPSTREAM STATUS:** CLOSED upstream — issue #433 was **declined, not implemented**: the built-in Volume study keeps its standard inputs; the owner supplied a script using `request.security` as the workaround. Renamed `fixed_` for issue bookkeeping only.

# Feature request — let the built-in Volume indicator read another symbol's volume

<!-- Filed as https://github.com/deepentropy/opentrader/issues/433 (30/11/2026) as a feature request, using the shape of `.github/ISSUE_TEMPLATE/feature_request.yml` (label: enhancement — the account cannot add labels, so it is unlabeled). User explicitly approved filing. File-only marker: the published body starts after the `---` and is exactly what was filed. -->

**Area:** Indicators · **Importance:** I would use it regularly · **Labels:** enhancement

---

### What do you want to do?

I want the built-in **Volume** indicator to have a **Symbol** input, so it can show the volume of a symbol other than the chart's symbol. When the input is left empty it keeps working exactly as today.

The concrete case is an index. On NSE, index symbols such as `NSE_INDEX:NIFTY` have no volume in the data feed, so the built-in Volume study shows "No volume data" on an index chart. I want to set the Volume study's symbol to a related instrument that does carry volume — for example the index futures or the underlying — and see that volume in the same chart, aligned by time with the index candles. That gives me a volume read for the index without leaving its chart or building a custom script.

I know other studies in the app already accept a symbol input, and a script can do this with `request.security`; the request is to bring that same convenience to the built-in Volume indicator.

### Proposed behaviour

1. Add a **Symbol** input to the built-in Volume study's settings, empty by default. A symbol picker/search box is preferable to a plain text field, matching the symbol inputs already used by other studies.
2. When the input is empty, behave exactly as today: use the chart symbol's volume, with the current MA Length and "Color based on previous close" options.
3. When a symbol is set, the study reads that symbol's volume bars and plots them on the chart's time axis, aligned by bar time with the chart's interval and session. It works on the price pane's own hidden volume scale, as Volume does now.
4. The legend and scale say which symbol the volume comes from, so a chart of `NSE_INDEX:NIFTY` showing futures volume is not mistaken for index volume.
5. The MA line and the Growing/Falling colours follow the displayed volume: the MA is the average of the source symbol's volume, and the bar colour follows the source symbol's price direction (or the chart symbol's, if that is the simpler rule — either is fine as long as it is stated in the legend or tooltip).
6. If the source symbol has no volume, is not served by the data source, or its bars do not cover the chart's time range, show a clear study status instead of empty bars, and recover automatically when the data arrives (as other studies now do for their other symbols).
7. The source symbol's data should follow the chart when the chart symbol, interval or session changes, and should be included in alerts and saves like any other study input.

### Do you know another charting app that does this?

I believe TradingView's Volume indicator has a source selector, and Pine scripts there commonly read another symbol's volume with `request.security`. I have not verified the exact built-in TradingView settings, so treat this as a recollection rather than a specification — the behaviour I am asking for is simply "Volume, but from a symbol I choose", presented in the indicator's settings rather than in a script.

### Area of the app

Indicators — the built-in Volume study and its settings dialog.

### Importance

I would use it regularly — mainly for indices without volume data.

### Workarounds you use today

- Write a small OakScript that calls `request.security()` on the futures/underlying symbol and plots its volume, then keep that script in sync with the chart's timeframe and session.
- Open a second chart of the instrument that has volume and compare it side by side with the index chart.
- Use the Volume study on a futures chart instead of the index chart, losing the index's price context.

### Anything else

- The built-in Volume study currently fails with "The data vendor doesn't provide volume data for this symbol." on symbols with no volume. With a source symbol set, that check should apply to the source, not to the chart symbol.
- Other studies already accept symbol-like inputs and re-request their other symbols on a chart symbol, timeframe or input change; this request is to use the same mechanism for Volume, not to add a new one.
- Leave the default empty so existing charts, alerts and saved layouts are unchanged.
- This is a small convenience request: a custom script can do it today, but having it in the built-in study makes it discoverable and keeps the legend/colours/scale consistent with the app's Volume indicator.
