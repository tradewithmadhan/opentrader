/*
 * HTF Candles — higher-timeframe candles drawn over a lower-timeframe chart, aggregated from
 * the chart's own (lower-timeframe) bars — the VolPulseChart HTF overlay pattern (there: 1m
 * spot bars aggregated into epoch-aligned 5m/15m buckets; a completed candle spans its first
 * to last lower bar, the developing candle spans the full bucket width).
 *
 * One input only: the higher timeframe (default 5m). Each bucket becomes ONE candle: a filled
 * body box spanning first-to-last bar CENTRES (one-bar gap between candles, like VolPulseChart's
 * primitive) plus wicks drawn only outside the body — pale fill (22% opacity) with strong
 * wick/border (85%), green up / red down, hardcoded. Body darkness is proportional to the
 * bucket's same-direction share, anchored (toggle "Shade by same-direction %"): 50/50 mixed =
 * pale 22% opacity, 100% one-sided = solid, linear between (80% ≈ 69% opacity; off = all pale).
 * Buckets are epoch-aligned by bar time, which for 5m/15m aligns to the 9:15 IST session open
 * (13500s % 300/% 900 === 0). The developing (current) bucket is drawn at full bucket width —
 * extending past the last bar into the empty axis space — solid like the others, plus a dotted
 * last-price line at its current close extending right to the pane edge (like a real candle
 * series). On live ticks the forming chart bar updates the developing bucket every tick.
 *
 * Skipped entirely when the chart timeframe is not below the HTF timeframe (it would just
 * duplicate the chart's own candles). Hiding the chart's lower-timeframe candles is not
 * possible from a script; set the chart candle colours transparent manually for an HTF-only
 * view, as VolPulseChart's "hide 1-min" toggle does internally.
 *
 * No requests: pure aggregation of chart bars (full runs on live updates, like other drawing
 * indicators here; box/line counts cap the drawn history on very long loads).
 */
indicator("HTF Candles", { shorttitle: "HTF", overlay: true, precision: 2, max_boxes_count: 2000, max_lines_count: 2000 });

const htfTf = input.timeframe("5", "Higher timeframe", { tooltip: "Bucket size aggregated from the chart bars (e.g. 5 on a 1-minute chart). Skipped when the chart timeframe is not below it." });
const darkenStrong = input.bool(true, "Shade by same-direction %", { tooltip: "Body darkness anchored to the bucket's same-direction share: 50/50 mixed = pale (22% opacity), 100% one-sided = solid, linear between (80% ≈ 69% opacity). Off = all pale (transparency 78)." });

const bucketSecs = timeframe.in_seconds(htfTf);
const chartSecs = timeframe.in_seconds();
const slotsPerBucket = Math.max(1, Math.round(bucketSecs / chartSecs));

// VolPulseChart HTF styling: pale body fill (22% opacity) with strong wick/border (85%).
const UP = "#22C55E";
const DOWN = "#EF4444";
const BODY_TRANSP = 78;
const WICK_TRANSP = 15;

let buckets = []; // completed buckets: {bs, s, e, o, h, l, c}
let cur = null; // developing bucket being accumulated
let boxes = [];
let lines = [];

eachBar((c) => {
  if (c.i === 0) { buckets = []; cur = null; }
  const bs = Math.floor(c.time / bucketSecs) * bucketSecs;
  if (!cur || bs !== cur.bs) {
    if (cur) buckets.push(cur);
    cur = { bs, s: c.i, e: c.i, o: c.open, h: c.high, l: c.low, c: c.close, up: c.close >= c.open ? 1 : 0, dn: c.close >= c.open ? 0 : 1 };
  } else {
    cur.e = c.i;
    if (c.high > cur.h) cur.h = c.high;
    if (c.low < cur.l) cur.l = c.low;
    cur.c = c.close;
    if (c.close >= c.open) cur.up++; else cur.dn++;
  }
  if (c.get(barstate.islast) !== 1) return;
  for (const b of boxes) box.delete(b);
  for (const l of lines) line.delete(l);
  boxes = [];
  lines = [];
  if (chartSecs >= bucketSecs) return; // HTF must be above the chart timeframe

  const drawBucket = (b, developing) => {
    const eDraw = developing ? Math.max(b.e, b.s + slotsPerBucket - 1) : b.e;
    const up = b.c >= b.o;
    // Proportional shading, anchored: 50/50 mixed = pale 22% opacity (BODY_TRANSP), 100%
    // one-sided = solid, linear between (80% ≈ 69% opacity).
    const total = b.e - b.s + 1;
    const samePct = total > 0 ? Math.max(b.up, b.dn) / total : 0.5;
    const bodyTransp = darkenStrong ? Math.round(100 - (22 + Math.max(0, samePct - 0.5) * 156)) : BODY_TRANSP;
    const bodyCol = color.new(up ? UP : DOWN, bodyTransp);
    const wickCol = color.new(up ? UP : DOWN, WICK_TRANSP);
    // Body spans first-to-last bar CENTRES (like VolPulseChart's primitive), leaving a one-bar
    // gap between neighbouring candles instead of touching boxes.
    let top = Math.max(b.o, b.c);
    let bot = Math.min(b.o, b.c);
    if (top === bot) { const pad = syminfo.mintick / 2; top += pad; bot -= pad; }
    boxes.push(box.new(b.s + 0.5, top, eDraw + 0.5, bot, {
      xloc: xloc.bar_index, yloc: yloc.price, border_color: wickCol, border_width: 1,
      border_style: line.style_solid, bgcolor: bodyCol, // solid even for the developing candle; the last-price line marks it
    }));
    // Wicks only outside the body (upper/lower shadows), centred on the body — for the developing
    // bucket that is the centre of its full-width body, so the forming candle looks like a candle.
    const mid = (b.s + 0.5 + eDraw + 0.5) / 2;
    if (b.h > top) {
      lines.push(line.new(mid, b.h, mid, Math.min(b.h, top), {
        xloc: xloc.bar_index, yloc: yloc.price, color: wickCol, width: 1,
      }));
    }
    if (b.l < bot) {
      lines.push(line.new(mid, Math.max(b.l, bot), mid, b.l, {
        xloc: xloc.bar_index, yloc: yloc.price, color: wickCol, width: 1,
      }));
    }
  };
  for (const b of buckets) drawBucket(b, false);
  if (cur) {
    drawBucket(cur, true);
    // Last-price line for the developing HTF candle: dotted line at its current close extending
    // right from the candle body to the pane edge, like a real candle series' last-value line.
    const eDraw = Math.max(cur.e, cur.s + slotsPerBucket - 1);
    const up = cur.c >= cur.o;
    lines.push(line.new(c.i + 1, cur.c, c.i + 2, cur.c, { // always horizontal from the last bar, extending right
      xloc: xloc.bar_index, yloc: yloc.price, color: color.new(up ? UP : DOWN, WICK_TRANSP),
      width: 1, style: line.style_dotted, extend: extend.right,
    }));
  }
});
