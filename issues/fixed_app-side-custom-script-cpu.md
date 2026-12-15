# Upstream draft — custom script studies: bring live-chart CPU cost in line with built-in studies

Status: **FIXED UPSTREAM — issue https://github.com/deepentropy/opentrader/issues/448 closed, implemented in commit `efbe9d46`** ("Scripts: custom studies cost less on a live chart", synced into this fork as `2eb7103`). Filed 08/12/2026; no PR, no commit or push of this draft. Owner's report: all three proposals implemented (live pace `min(3s, 3×last run)`, cached checksum + source result versions instead of full signature walks, 2–4 script workers with per-worker timeout isolation). Measured on a dev build (AAPL 1m, 5 quotes/s, two custom studies ~130 ms/run): runs/s 9.8 → 4.6, CPU ~111% → ~67%. Light scripts unchanged.

One combined feature request covering the related app-side improvements that make custom-script studies more expensive than built-in ones. The repo's issue convention is "one problem per issue" — upstream may ask to split this into three; if so, the three numbered proposals below are already separated so each can stand on its own.

Do **not** fold this into #249: that issue already carried the built-in-vs-custom Pivot Points Standard comparison and was fixed (`f293cb5` upstream; fork ports `e284d653` / `d763b28e`). If high CPU is *still* reproducible on 0.5.8, that is a separate bug report with diagnostics, not this improvement request. The script-authoring counterpart is already filed as https://github.com/deepentropy/oakscriptJS/issues/220 — don't duplicate it here.

---

## Issue text (paste as a new feature request)

**Title:** Custom script studies: bring live-chart CPU cost in line with built-in studies

**Labels:** `enhancement` (documentation/guide counterpart is in oakscriptJS #220)

**Area:** Performance (CPU, memory, slowness)  **Importance:** I would use it regularly

### What do you want to do?

I want custom-script studies on a live chart to cost about as much as built-in studies doing the same work. Both already calculate off the window's thread and both send only changed bars to their worker, but built-in studies also pace their live updates by how long a calculation took, use a small worker pool, and avoid rebuilding large signatures on every render. Custom studies have none of those three things, so on a fast-ticking symbol — or with several custom studies on one chart — they can keep the CPU busy even when their results are correct.

This is not the endless-recalculation loop fixed in #249. That one is gone. This is about the ordinary live-update path being more expensive than it needs to be.

### Proposed behaviour

1. **Pace live updates like built-in studies.** Measure how long a custom study's calculation took and wait `min(3 seconds, 3 × that duration)` before starting its next live calculation. A newer update arriving during the wait replaces the queued one, so only the newest bars are calculated when it ends. Adding a study, changing inputs, changing symbol or interval, loading history and recompiling the script still calculate immediately. The last result stays on the chart while the next calculation waits; per-study pacing is independent for each chart + study instance.

2. **Do less host-side work per render.** When a custom study's calculation is called, decide cheaply whether anything it depends on changed — bar count, first/last bar time and close, inputs, chart context, and a version of the values it reads from other sources. Only snapshot the bars and post a worker run when something changed; otherwise return the cached result at once. Do not walk the whole array of another source's values just to build a signature. When a change cannot be proven absent, still run the script — no plot may come from a result calculated on different bars, inputs or series.

3. **Share a small worker pool and isolate failures.** Run custom scripts in a small pool of workers, like the built-in study workers, instead of one shared worker. Keep each study's runs on the same worker so its incremental state stays there; send other work to the least busy one. If a script exceeds the run limit or a worker crashes, stop only that run/worker and restart it — other studies keep their compiled scripts and results instead of all recompiling and rerunning. Keep the watchdog so a script that loops forever never blocks the chart.

### Do you know another charting app that does this?

Not specifically — this is the behaviour the app's own built-in studies already have, extended to custom scripts.

### Area of the app

Performance — custom script indicators and strategies on a live chart.

### Importance

I would use it regularly. I keep custom indicators on fast symbols and want the chart to stay cheap without losing the newest values.

### Workarounds you use today

- Rewrite the script to use `persist()` state and the script API so its live updates calculate only the newest bars, then confirm with `oakscript check` (`live updates: resumed`).
- Fewer custom studies on a chart, shorter visible history, or removing custom studies from fast symbols.

### Anything else

All three are improvements, not result changes: the same plots at the same times, produced with less work. I can test them with a custom script on a symbol receiving several quotes per second and compare Task Manager figures before and after, with the same chart, interval, bar count and script source.

---

## Internal notes (do not paste into the issue)

Read-only review of the current code; no new CPU measurement was taken. The symptom is derived from the code paths and from the earlier #249 reports.

- **Built-in path already has these:** `src/window/chart/indicators/indicator-layer.ts` (`LIVE_PAUSE_FACTOR = 3`, `LIVE_PAUSE_MAX_MS = 3000`, `off.liveAfter`, `startQueuedLater`), `study-worker-host.ts` (pool of 2–4, least busy, per-study slot, 120 s watchdog), `study-worker-types.ts` / `study-calc.ts` (changed bars, packed series, deltas, empty-plot stripping, string dedupe).
- **Custom-script path:** `src/window/chart/indicators/user-scripts.ts` (`makeCalculate`, `runInWorker`, `stalenessKey`, `Run.running/queued`), `src/window/oakscript/engine.ts` (singleton worker, `RUN_TIMEOUT_MS = 5_000`, `restart()` clears all pending and bumps generation), `oakscript-worker.ts` / `live-script.ts` / `src/backtester/live-runs.ts` (incremental bars and result deltas already exist).
- **Proposal 1:** pace in the adapter or engine, keyed by `runKey` (`chartId|studyId`), duration from the reply, only for live updates, newest-queued-wins as today.
- **Proposal 2:** `stalenessKey()` uses `JSON.stringify(inputs)`; the source loop does `Array.from(values)` + `reduce` over the full array; `typedBars.slice()` snapshots on each scheduled run. Source values can change before the last bar, so a "length + last only" shortcut needs a version counter from the producer or a fallback to a full comparison.
- **Proposal 3:** `getOakEngine()` is a singleton shared by charts and the editor panel; decide whether the editor keeps its own worker. Compiled modules and `SentRuns`/`KeptRuns` ownership must move with the worker that holds the run.

### Validation before implementing

1. Reproduce with a custom script on a ticking symbol; record Task Manager CPU (whole app, % of one core), tick rate, symbol/interval, bar count, script source, and the `live updates:` line from `npx oakscript check`.
2. Fix script-side causes first (`persist()` state, script API instead of `calculate()`, bounded history, fewer `request.security` calls) — guide request https://github.com/deepentropy/oakscriptJS/issues/220.
3. For a code change: `npx tsc --noEmit -p tsconfig.json`, `npx vitest run`, then the same before/after CPU comparison on the same chart.

Nothing filed. Posting this issue needs the user's explicit confirmation.
