# Upstream draft — oakscriptJS: add a live-chart performance reference to the shipped agent guide

Status: **FIXED UPSTREAM — issue https://github.com/deepentropy/oakscriptJS/issues/220 closed, implemented in commit `feadb4d`** (`skills/oakscript/reference/performance.md`, linked from SKILL.md, rule 11 updated; shipped in oakscriptjs 0.26.3). Filed 07/12/2026 against installed `oakscriptjs` 0.26.2; no PR/commit/push from this fork. The upstream page is authoritative — our §4a draft must not be applied instead. Corrections from the owner: arrays + `seriesOf()` from a loop are themselves a full-run reason (use one `eachBar()` per output with its own `persist()`); `request.security` is not resumed yet (#201); `c.i === c.n - 1` / `last_bar_index` force full runs (use `c.get(barstate.islast) === 1`); drawings in one block, plus objects at top level *before* the first block, while a drawing call at top level after a block is a full run. Follow-ups found upstream: #221, #222, #203.

The detailed analysis and the full text of the proposed guide file are in `issues/script-cpu-and-mcp-guidance.md`, sections 3–4a. This file is the ready-to-paste issue and PR text.

---

## A. Issue text (paste as a new feature request)

**Title:** Agent guide: add a live-chart performance reference so agents write resumable scripts

**Labels:** `documentation` (if available), otherwise `enhancement`

**Body:**

### What do you want to do?

I want an AI coding agent that follows the guide shipped with `oakscriptjs` to write scripts that stay cheap on a **live, ticking chart**. Today the guide teaches correctness thoroughly but says almost nothing about calculation cost: rule 11 of `skills/oakscript/SKILL.md` only says "Self-contained and fast … avoid nested loops over all bars", and the `live updates:` line that `oakscript check` prints is described in one paragraph of `reference/check.md`. There is no single place that tells an agent which script choices make a host recalculate the whole history on every tick.

The library already has the information — `reference/script-structure.md` explains `persist()` and that a `let` or array mutated outside `eachBar()` (or a `persist` box read outside it) forces a full run; `reference/check.md` explains that the `live updates:` line reports `resumed` vs `full runs` with the reason. What is missing is a short, agent-facing page that collects these into a checklist and makes `resumed` the default goal.

### Proposed behaviour

Add `skills/oakscript/reference/performance.md` to the package's agent guide, link it from the Reference list in `skills/oakscript/SKILL.md`, and extend rule 11 ("Self-contained and fast") with one sentence pointing at it.

The page should teach, in this order:

1. **Check first:** run `npx oakscript check script.js` and read the `live updates:` line — `resumed` means only the newest bars are calculated on a tick; `full runs` names the reason. Fix the reason before optimizing anything else.
2. **Use the script-API format** (`indicator()` / `strategy()`, `ta`, `eachBar`) rather than a source that exports `calculate(bars, inputs, chart)` — a host running `createScriptRun` can only resume the former.
3. **Keep per-bar state in `persist()` boxes**, declare them at the top level and read/write `.value` in one `eachBar()` callback. A `let` or array mutated outside the callback, a `persist` box read outside it, or drawings created in two separate blocks is a full-run reason. Give each output its own `eachBar()` and read sibling outputs with `c.get()`; several outputs from one loop go into arrays declared before it and back into Series with `seriesOf(array)`.
4. **Compute Series before the bar loop** (`ta.*`, `.add`, `.gt`, `.iff`, `.offset`), then read plain numbers inside with `c.get(series)` / `c.get(series, k)`. A `ta.*` call inside a callback throws.
5. **Use Series methods, not JS operators on a Series** (`close.sub(open)`, `a.gt(b)`, `cond.iff(x, y)`, `x.offset(1)`); a Series used as a JS boolean is silently true.
6. **Bound the work per bar:** history access reaches at most 5000 bars; avoid nested loops over all bars, repeated full-history scans inside a callback, and a fresh object/array/string per bar when a number or reused box will do.
7. **Data from other timeframes/symbols:** compute the expression inside `request.security` (`request.security("", "D", () => ta.ema(close, 20))`, never `() => myEma`); request only the timeframes and symbols actually used.
8. **Drawings:** create them only on the bars that need them and keep all creations of one kind in a single bar loop.
9. **After a change:** re-run `oakscript check` (exit 0, or 2 with warnings read), confirm `live updates: resumed`, and for a port use `--export` to confirm the values are unchanged.

