> **UPSTREAM STATUS:** CLOSED upstream — issue #452 was met in part: `ad75143e` honours declared script `scale` and adds `yloc.pane` drawings; `chart.bottom_visible_price` / `chart.top_visible_price` were deliberately not added (autoscale feedback). Kept for reference.

<!-- Filed as https://github.com/deepentropy/opentrader/issues/452 (09/12/2026), feature request, by explicit user instruction. File-only marker: the issue body starts after the `---` and is exactly what was filed. -->

# Feature request — pass the visible price range to OakScript scripts

**Area:** Script editor / scripts · **Importance:** I would use it regularly · **Labels:** enhancement

---

### What do you want to do?

I want an OakScript script to be able to read the price range currently visible on the chart's price scale — at least the bottom and top visible prices — the way it can already read `chart.left_visible_bar_time` and `chart.right_visible_bar_time` for the time axis.

The concrete case: drawing a volume histogram in a band pinned to the **bottom edge of the price pane** from a script. Today I can only anchor drawings to bar coordinates and price values; there is no way to find the price at the bottom of the pane, so a script cannot keep a drawing glued to that edge while the chart is scrolled or zoomed vertically. Built-in studies can do it because the host gives them a hidden scale with `scaleMargins`, but a user script has no equivalent.

### Proposed behaviour

1. Add optional `bottomVisiblePrice` / `topVisiblePrice` fields to the script `ChartContext` in `src/window/oakscript/engine-types.ts`, fill them from the chart's `priceScale().getVisibleRange()`, and expose them to scripts as `chart.bottom_visible_price` / `chart.top_visible_price` (or one range built-in).
2. A script that reads them is flagged as using the visible range, so the host recalculates it when the price scale changes (the same mechanism already used for the visible time range).
3. When a host cannot provide the values, they are `na` and the script keeps working unchanged.
4. This is a general capability, not a volume-specific one: any script that draws in screen space or wants to size something to the visible price range should be able to use it.

A small Pine-parity addition to OakScriptJS plus the host passing the values is preferable to a volume-specific plot option.

### Do you know another charting app that does this?

TradingView Pine exposes `chart.left_visible_bar_time` / `chart.right_visible_bar_time` for the time axis, but I am not aware of a Pine built-in for the visible price range — so this would be useful beyond Pine parity. The charting library used here exposes the data internally as `priceScale().getVisibleRange()`; the request is to make that reachable from a script.

### Workarounds you use today

- Compute a band from the recent bars' low/high and draw boxes from that price. It sits near the bottom but shifts whenever the visible price range changes, so it is not pinned to the edge.
- Add a transparent plot at a low price to force the price scale to include it and reserve space at the bottom. It works visually, but it changes the price scale rather than reading it, and needs its own tuning per symbol.
- `xloc.pane` pins x as a percentage of the pane width (already available), but y remains a price on the price scale; there is no `yloc.pane` for y.
- Reading `chart.left_visible_bar_time` / `right_visible_bar_time` and deriving a band from visible bars keeps it at the bottom on horizontal scroll but not on vertical zoom.

### Anything else

- This is a follow-up to oakscriptJS #210 (visible time range and `xloc.pane`) and opentrader #410 (chart primitives for scripts): those added screen-space x and visible time; the visible price axis is still not exposed.
- The host side can get the values from the chart's price scale; a script's `ChartContext` currently carries only `leftVisibleBarTime` / `rightVisibleBarTime`. Recalculation on price-scale zoom needs the same opt-in flag used for visible-time reads.
- Environment: OpenTrader 0.6.0 desktop fork based on `deepentropy/opentrader`, `oakscriptjs` 0.23.0. Reproduced on a 5-minute index-futures chart while trying to place volume at the bottom of the price pane from a user script.
