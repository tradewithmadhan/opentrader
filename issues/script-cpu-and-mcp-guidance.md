> **UPSTREAM STATUS:** FIXED upstream — both requests were delivered: app issue #448 (`efbe9d46`) and oakscriptJS #220 (`feadb4d`). Retained as the analysis record only.

# Draft: custom OakScript indicators use more CPU than built-ins — causes, fixes, and script-side guidance for the agent

Status: **DRAFT — not filed, nothing changed in source**. Prepared 07/12/2026 from a read-only review of the calculation paths and of the agent guides served over MCP. File only on the user's explicit instruction. No commit, no push.

**Important — do not file this as a new CPU bug:** `deepentropy/opentrader#249` already contains the built-in-vs-custom Pivot Points Standard comparison (comment of 02/12/2026) and it was fixed upstream in `f293cb5`, present in this fork as the ported commits `e284d653` (user scripts) and `d763b28e` (built-in studies). The owner's reply there also says custom-indicator live updates already calculate only the newest bars when the script allows it. Sections 1–3 below are retained as **analysis/evidence for the guide request**, not as a new bug report. The actionable request is section 4 (agent-guide change), filed as **https://github.com/deepentropy/oakscriptJS/issues/220** and **fixed upstream** in `feadb4d` (shipped in oakscriptjs 0.26.3, synced into the fork). **The upstream `skills/oakscript/reference/performance.md` is authoritative — do not apply the §4a draft text instead.** Corrections from the owner: arrays + `seriesOf()` from a loop are a full-run reason; `request.security` is not resumed yet (#201); `c.i === c.n - 1` forces full runs (use `c.get(barstate.islast) === 1`); drawings in one block plus top-level objects *before* it. Section 4b (fork-local `AGENT_INSTRUCTIONS`) is **not applied**; it would need the same corrections before use. The app-side part was filed separately as opentrader #448 and fixed in `efbe9d46`.

---

## 1. Symptom and conclusion

A built-in study (`lightweight-charts-indicators`) stays cheap while a custom OakScript indicator on the same chart raises CPU/battery use, especially on a live, ticking symbol.

The difference is **not** "built-ins run in a worker, custom scripts run on the UI thread". Both are off the window's thread. The gap comes from four things, in rough order of impact:

1. Built-in live updates are **adaptively throttled** by their measured calculation time; custom-script updates are not.
2. Built-ins use a **worker pool** (2–4); all custom scripts share **one** worker.
3. A custom script written as `export function calculate()` (the older, "convention" format) **recalculates the entire history** on every live update; only script-API scripts with `persist()` state get a resumed run.
4. The built-in worker path packs numeric series, strips empty plots and deduplicates strings; the custom path has result deltas but not those extra optimizations, and the host adapter does more work per render.

Script design (per-bar allocations, full-history loops, unnecessary `request.security`, non-`persist` state) amplifies all of these and is the part an agent can fix directly.

## 2. How the two paths actually run (evidence)

### Built-in library study
- `src/window/chart/indicators/indicator-layer.ts`: `calculatesOffThread()` returns true only for library entries when `studyWorkersAvailable()` and the entry is not a strategy/user script (line ~655). `startLiveJob()` and `offThreadResult()` (~646–728) build the job; `runOffThread()` (~735) sends it.
- `src/window/chart/indicators/study-worker-host.ts`: pool size `min(4, max(2, floor(hardwareConcurrency / 4)))`; jobs go to the least busy slot; a study's jobs are pinned to a slot so the worker keeps its state; 120 s watchdog.
- `src/window/chart/indicators/study-worker-types.ts`: `jobChanges()` sends only changed bars (from `firstChangedBar`) and changed accessor values; `encodeDelta` / `deltaSnapshot` / `applyDelta` send and apply only the changed tail of a result; `shareStrings()` deduplicates short strings; `withoutEmptyPlots()` drops plots with no value.
- `src/window/chart/indicators/study-calc.ts`: per-study `StudyState` (bars, data, context, run). With `createRun`, `setPackedSeries(true)` and `run.update(st.seen, ctx)` calculate from `from` — only the newest bars on a live update. Stable context objects keep the run resumable.
- `src/window/chart/indicators/indicator-layer.ts` ~175–181, 779: `LIVE_PAUSE_FACTOR = 3`, `LIVE_PAUSE_MAX_MS = 3000`; after a calculation of `ms`, the next live job waits `min(3000, 3 × ms)` and `startQueuedLater()` defers it. An expensive built-in automatically computes less often during ticks.

