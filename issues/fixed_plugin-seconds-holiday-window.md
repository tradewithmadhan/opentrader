# Bug report — for filing on deepentropy/opentrader

> **FIXED upstream** in `c9b5eb68 / 429` (issue #429), adopted in this fork. Kept for reference.

> **Filed** as [deepentropy/opentrader#429](https://github.com/deepentropy/opentrader/issues/429) on 29/11/2026 (approved by the user). Kept for reference; update this file if upstream fixes it.

Title of the issue: **Second-family charts ask for a wall-clock window that contains no session on weekends and holidays**

Paste everything below the line into the issue body.

---

### What I was trying to do

Open a seconds timeframe (5S) on a symbol served by a data plugin on a Sunday, and see the last trading session's second bars.

### What I saw

On 29/11/2026 the chart asked for `5S` bars over 27–29/11/2026. The plugin answered with no bars and the chart stayed empty. The plugin's own `data.bars` log showed the request it was given; it did not choose those dates.

### What happens today

- `src/data/datafeed.ts:85-92` defines the second-family lookbacks as trailing **calendar** days: `5S` 1 day, `10S`/`15S` 2, `30S`/`45S` 3.
- The seconds branch of `getBars` (`src/data/datafeed.ts:754-761`) calls `getSecondHistory(symbol, mult, second.days, adjusted)`. Its window ends at the current time.
- For a plugin symbol, `get_second_history` (`src-tauri/src/commands/history.rs:69-81`) delegates to `plugin::recent` → `read_recent` (`src-tauri/src/plugins/data.rs:799-832`). `read_recent` chooses trading days for `first`, but the actual `bars()` call still uses `to = now()`, and `reachable()` (`data.rs:745-754`) clamps `from` by `now - depth * 86400` — also wall-clock.
- Nothing shifts `to` to the close of the last trading session. On a weekend or holiday the requested range therefore contains no traded time, so the backend or plugin has nothing to return. Daily and minute charts do not have this problem in the same way because their lookbacks are much wider.

### What I'd like

When the current time is outside a session — weekend, exchange holiday, or after close — anchor the seconds window to the last trading session's close, so a `5S` chart shows that session's bars instead of an empty weekend. The session calendar already used to filter bars could provide the last session.

### Why it matters

A seconds chart opened on a Sunday or a holiday is empty and looks broken even though the source has second bars for the previous session. Users cannot tell "market closed" from "plugin not working".

### Additional context

- This is a request-window issue, not a plugin capability issue: the plugin declares `5S` (and the other second intervals) in `data.symbolInfo` and answers `data.bars` for whatever window the app sends.
- I added a plugin-side workaround that pages back through empty two-day chunks inside the requested window, but the correct place for the fix is the app's window selection.
- Relevant code: `src/data/datafeed.ts` (`SECOND_INTERVALS`, `getBars`), `src-tauri/src/commands/history.rs` (`get_second_history`), `src-tauri/src/plugins/data.rs` (`recent`, `read_recent`, `bars`, `reachable`).
