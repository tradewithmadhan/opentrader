> **UPSTREAM STATUS:** FIXED upstream — `scale_margins` for `indicator()` / `strategy()` shipped in oakscriptjs 0.28.1 / commit `5af5b62b`, synced into this fork as `00d5385`. No issue was filed from this draft.

# Feature request — let scripts declare scale margins for their own scale

**Area:** Script editor / scripts · **Importance:** I would use it regularly · **Labels:** enhancement

---

### What do you want to do?

I want an OakScript script to be able to declare the margins of its own price scale — in particular a **bottom margin of 0** — the way the built-in Volume study does internally. Since #452, a script can declare `scale: scale.none` and its plots sit on a hidden scale on the main pane, which my volume histogram uses. But that hidden scale keeps the default bottom margin, so the volume columns float a few percent of the pane height above the bottom edge instead of sitting exactly on it. There is no script option to remove that margin.

The concrete case is a volume histogram pinned to the bottom of the price pane: with `scaleMargins: { top: 0.8, bottom: 0 }` the columns would sit exactly on the bottom edge on their own scale, without touching the price scale — the same presentation as the built-in Volume, but from a user script and with any data (including another symbol's volume via `request.security`).

### Proposed behaviour

1. Let `indicator()` / `strategy()` accept scale margins for the script's own scale, alongside the existing `scale` option — e.g. `indicator("Volume", { overlay: true, scale: scale.none, scaleMargins: { top: 0.8, bottom: 0 } })`. Values are fractions of pane height (0..1), as in the charting library's `scaleMargins`.
2. Carry them through the existing compile → meta chain (`OakCompiledMeta` in `src/window/oakscript/engine-types.ts`, the worker's `metaOf` / `scriptMetaOf` in `oakscript-worker.ts`, and `applyMeta` in `src/window/chart/indicators/user-scripts.ts`) into the study entry's metadata, and apply them in `IndicatorLayer` to that study's scale — deliberately reusing the mechanism `applyOwnScale` already uses for the built-in Volume (`ownScaleMargins: { top: 0.75, bottom: 0 }` in `volume.ts`, applied in `indicator-layer.ts`).
3. Apply the margins only to a scale the study owns (its hidden/none scale or a pinned separate scale), never to the symbol's main price scale, so candles are unaffected. Clamp/ignore invalid combinations (e.g. top + bottom ≥ 1).
4. When absent, behave exactly as today (chart/library default margins), so existing scripts and saved charts are unchanged. No recalculation change is needed: margins are a host chart option, not a script input.

This is deliberately narrow — just the margins passthrough for declared scales, not a general primitives API.

### Do you know another charting app that does this?

I am not aware of a Pine Script option for scale margins — Pine's `scale.*` only selects left/right/none. TradingView's built-in Volume sits on the bottom with its own scale behaviour managed by the app. Here the host already applies exactly this for its built-in Volume; the request is only to let a script declare the same two numbers.

### Workarounds you use today

- A transparent spacer plot at a multiple of volume (e.g. `volume.mul(5)`, `display.pane`) reserves most of the hidden scale's range so volume occupies roughly the bottom fifth — but the default bottom margin still lifts the column bases above the pane edge, and the gap fraction does not change with the spacer multiplier.
- `yloc.pane` drawings (from #452) sit exactly on the bottom edge, but they are drawings: count-limited, so only a lookback window of bars can be shown, unlike a plot series which draws all history.
- Shifting series values up by a rolling-maximum offset to push the bases into the margin is fragile: it depends on the rolling window versus the visible range and distorts band heights when older spikes are in view.

### Anything else

- Follow-up to #452: that issue added honoured `scale` declarations and `yloc.pane`, and was closed with both in `main` (commit `ad75143e`, app 0.6.2). The one remaining piece for the standard bottom-band histogram pattern is the margin itself.
- Relevant code: `src/window/chart/indicators/volume.ts` (`ownScaleMargins`), `src/window/chart/indicators/indicator-layer.ts` (`applyOwnScale`, the only place study scale margins are set today), `src/window/oakscript/engine-types.ts` (`OakCompiledMeta` has no scale/margin fields), `src/window/oakscript/oakscript-worker.ts` (`metaOf`), `src/window/chart/indicators/user-scripts.ts` (`applyMeta` builds entry metadata from title/overlay only). Chart-wide defaults are in `src/window/chart/chart-tokens.ts` (`marginTop`/`marginBottom`).
- If the option also needs a type in OakScriptJS (like `scale` itself), that is fine — the #452 commit already bumped both libraries together.
- Environment: OpenTrader 0.6.2 desktop fork based on `deepentropy/opentrader`. Reproduced with a custom volume histogram series (`scale: scale.none` + transparent spacer) on a 5-minute futures chart: columns float above the pane bottom by the default bottom margin, while the built-in Volume sits exactly on the edge.