### Custom OakScript indicator
- `src/window/chart/indicators/user-scripts.ts`: `makeCalculate()` (~207) is a stale-while-revalidate adapter. It returns the last cached result immediately, computes a staleness key (`bars.length : first.time : last.time : last.close : JSON.stringify(inputs) : chart context : symbol/source signatures`), snapshots `bars.slice()` and calls `runInWorker()` (~133). Runs are serialized per study instance — one running plus one queued; a newer request supersedes the queued one. There is no time-based pause.
- `src/window/oakscript/engine.ts`: a single app-wide `OakEngine` with one worker (`getOakEngine()`); `update()` (~193) sends changed bars via `SentRuns` and applies `LiveReply` deltas; `RUN_TIMEOUT_MS = 5 s`; a timed-out or crashed worker is terminated, so every script's compiled state is lost together.
- `src/window/oakscript/oakscript-worker.ts`: `handleRun()` (~249) -> `updateLiveScript()` for live jobs, `executeScript()` / `mod.calculate()` for whole runs.
- `src/window/oakscript/live-script.ts`: `updateLiveScript()` keeps one `LiveScript` per study instance. Script-API entries get `createScriptRun(...)` + `run.update()` and can resume; convention entries have `run = null` and call `mod.calculate!(seen, inputs, chart)` over all bars, with full-run reason `"it exports calculate() instead of using the script API"`. `sameSources()` and the `from` check decide whether the run can resume.
- `src/backtester/live-runs.ts`: `SentRuns` / `KeptRuns` provide incremental bars and result deltas (this part is equivalent to the built-in path).

## 3. Root causes (what to fix)

### App-side (upstream / fork decision, not patched locally without approval)
- **A1 — No adaptive live throttle for custom scripts.** Add the same idea as `LIVE_PAUSE_FACTOR`: after a run of `ms` ms, defer the next live update for `min(3 s, 3 × ms)`, keeping only the newest queued request. Biggest single win for ticking charts.
- **A2 — One shared worker for all custom scripts.** Use a small pool (like the study pool) or isolate a run that is repeatedly slow, so one heavy script does not serialize every other custom study.
- **A3 — Convention `calculate()` scripts always run full history.** Detect and report the full-run reason in the legend/editor, and steer users to the script API (the guide already checks and prints `live updates: resumed / full runs`).
- **A4 — Result/memory optimizations differ.** Bring packed numeric series, empty-plot stripping and string dedupe to the OakScript result path where the API allows it; reduce host-side staleness work in `user-scripts.ts` (`JSON.stringify(inputs)`, source-array `reduce`, `bars.slice()`) on every render.
- **A5 — Watchdog granularity.** One timed-out script kills the shared worker, forcing recompiles of all scripts; isolate or retain compiled modules across restarts.