A short, real ```js example using `persist()` belongs on the page (the exact draft is linked below). This is **documentation only** — no change to the runtime, `checkScript` or the API.

### Where should it appear?

In `skills/oakscript/` of this library, next to `reference/script-structure.md` and `reference/check.md`. That folder ships inside the npm package and is what coding agents read (for example, OpenTrader bundles these files into its MCP guide resources), so the change reaches every agent using the installed version without any app-side change.

### Why it matters

An agent that ignores those points can produce a script that gives correct values but recalculates every bar on every live tick — high CPU/battery use on a chart, and a shorter path to the host's run limit. The guide is the one place we can prevent that at authoring time; `oakscript check` already reports the cause after the fact.

### Workarounds today

Reading `reference/script-structure.md` and `reference/check.md` separately, then remembering to ask for the `live updates:` line after every compile. Agents that only read `SKILL.md` miss it.

### Anything else

I can send this as a PR: new `skills/oakscript/reference/performance.md`, one Reference link and one rule-11 sentence in `SKILL.md`. Draft text: `issues/script-cpu-and-mcp-guidance.md` §4a in the OpenTrader fork. Every ```js example would be written to run under `tests/skills/examples.test.ts`.

---

## B. PR text (paste when opening the PR)

**Title:** docs(skills): add a live-chart performance reference to the OakScript agent guide

**Base:** `main`  **Head:** `docs/live-chart-performance-guide`

**Description:**

### Summary

Agents that follow the shipped guide write correct scripts but have no guidance on live-chart calculation cost. `oakscript check` already reports `live updates: resumed / full runs` with the reason, and `script-structure.md` documents `persist()` and full-run causes, but `SKILL.md` only warns against nested loops (rule 11). This adds one short, agent-facing page that collects those rules and makes `resumed` the goal.

### Changes

- **New** `skills/oakscript/reference/performance.md`: check the `live updates:` line first; script-API format vs `calculate()`; `persist()` state in one `eachBar()`; Series before the loop; Series methods instead of JS operators; bounded history and loops; `request.security` expressions and drawings; re-check with `oakscript check` / `--export` for ports. Includes a runnable ```js example.
- **`skills/oakscript/SKILL.md`**: extend rule 11 with one sentence about live updates and point to the new page; add it to the Reference list.

### Why

A script that mutates a `let` outside `eachBar()`, exports `calculate()`, or creates drawings in two blocks gives the same numbers but makes a host with `createScriptRun` recalculate the whole history on every live tick. That costs CPU on each tick and moves the script toward the host's run limit. This is a documentation-only change — no API, runtime or checker behaviour changes.

### Test plan

- `npm test` (includes `tests/skills/examples.test.ts`, which executes every ```js block in the guide).
- `npx oakscript check` on the new example: exit code 0, `live updates: resumed`.
- `npm run typecheck` and `npm run check:package`.

### Checklist

- [ ] One problem/request per PR
- [ ] Guide examples run and are checked in `tests/skills/`
- [ ] `docs/guide.md` / `docs/inventory.md` untouched (no API change)
- [ ] No version bump needed (documentation only)

---

## C. Why this is a new issue in `oakscriptJS`, not a comment on opentrader #249

I read `https://github.com/deepentropy/opentrader/issues/249`. It is the wrong place for this request, for two reasons:

1. **The CPU comparison is already reported there.** On 02/12/2026 `tradewithmadhan` posted the exact case — built-in Pivot Points Standard vs the same logic saved as a custom indicator, with Task Manager figures. The owner reproduced it and fixed it in `f293cb5` ("User scripts and strategies: no endless recalculation from the clock in the chart context", shipped in the next release). The same fix is in this fork as the ported commits `e284d653` (user scripts) and `d763b28e` (built-in studies). The owner also stated that custom-indicator live updates already calculate only the newest bars when the script allows it, and that the script editor says when a full recalculation is needed. Posting that again would be a duplicate of a fixed bug.
2. **This request is about documentation in a different repo.** The guide lives in `deepentropy/oakscriptJS`, not `deepentropy/opentrader`, and issue #249 is about app CPU behaviour, not about what the agent guide teaches.

So: file this as a **new issue in `deepentropy/oakscriptJS`**. If the user still sees high CPU on a build containing `f293cb5`, the right move is a comment **on #249** with the Task Manager figures, OpenTrader version, setup details the owner asked for — not a new issue.

## D. Notes before sending

- The issue asks for a docs change only; if upstream prefers the content folded into `script-structure.md` / `check.md` instead of a new file, the section order in §A still applies — file name is a presentation detail.
- I could not check for an existing upstream issue (web search returned HTTP 402 here). Search `deepentropy/oakscriptJS` issues for "performance", "live updates", "persist" before filing; if one exists, add a comment there instead.
- Per the repo's rules, filing the issue or opening the PR needs your explicit confirmation. Nothing has been sent.
