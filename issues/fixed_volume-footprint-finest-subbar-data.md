# Feature request — Volume footprint: build cells from the finest data the symbol actually serves

> **FIXED upstream** in `ce527802 / 426` (issue #426), adopted in this fork. Kept for reference.

<!-- Filed as https://github.com/deepentropy/opentrader/issues/426 (28/11/2026) as a feature request, using the shape of `.github/ISSUE_TEMPLATE/feature_request.yml` (label: enhancement — the account cannot add labels, so it is unlabeled). User explicitly approved filing. File-only marker: the published body starts after the `---` and is exactly what was filed. -->

**Area:** Chart (candles, scales, scrolling, zoom)  ·  **Importance:** I would use it regularly  ·  **Labels:** enhancement

---

### What do you want to do?

I want the **Volume footprint** chart type to build its buy/sell-by-price cells from the **finest intraday data the symbol's data source actually has** — tick data when the source serves it, otherwise the smallest seconds interval it serves, otherwise 1-minute bars — instead of always using 1-minute bars.

Today the type ignores what the source serves and always asks for 1-minute data. My broker data plugin serves 5-second history (and live ticks) for the symbols I trade, so the footprint is much coarser than the data available to the app. Worse, when I put the chart itself on a seconds interval (5S), the footprint shows no cells at all: second-resolution chart intervals are excluded from the sub-bar fetch, so the chart falls back to plain candles.

I use footprints to read where buying and selling actually happen inside a bar. With 1-minute sub-bars on a fast Indian index future, the picture is too coarse to be useful; 5-second sub-bars would show the detail the source already supplies.

### Proposed behaviour

1. When Volume footprint is selected on a chart, the app works out which sub-bar data the symbol really has and uses the finest of it:
   - **tick bars**, when the source serves ticks (`1T` / `data.ticks` in the plugin protocol);
   - otherwise the **smallest served seconds interval** — for example 5S, 10S, 15S, 30S or 45S for a broker plugin that advertises those;
   - otherwise **1-minute** bars, as today;
   - if none of those is available, keep the current behaviour: the bar renders as a plain candle.
2. The sub-bar resolution must be finer than the chart's own interval. When the chart is already at the finest resolution the source has, there is nothing finer to split it into — tell the user (a short note in the chart header or a tooltip on the chart-type menu) rather than silently showing candles.
3. The cells should get finer as the sub-data gets finer: more sub-bars per chart bar means more price detail inside the same bar. The existing buy/sell colouring can stay; what changes is the granularity of the data feeding it.
4. The newest cells should stay current while the chart is open, using the live ticks the app already receives for seconds charts, rather than going stale until the next history refresh.
5. Optionally, show which sub-data resolution is feeding the cells (e.g. "5S sub-bars") so the precision of the footprint is visible and the data is not mistaken for true aggressor-side volume.

### Do you know another charting app that does this?

TradingView's footprint and volume-profile studies are driven by each symbol's intrabar data: a symbol with a fine feed shows a detailed footprint, and one with only coarse data shows a coarse one or none. The app already follows the same principle for its supported chart intervals — the interval picker offers only what the source serves. I would like Volume footprint to follow it too.

### Area of the app

Chart (candles, scales, scrolling, zoom) — the Volume footprint entry in the chart-type menu and the bars it renders.

### Importance

I would use it regularly — it is the main reason I open a footprint chart.

### Workarounds you use today

- Open a 1-minute or 5-minute chart and accept a coarse footprint (the 1-minute sub-bars only cover a short lookback, so older bars have no cells at all).
- Switch the chart to 5S to see the price detail, but then the footprint has no cells — only plain candles.
- Read the DOM ladder / order book separately for aggressor-side detail, which is not the same as a per-bar footprint.

### Anything else

- The information needed to choose the resolution is already in the app: a data plugin reports the intervals it serves (including seconds and tick support) for each symbol, and the app uses that list to decide which chart intervals are supported. This request is to apply the same knowledge to the footprint's sub-data.
- Data honesty: a tick in the protocol is `[time, price, volume]` with no trade side. Even with tick sub-bars, buy/sell remains an approximation unless the source supplies aggressor side; fine seconds bars are still a large improvement. If there is no way to get real buy/sell volume from a source, the footprint should make the approximation clear rather than imply exact figures.
- Zerodha's seconds history is limited to a couple of days per request and, when the upstream API refuses it, is rebuilt from live ticks. Older bars may therefore still show plain candles; that is acceptable as long as the visible, recent bars use the finest data the source has.
- Screenshot: not attached. The current result is a footprint with 12 price rows per bar fed by 1-minute sub-bars, while the same symbol's 5-second chart shows the finer price action that is being ignored.
