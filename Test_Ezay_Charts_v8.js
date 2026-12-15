/*
 * Test Ezay Charts v8 — copy of Option Side Switcher (CE↔PE), extended with chain info.
 *
 * Draws the opposite side on an option chart: CE → PE, PE → CE. The chart symbol decides which contract is
 * requested. Blue-based candles mark an opposite call, red-based an opposite put; the Show Opposite Side input
 * switches between those candles and a plain line of the opposite close.
 *
 * A bottom band (toggle "Volume", with the Combined / CE-PE mode dropdown beside it) shows this strike's combined CE+PE
 * volume — chart volume plus the opposite side's volume from the same request — as filled
 * yloc.pane boxes from the pane bottom for the current trading day only, coloured like volume
 * (teal up / red down by the chart candle, edges in the chart background colour). Mode
 * "CE / PE separate" (like Meet Levels) instead draws CE volume up from the band centre
 * (red) and PE volume down (green).
 *
 * CombinedExt tagged signals (toggles "Show CombinedExt support" / "Show CombinedExt cross",
 * same inline row), ported from
 * _cp_tagged_signals (blueprints/madhan.py) against close-based Combined Extrinsic: CE-X =
 * CE crossover up after below-context (8/10 strict-below, none of prev 2 above), CE-S = CE
 * support (touch of the level within 5 bars after above-context 5/10, close above the touch
 * high); PE-X/PE-S mirror. CE evaluated first; a side counts only while dominant (its close
 * above the other side's). CE labels below the candle (red), PE above (green).
 * The "OI line (bottom)" / "OI top bar" toggles (own inline row below Volume/Mode) add this strike's CE/PE open interest
 * (1m _OI tuple requests, like OI Chain Profile): a VolPulse-style divergent OI-change
 * histogram in a top band (up = PE increases + CE decreases, down = CE increases + PE
 * decreases) plus CE/PE OI level lines in the bottom band on one baseline auto-scaled to
 * the day's range — current trading day only, same hardcoded styling as OI Chain Profile.
 *
 * A top-right table shows the call symbol, the put symbol, the strike and the root index. The root index's
 * candles are requested from NSE_INDEX:<root> so its latest close can be shown too. The strike and the
 * current side come from the symbol's description when it has one ("NIFTY 25900 PE 25-NOV-26"), with the
 * ticker as the fallback (exchange prefix, expiry token, strike, CE/PE). Intrinsic/extrinsic levels are
 * green-based for calls and red-based for puts; each is drawn as a candle whose open is the open-based value
 * and whose close is the close-based value.
 */

indicator("Test Ezay Charts v8", { shorttitle: "Test Ezay Charts v8", overlay: true, precision: 2, max_boxes_count: 3000, max_labels_count: 100, max_lines_count: 2000 });

const show = input.bool(false, "Show Opposite Side");
const showInfo = input.bool(true, "Show Chain Info");
// Each derived level is opt-in and drawn as a candle: open-based value as its open, close-based as its close.
const showCallIntrinsic = input.bool(true, "Call Intrinsic", { inline: "call" });
const showCallExtrinsic = input.bool(false, "Call Extrinsic", { inline: "call" });
const showPutIntrinsic = input.bool(true, "Put Intrinsic", { inline: "put" });
const showPutExtrinsic = input.bool(false, "Put Extrinsic", { inline: "put" });
const showCombinedExtrinsic = input.bool(true, "Comb Extrinsic", { inline: "combined" });
const showCombinedPremium = input.bool(false, "Comb Premium", { inline: "combined" });
const showLLP = input.bool(true, "LLP", { inline: "combined", tooltip: "Today's lowest low of combined premium (resets each trading day)." });
const showCombinedVol = input.bool(true, "Volume", { inline: "vol", tooltip: "Bottom band: combined CE+PE volume of this strike (chart volume + opposite side volume), filled boxes from the pane bottom for the current trading day only, coloured like volume (teal up / red down by the chart candle). yloc.pane band; price scale unaffected." });
const combinedVolMode = input.string("CE / PE separate", "Mode", { inline: "vol", options: ["Combined", "CE / PE separate"], tooltip: "Combined = CE+PE volume filled from the pane bottom (teal/red by candle). CE / PE separate (like Meet Levels): CE volume up from the band centre (red), PE volume down (green)." });
const showOiLines = input.bool(true, "OI line (bottom)", { inline: "oi", tooltip: "Bottom band: this strike's CE/PE OI level lines (1m _OI data, current trading day only), auto-scaled to the day's range. Same style as OI Chain Profile." });
const showOiTopBar = input.bool(true, "OI top bar", { inline: "oi", tooltip: "Top band: VolPulse-style divergent OI-change histogram for this strike (up = PE increases + CE decreases, down = CE increases + PE decreases), current trading day only." });
const showExtSupport = input.bool(true, "Show CombinedExt support", { inline: "extcross", tooltip: "CE-S / PE-S support labels: close above Combined Extrinsic after a level touch within 5 bars (above-context, break of the touch high)." });
const showExtCross = input.bool(true, "Show CombinedExt cross", { inline: "extcross", tooltip: "CE-X / PE-X crossover labels: this strike's CE close (below candle) or PE close (above candle) crosses above Combined Extrinsic (close-based) after below-context." });
const levelTransparency = input.int(50, "Transparency (%)", { minval: 0, maxval: 100, step: 5, tooltip: "Applied to level candles, opposite candles, and opposite line." });

