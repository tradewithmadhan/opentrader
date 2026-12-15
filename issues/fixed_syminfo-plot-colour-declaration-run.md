> **UPSTREAM STATUS:** CLOSED upstream — issue #454 fixed in `75d10513` (symbol-dependent plot colour is drawn from the chart's run), synced into this fork as `1cb9e98`.

<!-- Filed as https://github.com/deepentropy/opentrader/issues/454 (10/12/2026), bug report, by explicit user instruction. Revised same day to generic colour logic only (no indicator name/logic). File-only marker: the issue body starts after the `---` and is exactly what was filed. -->

---

## Summary

A plot whose colour is derived from `syminfo` at declaration top level gets the wrong colour on the chart. The colour is baked during the compile/declaration dry run — which uses a placeholder symbol (`DECLARATION:SYMBOL`, no description) — and that baked colour is what the renderer uses, even though the chart run itself computes the correct colour.

## Steps to reproduce

1. Open a PE chart: `NFO:NIFTY26D1526000PE`, interval `5`, chart type candle.
2. Add the minimal script below as an OakScript indicator with default settings (no input changes).
3. Observe: the Close line and its legend value are red. Expected on a PE chart: blue (`#2962FF`).

Minimal repro script:

```js
indicator("Syminfo Plot Colour", { overlay: true });
const isPE = (syminfo.tickerid || "").endsWith("PE");
plot(close, "Close", { color: isPE ? "#2962FF" : "#F23645", linewidth: 2 });
```

On a CE chart (e.g. `NFO:NIFTY26D1526000CE`) the same script shows red, which coincidentally matches the declaration-run fallback, so the bug is only visible when the real symbol's derived colour differs from the placeholder fallback.

Also observed: giving the line a per-bar colour array instead (`color.when(close.gte(open), "#2962FF", "#2962FF")`) renders it blue on the PE chart — the chart run computes the correct colour; only the declaration-baked single colour is wrong. Removing and re-adding the study does not change it, and a copy under a new script id shows the same wrong colour.

## Expected

The plot colour computed for the chart's actual symbol is used: blue on PE charts, red on CE charts (for the sample logic above).

## Actual

Red on PE charts (line and legend value), i.e. the colour baked in the declaration run with the placeholder symbol. Happens on every run.

## Evidence / likely cause

- Local runs of the sample script:
  - Chart context = real PE ticker (`NFO:NIFTY26D1526000PE`): plotConfig colour is `#2962FF` (blue) — correct.
  - Declaration context (zero bars, `tickerid: 'DECLARATION:SYMBOL'`): plotConfig colour is `#F23645` (red) — `endsWith("PE")` is false for the placeholder.
- Code path found:
  - Compile is a dry run on zero bars with `DECLARATION_CHART`: `src/window/oakscript/oakscript-worker.ts:213-225`; placeholder fields in `src/backtester/oakscript.ts:385,402-410`, with the stated assumption at `oakscript.ts:368-373` that declarations do not depend on the symbol.
  - The dry run's `plotConfig` becomes the study entry's config: `scriptMetaOf` (`oakscript-worker.ts:159-165`) → `applyMeta` sets `entry.plotConfig` (`src/window/chart/indicators/user-scripts.ts:120`).
  - The renderer colours the series from that entry config (`render.mjs:2295`: `override.color ?? def.color ?? "#2962FF"`), not from the chart run's plotConfig. Per-bar colours come from run data points, which is why the per-bar array version above is correct.
- Likely fix direction (guess): prefer the latest chart run's plotConfig colours over the meta `def.color`, or otherwise avoid baking syminfo-dependent declarations from the placeholder-symbol dry run.

I have not checked this in TradingView/Pine.

## Environment

OpenTrader 0.6.2 (built 09/12/2026), desktop, Windows 10 Pro x86_64.