### Script-side (what an agent can fix today, and what the MCP skill must teach)
- **S1 — Use the script API, not `export function calculate()`.** Only `createScriptRun` can resume; convention modules recompute every bar.
- **S2 — Keep state in `persist()` boxes, read and write `.value` in one `eachBar()`.** A `let` or array mutated outside the callback, or a `persist` box read outside it, makes the run full on every live update. Give each output its own `eachBar()` and read sibling outputs with `c.get()`.
- **S3 — Compute `ta.*` and Series math outside `eachBar()`**, then read values inside with `c.get(series)` / `c.get(series, k)` (numbers). A `ta.*` call inside a callback throws; recomputing Series per bar is also slow.
- **S4 — No operators on Series** (`close - open`, `rsi > 50`): use `close.sub(open)`, `a.gt(b)`, `cond.iff(x, y)`, `x.offset(1)`. A Series used as a JS boolean is silently true and can produce a signal on every bar — wasted work and wrong output.
- **S5 — Bound history and loops.** `c.get(x, k)` / `x.offset(k)` reach at most 5000 bars; avoid nested loops over all bars and repeated full-history rescans per bar. Hoist constants and precompute reused values.
- **S6 — Minimize expensive data requests.** Compute `request.security` expressions inside the expression (`() => ta.ema(close, 20)`, never `() => myEma`); request only the timeframes/symbols actually needed; don't put `request.security` where a chart-bar Series would do.
- **S7 — Cheap drawings.** Create labels/lines/boxes only on the bars that need them; avoid allocating a drawing per bar and avoid creating them in two separate blocks (a documented full-run reason).
- **S8 — Verify with `oakscript check`.** Read the `live updates:` line: `resumed` means only the newest bars are calculated; `full runs` gives the reason. Run after every change (exit code 0, or 2 with warnings read). For a port, use `--export` to confirm values are unchanged after a performance rewrite.
- **S9 — For a user report of high CPU**: first check format/state/`request.security`/drawings with `get_chart`, `read_script` and `npx oakscript check`; fix S1–S8 before adding more studies or suggesting app changes. Measure again with the profiler / heavy-script warning.

## 4. Draft text for the MCP skill (script-side part)

The guides the MCP server serves come from the libraries' own `skills/` folders, bundled by `src/agent/guide.ts` (`libraryGuideResources()`; `import.meta.glob` over `node_modules/oakscriptjs/skills/**/*.md` and `node_modules/lightweight-charts-indicators/skills/**/*.md`). The source of truth for the OakScript guide is therefore **upstream `oakscriptjs`**, not this fork's `node_modules` (which `npm ci` overwrites).

### 4a. Upstream change to propose in `oakscriptjs`

Add `skills/oakscript/reference/performance.md` (below), link it from the Reference list in `skills/oakscript/SKILL.md`, and extend existing rule 11 there. Keep every ```js example real — `tests/skills/examples.test.ts` runs them.

---

**`skills/oakscript/reference/performance.md` — draft content**

````md
# Live-chart cost: keeping a script's updates cheap

A script is run once on the whole history, then again on the newest bars when a chart ticks. How it is written decides whether the host recalculates one bar or all of them. The results are identical either way; the time is not. A slow script costs CPU on every tick and can hit the host's run limit.

## Check first

`npx oakscript check script.js` prints a `live updates:` line:

- `resumed` — only the newest bars are calculated on a live update.
- `full runs` — the whole history is calculated again; the reason is printed (a `let` or array mutated outside `eachBar`, a `persist` box read outside it, drawings in two blocks, `request.security`, or a `calculate()`-format script).

Aim for `resumed` for any script meant to stay on a live chart. Fix the reason before optimizing anything else.

## Write the script-API format

Use `indicator()` / `strategy()` and the globals (`plot`, `ta`, `input`, `eachBar`, ...). A source that exports `calculate(bars, inputs, chart)` is the older format: hosts can only run it in full.

## Keep state in persist()

`persist(initial)` is Pine `var` kept by the runtime. Declare it at the top level, read and write `.value` in one `eachBar()` callback:

```js
indicator("Trend state", { overlay: true });
const fast = ta.ema(close, 20);
const slow = ta.ema(close, 50);
const rising = fast.gt(slow);
const state = persist(0);
const shown = eachBar((c) => {
  if (c.get(rising) === 1) state.value = 1;
  else if (c.get(rising) === 0) state.value = -1;
  return state.value;
});
plot(shown, "State", { style: plot.style_linebr });
```

A `let` (or an array you push into) declared outside the callback changes state outside the runtime's view and forces a full run. So does reading a `persist` box outside the callback. Give each output its own `eachBar()` and read another output with `c.get(series)`; several outputs from one loop go into arrays declared before it, turned back into Series with `seriesOf(array)`.

## Compute Series before the bar loop

Series math (`ta.*`, `.add`, `.gt`, `.iff`, `.offset`) is done on all bars before `eachBar()`. Inside the callback, `c.get(series)` and `c.get(series, k)` are plain numbers: use JS operators and `if` there. Never call `ta.*` inside a callback.

## Use Series methods, not JS operators on Series

`close - open` and `rsi > 50` are errors; a Series used as a JS boolean is silently true. Use `close.sub(open)`, `a.gt(b)`, `cond.iff(x, y)`, `x.offset(1)`. That is both correct and avoids recomputing a signal on every bar.

## Bound the work per bar

History access reaches at most 5000 bars (`c.get(x, k)`, `x.offset(k)`). Avoid nested loops over all bars, repeated full-history scans inside a bar callback, and a fresh object/array/string per bar when a number or a reused box will do.

## Data from other timeframes and symbols

Compute the expression inside `request.security`: `request.security("", "D", () => ta.ema(close, 20))`, not `() => myEma`. Request only the timeframes and symbols the script uses; a higher-timeframe call that a chart-bar Series can replace is a full-run reason and extra work on every update.

## Drawings

Create labels, lines and boxes only on the bars that need them, and keep all creations of one kind in a single bar loop (two blocks is a full-run reason). Old objects are removed automatically; an object per bar is not.

## After a change

Run `npx oakscript check script.js` again: exit 0 (or 2 with warnings you have read), the `live updates:` line back to `resumed`, and for a port `--export chart-export.csv` giving the same values bar by bar.
````

Before adding this to the library guide, run the guide's example tests (`tests/skills/examples.test.ts`) — every ```js block there must execute.