const naSeries = eachBar(() => NaN);

let o = naSeries;
let h = naSeries;
let l = naSeries;
let c = naSeries;
let oppVol = naSeries; // opposite side's volume (same tuple request as its OHLC)
let ceOiLow = null; // CE_OI 1m tuple [day_first, day_high, day_low, bar_oi, day_last], field-major
let peOiLow = null; // PE_OI 1m tuple, same fields

let tickerid = "";
let description = "";
let prefix = "NFO";
try {
  tickerid = syminfo.tickerid || "";
  description = syminfo.description || "";
  prefix = syminfo.prefix || (tickerid.includes(":") ? tickerid.split(":")[0] : "NFO");
} catch {}

let target = tickerid;
let isOption = false;
if (tickerid) {
  if (tickerid.includes("CE")) {
    target = tickerid.replace("CE", "PE");
    isOption = true;
  } else if (tickerid.includes("PE")) {
    target = tickerid.replace("PE", "CE");
    isOption = true;
  }
}

// --- Chain details: description first, ticker as the fallback -------------------------------
let root = "";
let expiry = "";
let strike = NaN;
let side = "";

const fromDescription = /^([A-Z0-9]+)\s+(\d+(?:\.\d+)?)\s+(CE|PE)\b/i.exec(description);
if (fromDescription) {
  root = fromDescription[1];
  strike = Number(fromDescription[2]);
  side = fromDescription[3].toUpperCase();
}
// The expiry token lives in the ticker: NFO:NIFTY26D0125900PE -> NIFTY / 26D01 / 25900 / PE. Cut away the
// known strike and side so an expiry that ends in digits keeps all of them.
const tickerBody = tickerid.includes(":") ? tickerid.slice(tickerid.indexOf(":") + 1) : tickerid;
const upper = tickerBody.toUpperCase();
const tickerSide = /CE$|PE$/.exec(upper)?.[0] ?? "";
const withoutSide = tickerSide ? upper.slice(0, -tickerSide.length) : upper;
if (!root) root = /^[A-Z]+/.exec(upper)?.[0] ?? "";
if (!Number.isFinite(strike)) {
  const m = /(\d{4,6})$/.exec(withoutSide.slice(root.length));
  if (m) strike = Number(m[1]);
}
if (!side) side = tickerSide;
if (root && Number.isFinite(strike)) {
  const digits = String(strike);
  const afterRoot = withoutSide.slice(root.length);
  expiry = afterRoot.slice(0, Math.max(0, afterRoot.length - digits.length));
}

const callSymbol = root && Number.isFinite(strike) ? `${prefix}:${root}${expiry}${strike}CE` : "na";
const putSymbol = root && Number.isFinite(strike) ? `${prefix}:${root}${expiry}${strike}PE` : "na";
const rootIndex = root ? `NSE_INDEX:${root}` : "";
// The index's candles are read for the table's root-index row (its latest close).
const indexClose = rootIndex ? request.security(rootIndex, "", () => close, { ignore_invalid_symbol: true }) : naSeries;
const indexOpen = rootIndex ? request.security(rootIndex, "", () => open, { ignore_invalid_symbol: true }) : naSeries;

