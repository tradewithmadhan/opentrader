/*
 * Volume Histogram — volume bars on the main chart, pinned to the bottom of the price pane,
 * like the built-in Volume indicator (plot series only, no drawings).
 *
 * Normal plot() columns on a hidden scale (overlay:true, scale:scale.none, upstream #452,
 * app 0.6.2+) with declared scale_margins {top:0, bottom:0} (oakscriptjs 0.28.1, app 0.6.4+),
 * so the columns sit exactly on the pane's bottom edge. Draws every historical bar with no
 * drawing-count limit and auto-adjusts to the visible range like any plot series.
 * (The former Box mode — yloc.pane box drawings with a lookback cap — was removed once the
 * plot version could sit on the bottom edge; box drawings remain only in scripts that mix
 * price-scale content with a pane band, e.g. Meet Levels / OI Chain Profile.)
 *
 * A transparent spacer plot at a multiple of volume itself (display.pane) reserves the
 * hidden-scale range, keeping volume in the bottom band (multiplier 5 ≈ bottom fifth for
 * the tallest visible bar). The built-in Volume instead uses app-side own-scale margins
 * {top: 0.75, bottom: 0} with no spacer. Colours match the built-in Volume (teal up / red
 * down, or on previous close). Source symbol empty = chart volume; otherwise that symbol's
 * volume via request.security (colours and MA follow the source), same timeframe.
 * The MA line is always drawn (hide it in the study's style settings if unwanted).
 */
indicator("Volume Histogram", {
  shorttitle: "Vol Hist",
  overlay: true,
  scale: scale.none,
  // Hidden scale fills the pane (no default margins), so column bases sit on the bottom edge.
  scale_margins: { top: 0, bottom: 0 },
  precision: 0,
});

// Hardcoded like the built-in Volume (not inputs): spacer multiplier 4 (tallest visible bar at
// one quarter of pane height) and column transparency 50 — the built-in's own palette
// transparency — with its palette colours #26A69A (growing) / #EF5350 (falling).
const spacerMul = 4;
const transparency = 50;
const colorOnPrev = input.bool(false, "Color on Previous Close");
const maLen = input.int(20, "MA Length", { minval: 1, inline: "ma" });
const symbolInput = input.symbol("", "Source symbol", { tooltip: "Empty = chart symbol volume. Pick another symbol to display its volume here, aligned to chart bars (colours and MA follow that symbol)." });

// Empty symbol = chart volume; otherwise the source symbol's volume/open/close via request.security
// (same timeframe, aligned by time). Colours then follow the source symbol's own direction.
const sourceSymbol = symbolInput && symbolInput.trim() ? symbolInput : "";
let srcVolume = volume;
let volUp = colorOnPrev ? close.gt(close.offset(1)) : close.gte(open);
if (sourceSymbol) {
  const [sv, so, sc] = request.security(sourceSymbol, "", () => [volume, open, close], { ignore_invalid_symbol: true });
  srcVolume = sv;
  volUp = colorOnPrev ? sc.gt(sc.offset(1)) : sc.gte(so);
}
const volColor = color.when(volUp, color.new("#26A69A", transparency), color.new("#EF5350", transparency));
const volMA = ta.sma(srcVolume, maLen);

plot(srcVolume, "Volume", { style: plot.style_columns, color: volColor });
plot(volMA, "Volume MA", { color: "#2962FF", linewidth: 1 });
plot(srcVolume.mul(spacerMul), "Band spacer", {
  color: color.new(color.white, 100),
  display: display.pane,
  editable: false,
});
