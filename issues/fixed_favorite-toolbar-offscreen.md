# Draft — Favorite drawing tools toolbar can be dragged out of view with no in-app reset

Status: **FIXED UPSTREAM — issue https://github.com/deepentropy/opentrader/issues/456 closed, implemented in commit `da6e1736`** (synced into this fork as `505cc20`). Filed 11/12/2026 with the user's use case (15 starred tools, dragged toolbar out of view) and the recovery steps. Owner's note: the position is now kept in window coordinates and pulled back inside the window on show and on resize; a position saved by an earlier version (`{x,y}`) is ignored, so the toolbar starts at its dock at the top centre of the chart. No reset item was added — the bar always stays reachable. No PR/commit/push of this draft.

---

## Issue text (paste as a new bug report)

**Title:** Favorite drawing tools toolbar can be dragged out of view, with no way to bring it back

**Labels:** `bug`  **Area:** Drawings  **Importance:** I would use it regularly

### What happened

I dragged the Favorite drawing tools toolbar by its grip to another place on the screen and then could not find it again. The bar is still shown (the favorite tools are starred and "Show Favorite Drawing Tools Toolbar" is checked) and the position was saved as an offset in the app's settings, but nothing of the toolbar is visible where I expected it (the top centre of the chart).

I had to close the app and remove the saved position from `opentrader.json` to get it back.

### What you expected

The toolbar should stay reachable: either it should not be possible to drag it to a place where it is no longer visible, or the app should offer a simple way to bring it back to its default dock (a "Reset position" item in the toolbar's right-click menu or in the drawing-toolbar context menu). Reopening the app should not leave a toolbar parked outside the usable area.

### Steps to reproduce

1. Open a chart and star at least one drawing tool so the Favorite drawing tools toolbar appears at the top centre of the chart.
2. Drag the toolbar by its six-dot grip down and to the right, then release it.
3. Look for the toolbar on the chart and in the surrounding panels.
4. Close and reopen the app; the toolbar is still not in its original place.

### How often does it happen?

Sometimes — after moving the toolbar to a different part of the window.

### Where the chart's data comes from

Not chart related.

### Diagnostic info

*Fill this from Settings › About › Copy diagnostic info before filing.* The store file `opentrader.json` held:
`ot:favorite-tools-visible: true`, `ot:favorite-tools: [15 tool ids]`, `ot:favorite-tools-pos: {"x":340.44,"y":798.44}`.

### App version

*Fill from Settings › About.* Source tree at draft time: 0.6.3.

### Screenshots or video

*Attach a screenshot of the whole app window with the toolbar missing and the chart symbol/interval visible.*

### Performance problems only

Leave empty.

### Script source (if a script is involved)

Leave empty.

### Anything else

After removing only the saved position key from the store file and restarting, the toolbar appeared back at the top centre of the chart. The rest of the settings were untouched.

Guess (one line): the saved offset is relative to the toolbar's `offsetParent`, so a position that was visible when it was dragged can land outside the visible area after a window/monitor change.

---

## Internal notes (do not paste into the issue)

- `src/window/drawings/favorite-tools.ts`: `POS_KEY = "ot:favorite-tools-pos"`, `loadPos()` returns the saved `{x,y}`; `setFavoritesToolbarPos()` persists it; comment at `FavoritesToolbar.tsx:37-40` says reset is not exposed.
- `src/window/drawings/FavoritesToolbar.tsx`: `clampPos()` clamps to `window.innerWidth/innerHeight` minus the `offsetParent`'s viewport offset, with the top pinned to the header; that limit is only applied while dragging, not when restoring a saved position.
- `src/styles/selected-toolbar.css`: default dock `top: 6px; left: 50%; transform: translateX(-50%)`.
- Local action taken: closed the app, backed up `C:\Users\91888\AppData\Roaming\com.opentrader.app\opentrader.json` to `.bak-fav-pos`, removed only `ot:favorite-tools-pos`, verified 159 → 158 keys with all others unchanged. The user should reopen the app to see the toolbar back at the dock.
- The request is small: clamp the restored offset to the visible area on load/window resize, and add a "Reset position" action that clears the key. Keep it as one bug report (one problem: the toolbar becomes unreachable).