// Always read the opposite side: the level candles need its OHLC even when its own candles are hidden.
if (isOption) {
  const res = request.security(target, "", () => [open, high, low, close, volume]);
  o = res[0];
  h = res[1];
  l = res[2];
  c = res[3];
  oppVol = res[4];
}

// This strike's CE/PE open interest at 1 minute (like OI Chain Profile), for the OI bands below.
if (isOption && callSymbol !== "na" && putSymbol !== "na") {
  ceOiLow = request.security_lower_tf(callSymbol + "_OI", "1", () => [open, high, low, close, volume], { ignore_invalid_symbol: true });
  peOiLow = request.security_lower_tf(putSymbol + "_OI", "1", () => [open, high, low, close, volume], { ignore_invalid_symbol: true });
}

const up = c.gte(o);

// Call close = the opposite CE when the chart is a PE (and vice versa); the chart's own close is the near side.
const callClose = side === "CE" ? close : c;
const putClose = side === "PE" ? close : c;
const strikeVal = Number.isFinite(strike) ? strike : NaN;
const callIntrinsic = math.max(indexClose.sub(strikeVal), 0);
const callExtrinsic = callClose.sub(callIntrinsic);
const putIntrinsic = math.max(indexClose.neg().add(strikeVal), 0);
const putExtrinsic = putClose.sub(putIntrinsic);
const combinedExtrinsic = callExtrinsic.add(putExtrinsic);
const combinedPremium = callClose.add(putClose);

// The same chain from the bars' opens, so every level can be drawn as a candle (open-based open, close-based close).
const callOpen = side === "CE" ? open : o;
const putOpen = side === "PE" ? open : o;
const callIntrinsicOpen = math.max(indexOpen.sub(strikeVal), 0);
const callExtrinsicOpen = callOpen.sub(callIntrinsicOpen);
const putIntrinsicOpen = math.max(indexOpen.neg().add(strikeVal), 0);
const putExtrinsicOpen = putOpen.sub(putIntrinsicOpen);
const combinedExtrinsicOpen = callExtrinsicOpen.add(putExtrinsicOpen);
const combinedPremiumOpen = callOpen.add(putOpen);
// Combined CE+PE volume of this strike: chart (near) volume plus the opposite side's volume.
// Per-side volumes for the CE / PE separate mode (near side is the chart's own CE or PE).
const combinedVol = isOption ? volume.add(oppVol) : naSeries;
const ceVol = side === "CE" ? volume : oppVol;
const peVol = side === "PE" ? volume : oppVol;
const volUp = close.gte(open);
const combinedPremiumLow = math.min(combinedPremiumOpen, combinedPremium);
// LLP is the current trading day's lowest low, not a running low from earlier days.
const newDay = timeframe.change("D");
const llp = eachBar((c) => {
  const v = c.get(combinedPremiumLow);
  if (!Number.isFinite(v)) return c.prev(1);
  if (c.get(newDay) === 1) return v;
  const p = c.prev(1);
  return Number.isFinite(p) ? Math.min(p, v) : v;
});

/** One level candle. The plotcandle call stays unconditional for the app's compile-time registration; the toggle
 * swaps in an all-NaN series. Two shades of the level's colour family mark up and down candles. */
const levelCandle = (title, openValue, closeValue, upCol, downCol, enabled) => {
  const cOpen = enabled ? openValue : naSeries;
  const cClose = enabled ? closeValue : naSeries;
  const cHigh = enabled ? math.max(openValue, closeValue) : naSeries;
  const cLow = enabled ? math.min(openValue, closeValue) : naSeries;
  const col = color.when(cClose.gte(cOpen), color.new(upCol, levelTransparency), color.new(downCol, levelTransparency));
  plotcandle(cOpen, cHigh, cLow, cClose, title, { color: col, wickcolor: col, bordercolor: col });
};

// Call levels are green-based, put levels red-based; the two combined levels keep their own colour families.
// Light for upside, dark for downside.
levelCandle("Call Intrinsic", callIntrinsicOpen, callIntrinsic, "#81C784", "#4CAF50", showCallIntrinsic);
levelCandle("Call Extrinsic", callExtrinsicOpen, callExtrinsic, "#81C784", "#4CAF50", showCallExtrinsic);
levelCandle("Put Intrinsic", putIntrinsicOpen, putIntrinsic, "#FF8A80", "#F23645", showPutIntrinsic);
levelCandle("Put Extrinsic", putExtrinsicOpen, putExtrinsic, "#FF8A80", "#F23645", showPutExtrinsic);
levelCandle("Combined Extrinsic", combinedExtrinsicOpen, combinedExtrinsic, "#FFCC80", "#FF9800", showCombinedExtrinsic);
levelCandle("Combined Premium", combinedPremiumOpen, combinedPremium, "#82B1FF", "#2962FF", showCombinedPremium);

