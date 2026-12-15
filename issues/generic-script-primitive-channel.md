# Feature request — generic script → host primitive channel for OakScript

**Area:** Script editor / scripts · **Importance:** I would use it regularly · **Labels:** enhancement

---

### What do you want to do?

I want an OakScript script to be able to emit a general **primitive drawing** — a kind plus plain data — which the host attaches to the chart as a real charting-library primitive, the same way it attaches its built-in volume-profile and TPO primitives today. The point is general control: a script should not be limited to plots and the coordinate-anchored drawings when the app itself can draw arbitrary primitives.

Two concrete cases:
- a volume histogram pinned to the bottom of the price pane on its own reserved scale (the built-in Volume presentation), built from a script's own data;
- an options open-interest profile with custom values, or any other canvas overlay that needs screen-space or price-scale behaviour that `box.new` cannot express.

### Proposed behaviour

1. Add a script-facing output, e.g. `primitive(kind, data, options)` (or `drawPrimitive()`), callable in a bar loop and/or once on the last bar. `data` is plain serialisable JSON (numbers, arrays, strings) — scripts run in a worker, so no class instances.
2. Carry it through the compile → meta → result chain: `OakCompiledMeta` in `src/window/oakscript/engine-types.ts`, the worker in `oakscript-worker.ts`, and the result schema read by `src/window/chart/indicators/indicator-layer.ts`.
3. In `indicator-layer.ts`, attach a host primitive for each emitted kind, using the same hook already used for the hard-coded `vbp` / `tpo` results (around lines 1177-1195). A registry maps kind → primitive factory; the data is decoded there.
4. Keep the existing built-ins working: they can be expressed as the first users of the generic channel, or stay as they are. New kinds should be addable without changing the script runtime.
5. The drawing must update when the script recalculates (bar close, live tick, input change) and be removed when the study is removed.

A generic channel is preferable to one-off result fields or one-off script options for each primitive: it lets script authors build new overlays without waiting for an app change per use case.

### Do you know another charting app that does this?

I am not aware of a Pine script API that exposes arbitrary chart primitives — TradingView's built-in profiles and volume are app-provided. Here the host already has the primitives internally (`VbpPrimitive`, `TpoPrimitive`, and the charting library's series/primitive API), so a script-facing channel would be a useful extension beyond Pine parity.

### Workarounds you use today

- `xloc.pane` (delivered in #410) pins x as a percentage of the pane width, but y is still a price; no bottom-edge pin and no own scale.
- `chart.left_visible_bar_time` / `right_visible_bar_time` let a script rebuild a band from visible bars, but the price axis is not exposed, so the band shifts on vertical zoom.
- A transparent plot at a low price forces the price scale to reserve bottom space; it changes the scale rather than reading it, and needs per-symbol tuning.
- The built-in Visible range volume profile anchors correctly but cannot be fed custom data.
- Scripts cannot call `chart.addSeries`, set `priceScaleId` / `scaleMargins`, or emit `VbpDraw` / `TpoDraw`; those were explicitly left out when #410 was implemented.

### Anything else

- #410 was the original request for this. Its resolution covered visible time reads and pane-pinned x only; the generic `primitive()` / `drawPrimitive()` output and the profile primitives were not delivered. #452 covers the separate missing piece of the visible price range.
- Relevant code: `src/window/chart/profiles/vbp-primitive.ts`, `tpo-primitive.ts`; the attaching logic in `src/window/chart/indicators/indicator-layer.ts`; the script result/metadata types in `src/window/oakscript/engine-types.ts` and `oakscript-worker.ts`.
- OakScriptJS is a dependency; the primitive API can be small (emit plain data + kind), since the host owns the actual primitive classes.
- Environment: OpenTrader 0.6.0 desktop fork based on `deepentropy/opentrader`, `oakscriptjs` 0.23.0. Reproduced on a 5-minute index-futures chart while trying to reproduce the built-in Volume presentation from a script.