- Extend SKILL.md rule 11 ("Self-contained and fast") with: *"Live charts rerun a script on each tick. Keep state in `persist()` and compute Series before `eachBar()` so the host can resume; check `live updates: resumed` with `npx oakscript check`. See [performance](reference/performance.md)."*
- Add to the Reference list: `[reference/performance.md](reference/performance.md): live-chart cost, resumed vs full runs, persist state, request.security and drawings.`

### 4b. Fork-local addition so the in-app assistant uses it now

The OpenTrader MCP server instructions live in `src/agent/guide.ts` (`AGENT_INSTRUCTIONS`), read by the coding agent on every session. Add a short block after the "Writing an indicator or a strategy" steps:

```
Keep custom scripts cheap on a live chart (report it when you check a script):
- Prefer the script API (indicator()/strategy(), ta, eachBar) over a calculate() module: only the script API resumes on live updates; calculate() recomputes every bar.
- Keep per-bar state in persist() boxes (read/write .value inside one eachBar); a let/array mutated outside the callback, a persist box read outside it, or drawings in two blocks forces a full run.
- Compute ta.* before eachBar and read values there with c.get(); use Series methods (close.sub(open), a.gt(b), cond.iff(x,y)), never JS operators on a Series.
- Request only the timeframes/symbols needed, with the expression inside request.security(() => ...); create drawings only on bars that need them.
- Run npx oakscript check and read the "live updates:" line: aim for "resumed"; a "full runs" reason should be fixed. For a port, --export confirms values are unchanged.
- If the user reports high CPU, check these first with read_script + oakscript check; do not add more studies or propose app changes before that.
```

Add the same compact rules to the in-app prompts if desired (`AGENT_PROMPTS`: `new_indicator`, `fix_script`) so a prompt on its own carries them.

## 5. Where to land — decision needed

| Target | Effect | Constraint |
|---|---|---|
| Upstream `oakscriptjs` `skills/oakscript/` (new `reference/performance.md`, SKILL.md rule 11 + Reference link) | Every MCP client using that library version gets it | library-owned; contribute upstream; examples are CI-tested; do not edit `node_modules` here (`npm ci` overwrites) |
| Fork `src/agent/guide.ts` `AGENT_INSTRUCTIONS` (and optionally `AGENT_PROMPTS`) | The OpenTrader in-app assistant uses it immediately, on any library version | fork-local source; matches the repo's convention that app-level agent instructions live here |
| Local `.opencode/skills/oakscript/SKILL.md` | Only this coding agent's session | untracked local file, not part of the repo |

Nothing in this draft has been applied. Applying the fork-local block is a small source change; the upstream library change needs a separate contribution. No filing, commit or push without the user's explicit confirmation.