// The opposite side's family: a CE is blue-based, a PE red-based. Two shades mark up and down candles.
const oppositeIsCall = side === "PE";
const oppositeUp = oppositeIsCall ? "#82B1FF" : "#FF8A80";
const oppositeDown = oppositeIsCall ? "#2962FF" : "#F23645";

// Unconditional declarations: skipping one at runtime would shift the output slots of the other drawings.
// On = opposite candles; off = a plain line of the opposite close, so its move stays visible.
// The line colour is syminfo-derived (blue for an opposite call, red for an opposite put) and is
// passed as a per-bar colour array from this chart's run, so the declaration dry run (placeholder
// symbol, no CE/PE side) cannot bake the wrong colour into the plot (#454; also fixed app-side in
// 0.6.4 — a manual Style-tab colour, if set, still wins over both).
const sideOpen = show ? o : naSeries;
const sideHigh = show ? h : naSeries;
const sideLow = show ? l : naSeries;
const sideClose = show ? c : naSeries;
const sideColor = color.when(up, color.new(oppositeUp, levelTransparency), color.new(oppositeDown, levelTransparency));
plotcandle(sideOpen, sideHigh, sideLow, sideClose, "Opposite Side Candles", { color: sideColor, wickcolor: sideColor, bordercolor: sideColor });
const oppositeLineColors = c.toArray().map(() => color.new(oppositeIsCall ? "#2962FF" : "#F23645", levelTransparency)); // same transparency as the level/opposite candles
plot(show ? naSeries : c, "Opposite Line", { color: oppositeLineColors, linewidth: 1, style: plot.style_linebr });
plot(showLLP ? llp : naSeries, "LLP", { color: color.new("#2962FF", 0), linewidth: 1, style: plot.style_linebr });

// CombinedExt tagged signals (port of _cp_tagged_signals in blueprints/madhan.py, tunables
// hardcoded: TOL 0%, K_ABOVE 5, TOUCH_WIN 5, BULL_ONLY off, NEED_HIGH on, ALLOW_DIP on,
// K_BELOW 8, SPAN 10, STRICT on, X cooldown 3 bars). Per side, CE evaluated first:
//  -X crossover: close was at/below Combined Extrinsic, now above it, with below-context
//     (>=8 of the previous 10 candles strictly below the level, none of the previous 2 above).
//  -S support: close above the level after a touch within 5 bars (low at/below the level with
//     above-context: >=5 of previous 10 strictly above, none of previous 2 below) and, for an
//     older touch, close above that touch candle's high. A touch consumed by an -S cannot reuse.
// Dominance: the side only counts while its close is above the other side's close.
// Codes: 1=CE-X, 2=CE-S (below candle, red), 3=PE-X, 4=PE-S (above candle, green).
const ceO = side === "CE" ? open : o;
const ceH = side === "CE" ? high : h;
const ceL = side === "CE" ? low : l;
const peO = side === "PE" ? open : o;
const peH = side === "PE" ? high : h;
const peL = side === "PE" ? low : l;
const ceAboveS = math.min(ceO, ceH, ceL, callClose).gt(combinedExtrinsic);
const ceBelowS = math.max(ceO, ceH, ceL, callClose).lt(combinedExtrinsic);
const peAboveS = math.min(peO, peH, peL, putClose).gt(combinedExtrinsic);
const peBelowS = math.max(peO, peH, peL, putClose).lt(combinedExtrinsic);
const cntPrev10 = (s) => s.offset(1).add(s.offset(2)).add(s.offset(3)).add(s.offset(4)).add(s.offset(5))
  .add(s.offset(6)).add(s.offset(7)).add(s.offset(8)).add(s.offset(9)).add(s.offset(10));
const ctxAboveOf = (aboveS, belowS) =>
  cntPrev10(aboveS).gte(5).and(belowS.offset(1).eq(0)).and(belowS.offset(2).eq(0));
const ctxBelowOf = (aboveS, belowS) =>
  cntPrev10(belowS).gte(8).and(aboveS.offset(1).eq(0)).and(aboveS.offset(2).eq(0));
