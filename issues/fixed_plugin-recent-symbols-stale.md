# Bug report — for filing on deepentropy/opentrader

> **FIXED upstream** in `1049d332 / 428` (issue #428), adopted in this fork. Kept for reference.

> **Filed** as [deepentropy/opentrader#428](https://github.com/deepentropy/opentrader/issues/428) on 29/11/2026 (approved by the user). Kept for reference; update this file if upstream fixes it.

Title of the issue: **Symbol search keeps a removed or disabled data plugin's recent symbols**

Paste everything below the line into the issue body.

---

### What I'm trying to do

Replace one data plugin with another that serves the same exchanges, then use symbol search. I expect symbols picked while the old plugin was active to stop appearing once that plugin is disabled, removed, or replaced.

### What happens today

Symbol search itself is live: every query asks the connected data plugins (`data.rs`, `search()`), and there is no backend search cache. The stale entries come from the **recent symbols** list:

- `src/data/recent-symbols.ts` stores recently picked symbols in KV under `ot:recent-symbols:search` (and a separate compare list). The empty-query, All-tab search shows those rows first (`src/window/header/symbol-search/search-model.ts`, `historyRows`).
- When a plugin disconnects or connects, `plugins/data.rs` `forget()` drops its cached symbol infos, unknown-symbol answers, recent bars and pages, and `fields::forget()` drops its instrument values. Nothing removes that plugin's symbols from the recent-symbols lists.
- The frontend session cache in `src/data/session/symbol-sessions.ts` (`resolved`, `pluginInfos`, `refused`) keeps entries for those symbols too, across plugin changes.

So after the old plugin is disabled or removed, its symbols are still offered at the top of search. They no longer resolve through a plugin, or they resolve through a different plugin that formats symbols differently, which looks like a broken search.

### What I'd like

When a plugin is disabled, removed, or its exchanges are handed to a different plugin, drop the recent-symbol entries (and cached sessions) for those exchanges. A symbol that can no longer be served should not be offered as a recent choice.

### Why it matters

Switching data providers is a normal operation. Recent symbols are the first thing shown in an empty search, so stale ones mislead the user and make the new plugin look broken. The same applies when a user simply disables a plugin while testing.

### Additional context

- Plugin-side workaround is not possible: the plugin API has no notification for clearing the app's recent-symbol list, and `data.symbolInfoChanged {}` only invalidates infos/unknown answers, not recent choices.
- Observed on OpenTrader 0.5.3 with two plugins serving overlapping exchanges; the app assigns each exchange to one plugin, so only the active one is asked, but the stale recent rows still come from the old one.
- Relevant code: `src/data/recent-symbols.ts`, `src/window/header/symbol-search/search-model.ts`, `src-tauri/src/plugins/data.rs` (`forget()`, `connected()`, `on_info_changed()`), `src/data/session/symbol-sessions.ts`.