const ceTouchS = ceL.lte(combinedExtrinsic).and(ctxAboveOf(ceAboveS, ceBelowS));
const peTouchS = peL.lte(combinedExtrinsic).and(ctxAboveOf(peAboveS, peBelowS));
const ceCtxBelowS = ctxBelowOf(ceAboveS, ceBelowS);
const peCtxBelowS = ctxBelowOf(peAboveS, peBelowS);

const cpStateCe = { used: -1, lastX: -9 };
const cpStatePe = { used: -1, lastX: -9 };
// Returns 1 (-X) or 2 (-S) for one side at the current bar, 0 = none. Mirrors the Python exactly
// (ALLOW_DIP on: no hold check between touch and signal; BULL_ONLY off: no bullish-close requirement).
const cpEvalSide = (c, closeS, otherCloseS, highS, touchS, ctxBelowS, st) => {
  const lvl = c.get(combinedExtrinsic);
  const cl = c.get(closeS);
  const other = c.get(otherCloseS);
  if (!Number.isFinite(cl) || !Number.isFinite(lvl) || !Number.isFinite(other) || !(cl > other)) return 0;
  if (cl > lvl) {
    for (let t = c.i; t >= Math.max(c.i - 4, 0); t--) {
      if (t <= st.used) continue;
      if (c.get(touchS, c.i - t) !== 1) continue; // get() offset = bars ago, not absolute index
      if (t < c.i && !(cl > c.get(highS, c.i - t))) continue;
      st.used = c.i;
      return 2;
    }
    const prevCl = c.get(closeS, 1);
    const prevLvl = c.get(combinedExtrinsic, 1);
    if (Number.isFinite(prevCl) && prevCl <= prevLvl && c.i - st.lastX >= 3 && c.get(ctxBelowS) === 1) {
      st.lastX = c.i;
      return 1;
    }
  }
  return 0;
};
const extSignal = eachBar((c) => {
  if (c.i === 0) { cpStateCe.used = -1; cpStateCe.lastX = -9; cpStatePe.used = -1; cpStatePe.lastX = -9; }
  if (!isOption) return 0;
  const ceCode = cpEvalSide(c, callClose, putClose, ceH, ceTouchS, ceCtxBelowS, cpStateCe);
  if (ceCode !== 0) return ceCode; // CE first: 1=CE-X, 2=CE-S
  const peCode = cpEvalSide(c, putClose, callClose, peH, peTouchS, peCtxBelowS, cpStatePe);
  return peCode === 2 ? 4 : peCode === 1 ? 3 : 0; // 3=PE-X, 4=PE-S
});
const extGate = (code, on) => extSignal.eq(code).mul(on ? 1 : 0);
plotshape(extGate(1, showExtCross), "CE-X", {
  style: shape.labelup, location: location.belowbar, color: "#FFEB3B", text: "CE-X", textcolor: "#000000", size: size.small,
});
plotshape(extGate(2, showExtSupport), "CE-S", {
  style: shape.labelup, location: location.belowbar, color: "#FFEB3B", text: "CE-S", textcolor: "#000000", size: size.small,
});
plotshape(extGate(3, showExtCross), "PE-X", {
  style: shape.labeldown, location: location.abovebar, color: "#FFEB3B", text: "PE-X", textcolor: "#000000", size: size.small,
});
plotshape(extGate(4, showExtSupport), "PE-S", {
  style: shape.labeldown, location: location.abovebar, color: "#FFEB3B", text: "PE-S", textcolor: "#000000", size: size.small,
});

// --- Combined volume bottom band --------------------------------------------------------------
// Filled yloc.pane boxes from the pane bottom (12% band, coloured like volume, edges in the chart
// background colour like Meet Levels' sum boxes), scaled to the current day's maximum. Drawings
// keep this separate from the price scale (a hidden-scale plot would crush the price candles).
const combinedVolTransparency = 20; // hardcoded darker than the level transparency, like Volume/Meet sums
let volBoxes = [];
let oiBoxLines = [];
let volDayStart = -1;
// Per-bar CE/PE OI of this strike (last 1m bar_oi in the chart bar) and VolPulse-style changes.
let ceOiOut = [], peOiOut = [], oiUpOut = [], oiDownOut = [];
let prevCeOI = NaN, prevPeOI = NaN;
eachBar((c) => {
  if (c.get(newDay) === 1 || volDayStart < 0) {
    volDayStart = c.i;
  }
  if (c.i === 0) { ceOiOut = []; peOiOut = []; oiUpOut = []; oiDownOut = []; prevCeOI = NaN; prevPeOI = NaN; }
  // Track this strike's CE/PE OI levels and per-bar changes (field [3] = bar_oi, field-major).
  {
    let curCeOI = NaN, curPeOi = NaN;
    if ((showOiTopBar || showOiLines) && ceOiLow) {
      for (const v of ceOiLow[3]?.[c.i] ?? []) if (Number.isFinite(v)) curCeOI = v;
      for (const v of peOiLow[3]?.[c.i] ?? []) if (Number.isFinite(v)) curPeOi = v;
    }
    ceOiOut.push(curCeOI);
    peOiOut.push(curPeOi);
    const ceChg = Number.isFinite(curCeOI) && Number.isFinite(prevCeOI) ? curCeOI - prevCeOI : NaN;
    const peChg = Number.isFinite(curPeOi) && Number.isFinite(prevPeOI) ? curPeOi - prevPeOI : NaN;
    if (Number.isFinite(ceChg) || Number.isFinite(peChg)) {
      oiUpOut.push(Math.max(peChg, 0) + Math.max(-ceChg, 0));
      oiDownOut.push(Math.max(ceChg, 0) + Math.max(-peChg, 0));
    } else {
      oiUpOut.push(NaN);
      oiDownOut.push(NaN);
    }
    if (Number.isFinite(curCeOI)) prevCeOI = curCeOI;
    if (Number.isFinite(curPeOi)) prevPeOI = curPeOi;
  }
  if (c.get(barstate.islast) !== 1) return;
  for (const b of volBoxes) box.delete(b);
  volBoxes = [];
  for (const l of oiBoxLines) line.delete(l);
  oiBoxLines = [];

  // OI bands for this strike (current trading day only): top VolPulse-style divergent change
  // histogram (15% band, up = PE increases + CE decreases green, down = CE increases + PE
  // decreases red, bg-colour edges) + bottom CE/PE OI level lines on one baseline auto-scaled
  // to the day's min..max (12% band). Hardcoded styling 20% transparency, like OI Chain Profile.
  if ((showOiTopBar || showOiLines) && isOption) {
    const n = ceOiOut.length;
    const startIdx = volDayStart;
    const halfTop = 15 / 2;
    const centreTop = 100 - halfTop;
    let mxChg = 0, mxLvl = 0, mnLvl = Infinity;
    for (let j = startIdx; j < n; j++) {
      if (Number.isFinite(oiUpOut[j])) mxChg = Math.max(mxChg, oiUpOut[j]);
      if (Number.isFinite(oiDownOut[j])) mxChg = Math.max(mxChg, oiDownOut[j]);
      if (Number.isFinite(ceOiOut[j])) { mxLvl = Math.max(mxLvl, ceOiOut[j]); mnLvl = Math.min(mnLvl, ceOiOut[j]); }
      if (Number.isFinite(peOiOut[j])) { mxLvl = Math.max(mxLvl, peOiOut[j]); mnLvl = Math.min(mnLvl, peOiOut[j]); }
    }
    if (showOiTopBar && mxChg > 0) {
      for (let j = startIdx; j < n; j++) {
        const x0 = c.i - (n - 1 - j);
        if (Number.isFinite(oiUpOut[j]) && oiUpOut[j] > 0) {
          volBoxes.push(box.new(x0, centreTop + (oiUpOut[j] / mxChg) * halfTop, x0 + 1, centreTop, {
            xloc: xloc.bar_index, yloc: yloc.pane, border_width: 0,
            bgcolor: color.new("#22C55E", 20),
          }));
        }
        if (Number.isFinite(oiDownOut[j]) && oiDownOut[j] > 0) {
          volBoxes.push(box.new(x0, centreTop, x0 + 1, centreTop - (oiDownOut[j] / mxChg) * halfTop, {
            xloc: xloc.bar_index, yloc: yloc.pane, border_width: 0,
            bgcolor: color.new("#EF4444", 20),
          }));
        }
      }
    }
    if (showOiLines && mxLvl > 0 && Number.isFinite(mnLvl)) {
      const lvlPct = (v) => mxLvl > mnLvl ? ((v - mnLvl) / (mxLvl - mnLvl)) * 12 : 6;
      for (let j = startIdx + 1; j < n; j++) {
        const x0 = c.i - (n - 1 - (j - 1));
        const x1 = c.i - (n - 1 - j);
        if (Number.isFinite(peOiOut[j - 1]) && Number.isFinite(peOiOut[j])) {
          oiBoxLines.push(line.new(x0, lvlPct(peOiOut[j - 1]), x1, lvlPct(peOiOut[j]), {
            xloc: xloc.bar_index, yloc: yloc.pane, color: "#4CAF50", width: 1,
          }));
        }
        if (Number.isFinite(ceOiOut[j - 1]) && Number.isFinite(ceOiOut[j])) {
          oiBoxLines.push(line.new(x0, lvlPct(ceOiOut[j - 1]), x1, lvlPct(ceOiOut[j]), {
            xloc: xloc.bar_index, yloc: yloc.pane, color: "#FF4B4B", width: 1,
          }));
        }
      }
    }
  }

  if (!showCombinedVol || !isOption) return;
  const startIdx = volDayStart; // current trading day only
  const count = c.i - startIdx + 1;
  if (count <= 0) return;
  const separate = combinedVolMode === "CE / PE separate";
  let mx = 0;
  for (let k = count - 1; k >= 0; k--) {
    if (separate) {
      const ce = c.get(ceVol, k), pe = c.get(peVol, k);
      if (Number.isFinite(ce)) mx = Math.max(mx, ce);
      if (Number.isFinite(pe)) mx = Math.max(mx, pe);
    } else {
      const v = c.get(combinedVol, k);
      if (Number.isFinite(v)) mx = Math.max(mx, v);
    }
  }
  if (!(mx > 0)) return;
  const centre = 6; // 12% band: centre line for CE / PE separate (Meet-style divergent)
  for (let k = count - 1; k >= 0; k--) {
    if (separate) {
      const ce = c.get(ceVol, k);
      if (Number.isFinite(ce) && ce > 0) {
        volBoxes.push(box.new(c.i - k, centre + (ce / mx) * centre, c.i - k + 1, centre, {
          xloc: xloc.bar_index, yloc: yloc.pane, border_width: 0,
          bgcolor: color.new("#EF4444", combinedVolTransparency),
        }));
      }
      const pe = c.get(peVol, k);
      if (Number.isFinite(pe) && pe > 0) {
        volBoxes.push(box.new(c.i - k, centre, c.i - k + 1, centre - (pe / mx) * centre, {
          xloc: xloc.bar_index, yloc: yloc.pane, border_width: 0,
          bgcolor: color.new("#22C55E", combinedVolTransparency),
        }));
      }
      continue;
    }
    const v = c.get(combinedVol, k);
    if (!Number.isFinite(v) || v <= 0) continue;
    const up = c.get(volUp, k) === 1;
    volBoxes.push(box.new(c.i - k, (v / mx) * 12, c.i - k + 1, 0, {
      xloc: xloc.bar_index, yloc: yloc.pane, border_width: 0,
      bgcolor: color.new(up ? "#26A69A" : "#EF5350", combinedVolTransparency),
    }));
  }
});

// --- Top-right chain info table ---------------------------------------------------------------
if (showInfo) {
  // Declared at the top level, like Syminfo Fields: the app renders tables from the script's declaration.
  const infoTable = table.new(position.top_right, 2, 5, "#131722E6", "#787B86", 1, "#787B86", 1);
  const label = (row, text, col) => table.cell(infoTable, 0, row, text, { text_color: col, text_halign: "left", text_size: size.tiny });
  const cell = (row, text, col) => table.cell(infoTable, 1, row, text, { text_color: col || "#DBDBDB", text_halign: "left", text_size: size.tiny });
  label(0, "CALL", "#FF4B4B"); cell(0, callSymbol, "#FF4B4B");
  label(1, "PUT", "#4CAF50"); cell(1, putSymbol, "#4CAF50");
  label(2, "STRIKE", "#DBDBDB"); cell(2, Number.isFinite(strike) ? String(strike) : "na");
  label(3, "ROOT INDEX", "#DBDBDB"); cell(3, rootIndex || "na");
  const ix = indexClose.last();
  label(4, "INDEX CLOSE", "#DBDBDB"); cell(4, Number.isFinite(ix) ? ix.toFixed(2) : "na");
}
