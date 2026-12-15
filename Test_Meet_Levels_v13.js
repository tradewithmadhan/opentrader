/*
 * Test Meet Levels v13 — OakScript port of the VolPulseChart "Meet" overlay (openalgo_madhan).
 *
 * For each strike around ATM, one synthetic candle series is drawn on the spot chart:
 *
 *   meetClose = spotClose + PEclose − CEclose
 *   meetOpen  = spotOpen  + PEopen  − CEopen
 *
 * where spot is the chart's own open/close (chart must be the index/future), and CE/PE are that
 * strike's 1-minute bars from ONE request.security_lower_tf tuple call per symbol at a FIXED
 * "1" timeframe ([open, high, low, close, volume] per 1m bar, destructured by field): meetOpen uses the
 * first 1m open inside the chart bar, meetClose the last 1m close, volumes sum the 1m bars
 * inside the chart bar. Toggling the chart between 1/3/5 minutes reuses the same 1m data.
 * Meet high/low are the max/min of the meet open/close (the VolPulse bucketing reduces to one
 * value per timestamp, so high/low come from open/close only).
 *
 * Colour: only red/green, per bar — red when meetClose is above spot + threshold
 * (threshold = max(5, spot × 0.0002)), otherwise green; bodies at the transparency input,
 * wicks full colour. A declaration-time single colour would be baked from the
 * placeholder-symbol dry run (see upstream #454), so colours are per-bar arrays computed
 * in the chart run. (VolPulse colours a whole strike by its last relation; here each bar
 * uses its own relation — simpler and lighter: one comparison + two colour arrays per strike.)
 *
 * Strikes/ATM follow the Ezay/OI Chain Profile pattern: root/expiry/step/exchange inputs, ATM
 * from Last close / Day open / Manual price, rounded to the strike step.
 *
 * Runs only on 1-minute to 5-minute charts (chart timeframe 60–300 seconds): outside that
 * range it requests nothing and draws nothing (plotcandle declarations stay, fed with NaN series).
 *
 * "Show Meet levels" and "Show strike volume sum" toggle independently (both off = no requests).
 * The volume sum (CE+PE volume summed over the selected strikes, from the same requests — each
 * symbol is requested once) is drawn as boxes pinned to the exact pane bottom (yloc.pane),
 * so both displays live in this one script: a hidden-scale plot() version cannot coexist with
 * price-scale plotcandles in one script (declaration scale applies to the whole script; see
 * Strike_Volume_Sum.js for that separate-study variant). Box sum is limited to the drawn bars
 * (today when Current day only is on, otherwise the sum-volume lookback; max 1200 boxes).
 * Sum mode: CE / PE separate (default) = divergent bars within the band like VolPulseChart
 * (CE red up from band centre, PE green down), scaled to the larger of the CE/PE rolling
 * maxima, without VolPulse spike colouring; Combined = CE+PE summed in one light-green colour.
 *
 * First-touch table (top-right, toggle "Show first-touch table", sorted by touch time):
 * using the same OHLCV data, each strike's 1-minute bars are scanned from 9:16 today (the
 * 9:15 first 1m candle is excluded) for the first minute where the CE and PE ranges
 * touch/overlap (ceLow ≤ peHigh and peLow ≤ ceHigh on that same minute), regardless of chart
 * timeframe. The table lists strike and that minute's time (HH:mm, earliest first), or "-" if
 * no touch today. With "Only 1st touch" on, only the earliest strike is shown.
 *
 * Opening-5m volume stats table (bottom-right, toggle "Show opening-5m stats table"): per
 * CE / PE / Total, how many strikes have today's first-5-minutes (9:15-9:20) volume greater
 * than the same window on BOTH previous trading days (valid strikes only: all three windows
 * have 1m volume data). Rows show beat-count/valid-count and %; the higher side's row is
 * highlighted (CE greenish, PE reddish).
 *
 * CombinedExt support signals (toggle "Show CombinedExt S signals"), ported from
 * _cp_tagged_signals (blueprints/madhan.py, support branch), scanned at 1-minute granularity
 * on the flattened 1m bars regardless of chart timeframe (index triangles show the last 1m
 * signal inside each chart bucket): per strike, CE-S fires when the
 * CE close is above close-based Combined Extrinsic after a touch of the level within 5 bars
 * (above-context: >=5 of prior 10 candles strictly above, none of prior 2 below) with close
 * above the touch candle's high, while CE dominates (CE close > PE close); PE-S mirrors.
 * Labels (yellow) plot below/above that strike's meet candle, and optionally (separate toggle)
 * also below/above the chart (index/spot) candle on the same bar. With "Current day only" on,
 * signals are scanned/shown for today only (both placements).
 */
indicator("Test Meet Levels v13", { shorttitle: "Meet", overlay: true, precision: 2, max_boxes_count: 1200, max_labels_count: 500 });

const index = input.string("NIFTY", "Index (root)", { group: "Chain" });
const expiry = input.string("26D15", "Expiry token", { group: "Chain", tooltip: "Weekly: YYD + day (e.g. 26D15), monthly: YYMMM (e.g. 26DEC). Must match the symbol format of the data plugin." });
const step = input.int(50, "Strike step", { minval: 1, group: "Chain" });
const exchange = input.string("NFO", "Exchange", { group: "Chain" });
const eachSide = input.int(5, "Strikes each side", { minval: 1, maxval: 10, group: "Chain", tooltip: "Total Meet series = 2 × this + 1, each requesting its CE and PE symbols." });
const atmSource = input.string("Day open", "ATM source", { options: ["Last close", "Day open", "Manual price"], group: "Chain", tooltip: "Last close: the latest chart close. Day open: the current day's opening price. Manual price: the value below." });
const atmPrice = input.float(0, "Manual ATM price", { minval: 0, group: "Chain", tooltip: "Used only when ATM source is Manual price." });
const currentDayOnly = input.bool(true, "Current day only", { group: "Chain", tooltip: "On (default): Meet candles are drawn only on the chart's last trading day (today). Off: all loaded bars." });
const bodyTransparency = input.int(80, "Body transparency (%)", { minval: 0, maxval: 100, step: 5, group: "Display", tooltip: "VolPulse draws Meet bodies at 20% opacity (80% transparent here); wicks/borders use the same colours by relation." });
const showMeet = input.bool(true, "Show Meet levels", { group: "Display" });
const showSumVolume = input.bool(true, "Show strike volume sum", { group: "Display", tooltip: "Sum of CE+PE volume over the selected strikes, drawn as boxes in a band at the exact pane bottom (same requests as Meet)." });
const showVwap = input.bool(true, "Show VWAP (combined volume)", { group: "Display", tooltip: "VWAP line weighted by the combined CE+PE volume over the selected strikes (same volume as the sum band) and the chart candle's typical price (hlcc4), reset each trading day." });
const sumMode = input.string("CE / PE separate", "Sum volume mode", { options: ["Combined", "CE / PE separate"], group: "Display", tooltip: "Combined: CE+PE summed in one light-green colour. CE / PE separate: divergent CE (red, up) and PE (green, down) sums within the band, like VolPulseChart." });
const sumLookback = input.int(400, "Sum volume lookback (bars)", { minval: 20, maxval: 500, step: 10, group: "Display", tooltip: "Window for the maximum summed volume the sum band is scaled to; also the number of sum bars drawn when Current day only is off." });
const sumBandPct = input.float(15, "Sum band height (% of pane height)", { minval: 5, maxval: 50, step: 1, group: "Display" });
const sumTransparency = input.int(20, "Sum volume transparency (%)", { minval: 0, maxval: 100, step: 5, group: "Display" });
const sumBorderWidth = input.int(1, "Sum box edge width (px)", { minval: 0, maxval: 3, group: "Display", tooltip: "Drawn in the chart background colour, so the edge reads as a small gap between neighbouring sum bars, like a plot histogram. 0 = no edge." });
const showTouchTable = input.bool(true, "Show first-touch table", { group: "Display", inline: "touch", tooltip: "Top-right table: per strike, the first chart bar today where the CE and PE high/low ranges touch/overlap, with its time." });
const onlyFirstTouch = input.bool(true, "Only 1st touch", { group: "Display", inline: "touch", tooltip: "On (default): time-based — the table shows only the earliest touch TIME, listing every strike that touched in that minute together in one row. Off: all strikes in touch-time order." });
const showOpen5Table = input.bool(true, "Show opening-5m stats table", { group: "Display", tooltip: "Bottom-right table: per CE / PE / Total, how many strikes have today's first-5-minutes (9:15-9:20) volume greater than the same window on both previous trading days (valid strikes only), with %." });
const showExtS = input.bool(true, "Show CombinedExt S signals", { group: "Display", inline: "extsig", tooltip: "Yellow CE-S (below) / PE-S (above) labels at each strike's MEET candle where the close is above close-based Combined Extrinsic after a level touch within 5 bars (support logic from _cp_tagged_signals), while that side dominates." });
const showExtSIndex = input.bool(true, "Show CombinedExt S on index candles", { group: "Display", inline: "extsig", tooltip: "Same CE-S / PE-S signals also marked (yellow triangles: CE-S below, PE-S above) on the chart (index/spot) candle, independent of the meet-candle text labels." });

// First-touch table object (created before any eachBar, like Syminfo Fields; filled on the last bar below).
const touchTable = showTouchTable ? table.new(position.top_right, 2, onlyFirstTouch ? 2 : 2 * eachSide + 2, "#131722E6", "#787B86", 1, "#787B86", 1) : null;
// Opening-5m stats table object (bottom-right; filled on the last bar below).
const open5Table = showOpen5Table ? table.new(position.bottom_right, 3, 4, "#131722E6", "#787B86", 1, "#787B86", 1) : null;

// Timeframe guard: 1-minute to 5-minute only (the fixed 1m lower-timeframe requests need
// chart bars of 1m or longer). Outside that range, no requests.
const chartSeconds = timeframe.in_seconds(timeframe.period);
const canRun = Number.isFinite(chartSeconds) && chartSeconds >= 60 && chartSeconds <= 300;
const naSeries = eachBar(() => NaN);
const needData = canRun && (showMeet || showSumVolume || showVwap);

// ATM from the chart close (or the explicit input when given), as in OI Chain Profile.
const dayOpen = needData && atmSource === "Day open" ? request.security(syminfo.tickerid, "D", () => open, { lookahead: barmerge.lookahead_on }) : NaN;
const underlying = !needData ? NaN : atmSource === "Manual price" ? atmPrice : atmSource === "Day open" ? dayOpen.last() : close.last();
const atm = Math.round(underlying / step) * step;

// Current-day masking: start time of the chart's last trading day (daily bar time of the last bar).
const todayStart = needData ? request.security(syminfo.tickerid, "D", () => time, { lookahead: barmerge.lookahead_on }).last() : 0;
const chartTimesMs = needData ? time.toArray() : [];
// Index (spot) 1m OHLC for the CombinedExt S-signal scan, which runs at 1-MINUTE granularity
// regardless of chart timeframe (like the first-touch scan); empty when signals are off.
let idxOpenLow = [], idxHighLow = [], idxLowLow = [], idxCloseLow = [];
if (needData && (showExtS || showExtSIndex)) {
  [idxOpenLow, idxHighLow, idxLowLow, idxCloseLow] = request.security_lower_tf(`NSE_INDEX:${index}`, "1", () => [open, high, low, close], { ignore_invalid_symbol: true });
}

// Trading-day starts (first chart bar of each IST date in the loaded bars) for the opening-5m
// stats: the last three days are [previous-2, previous-1, today].
const dayStartsMs = [];
if (needData) {
  let lastKey = null;
  for (const tMs of chartTimesMs) {
    if (!Number.isFinite(tMs)) continue;
    const d = new Date(tMs + 5.5 * 3600 * 1000);
    const key = d.getUTCFullYear() * 10000 + (d.getUTCMonth() + 1) * 100 + d.getUTCDate();
    if (key !== lastKey) { dayStartsMs.push(tMs); lastKey = key; }
  }
}
const last3DayStarts = dayStartsMs.slice(-3);


const thr = math.max(close.mul(0.0002), 5);

const volLowerArrays = [];
const touchResults = [];
const sigLabelsData = []; // CombinedExt S signals: {bar, side, meetLow, meetHigh} across strikes
const openVolResults = []; // per strike: opening-5m volume per side for [prev-2d, prev-1d, today]
for (let k = -eachSide; k <= eachSide; k++) {
  const strike = atm + k * step;
  const ceSym = `${exchange}:${index}${expiry}${strike}CE`;
  const peSym = `${exchange}:${index}${expiry}${strike}PE`;
  let ceOpenLow = [], ceHighLow = [], ceLowLow = [], ceCloseLow = [], peOpenLow = [], peHighLow = [], peLowLow = [], peCloseLow = [];
  let ceVolLow = [], peVolLow = [];
  if (needData) {
    // One tuple request per symbol: [open, high, low, close, volume] for every 1m bar inside the chart bar.
    [ceOpenLow, ceHighLow, ceLowLow, ceCloseLow, ceVolLow] = request.security_lower_tf(ceSym, "1", () => [open, high, low, close, volume], { ignore_invalid_symbol: true });
    [peOpenLow, peHighLow, peLowLow, peCloseLow, peVolLow] = request.security_lower_tf(peSym, "1", () => [open, high, low, close, volume], { ignore_invalid_symbol: true });
    volLowerArrays.push(ceVolLow, peVolLow);
  }

  const meetOpen = eachBar((c) => {
    if (!needData || !showMeet) return NaN;
    if (currentDayOnly && c.time * 1000 < todayStart) return NaN;
    const ceArr = ceOpenLow[c.i] ?? [], peArr = peOpenLow[c.i] ?? [];
    if (!ceArr.length || !peArr.length) return NaN;
    return c.open + peArr[0] - ceArr[0];
  });
  const meetClose = eachBar((c) => {
    if (!needData || !showMeet) return NaN;
    if (currentDayOnly && c.time * 1000 < todayStart) return NaN;
    const ceArr = ceCloseLow[c.i] ?? [], peArr = peCloseLow[c.i] ?? [];
    if (!ceArr.length || !peArr.length) return NaN;
    return c.close + peArr[peArr.length - 1] - ceArr[ceArr.length - 1];
  });
  // First touch today for this strike: first chart bar where CE and PE ranges overlap/touch.
  let touchSec = NaN;
  if (needData) {
    // Scan at 1-minute granularity (even on 5m charts): first minute from 9:16 where the
    // CE and PE ranges of that same minute touch/overlap. The 9:15 minute is excluded.
    outer: for (let ci = 0; ci < ceCloseLow.length; ci++) {
      const tMs = chartTimesMs[ci];
      if (!Number.isFinite(tMs) || tMs < todayStart) continue;
      const ceH = ceHighLow[ci] ?? [], ceL = ceLowLow[ci] ?? [], peH = peHighLow[ci] ?? [], peL = peLowLow[ci] ?? [];
      const nMin = Math.min(ceH.length, ceL.length, peH.length, peL.length);
      for (let mi = 0; mi < nMin; mi++) {
        const mMs = tMs + mi * 60000;
        if (mMs <= todayStart) continue;
        if (ceL[mi] <= peH[mi] && peL[mi] <= ceH[mi]) { touchSec = mMs / 1000; break outer; }
      }
    }
  }
  // Opening-5m (first five 1m bars from each day's start) volume per side for the last three
  // trading days in the loaded bars; NaN when a day/window has no volume data.
  const open5Sums = (volLow) => {
    const arr = last3DayStarts.map((ds) => {
      let sum = 0, n = 0;
      for (let ci = 0; ci < volLow.length; ci++) {
        const tMs = chartTimesMs[ci];
        if (!Number.isFinite(tMs) || tMs < ds || tMs >= ds + 5 * 60000) continue;
        const vs = volLow[ci] ?? [];
        for (let mi = 0; mi < vs.length; mi++) {
          const mMs = tMs + mi * 60000;
          if (mMs >= ds && mMs < ds + 5 * 60000 && Number.isFinite(vs[mi])) { sum += vs[mi]; n++; }
        }
      }
      return n > 0 ? sum : NaN;
    });
    while (arr.length < 3) arr.unshift(NaN);
    return arr;
  };
  openVolResults.push({ strike, ce: open5Sums(ceVolLow), pe: open5Sums(peVolLow) });

  // CombinedExt support signals for this strike (port of _cp_tagged_signals support branch),
  // scanned at 1-MINUTE granularity on the flattened 1m bars (any chart timeframe; the index
  // triangles then show the last 1m signal inside each chart bucket). Levels = close-based
  // combined extrinsic per minute. CE evaluated first; a side counts only while dominant.
  if (needData && (showExtS || showExtSIndex)) {
    const ceS2 = { O: [], H: [], L: [], C: [] };
    const peS2 = { O: [], H: [], L: [], C: [] };
    const ixO = [], ixC = [], barOf = [];
    const nB = ceCloseLow.length;
    for (let ci = 0; ci < nB; ci++) {
      const ceOA = ceOpenLow[ci] ?? [], ceHA = ceHighLow[ci] ?? [], ceLA = ceLowLow[ci] ?? [], ceCA = ceCloseLow[ci] ?? [];
      const peOA = peOpenLow[ci] ?? [], peHA = peHighLow[ci] ?? [], peLA = peLowLow[ci] ?? [], peCA = peCloseLow[ci] ?? [];
      const ixOA = idxOpenLow[ci] ?? [], ixCA = idxCloseLow[ci] ?? [];
      const nm = Math.min(ceOA.length, ceHA.length, ceLA.length, ceCA.length,
        peOA.length, peHA.length, peLA.length, peCA.length, ixOA.length, ixCA.length);
      for (let mi = 0; mi < nm; mi++) {
        ceS2.O.push(ceOA[mi]); ceS2.H.push(ceHA[mi]); ceS2.L.push(ceLA[mi]); ceS2.C.push(ceCA[mi]);
        peS2.O.push(peOA[mi]); peS2.H.push(peHA[mi]); peS2.L.push(peLA[mi]); peS2.C.push(peCA[mi]);
        ixO.push(ixOA[mi]); ixC.push(ixCA[mi]);
        barOf.push(ci);
      }
    }
    const nM = ceS2.C.length;
    const lvl = [];
    for (let j = 0; j < nM; j++) {
      const ix = ixC[j];
      if (!Number.isFinite(ix) || !Number.isFinite(ceS2.C[j]) || !Number.isFinite(peS2.C[j])) { lvl.push(NaN); continue; }
      lvl.push((ceS2.C[j] - Math.max(ix - strike, 0)) + (peS2.C[j] - Math.max(strike - ix, 0)));
    }
    const strictArr = (S, above) => S.O.map((_, j) =>
      Number.isFinite(S.O[j]) && Number.isFinite(S.H[j]) && Number.isFinite(S.L[j]) && Number.isFinite(S.C[j]) && Number.isFinite(lvl[j]) &&
      (above ? Math.min(S.O[j], S.H[j], S.L[j], S.C[j]) > lvl[j] : Math.max(S.O[j], S.H[j], S.L[j], S.C[j]) < lvl[j]));
    const ceAbove = strictArr(ceS2, true), ceBelow = strictArr(ceS2, false);
    const peAbove = strictArr(peS2, true), peBelow = strictArr(peS2, false);
    const contextOf = (t, need, sideArr, oppArr) => {
      if (t < 1) return false;
      let cnt = 0;
      for (let j = Math.max(0, t - 10); j < t; j++) if (sideArr[j]) cnt++;
      if (cnt < need) return false;
      for (let j = Math.max(0, t - 2); j < t; j++) if (oppArr[j]) return false;
      return true;
    };
    const scanSide = (S, otherC, above, below, sideName) => {
      let used = -1;
      for (let i = 1; i < nM; i++) {
        if (currentDayOnly && !(chartTimesMs[barOf[i]] >= todayStart)) continue; // signals only today
        const cl = S.C[i];
        if (!Number.isFinite(cl) || !Number.isFinite(lvl[i]) || !Number.isFinite(otherC[i]) || !(cl > otherC[i])) continue;
        if (!(cl > lvl[i])) continue;
        for (let t = i; t >= Math.max(i - 4, 0); t--) {
          if (t <= used) continue;
          if (!Number.isFinite(S.L[t]) || !(S.L[t] <= lvl[t])) continue;
          if (!contextOf(t, 5, above, below)) continue;
          if (t < i && !(cl > S.H[t])) continue;
          const meetO = ixO[i] + peS2.O[i] - ceS2.O[i];
          const meetC = ixC[i] + peS2.C[i] - ceS2.C[i];
          sigLabelsData.push({ bar: barOf[i], m: i, side: sideName, meetLow: Math.min(meetO, meetC), meetHigh: Math.max(meetO, meetC) });
          used = i;
          break;
        }
      }
    };
    scanSide(ceS2, peS2.C, ceAbove, ceBelow, "CE");
    scanSide(peS2, ceS2.C, peAbove, peBelow, "PE");
  }

  touchResults.push({ strike, touchSec });

  const meetHigh = math.max(meetOpen, meetClose);
  const meetLow = math.min(meetOpen, meetClose);

  const aboveSpot = meetClose.gt(close.add(thr));
  const bodyCol = color.when(aboveSpot, color.new("#ef4444", bodyTransparency), color.new("#22c55e", bodyTransparency));
  const wickCol = color.when(aboveSpot, color.new("#ef4444", 0), color.new("#22c55e", 0));

  const title = k === 0 ? "ATM Meet" : `Meet ${k > 0 ? "+" : ""}${k}`;
  plotcandle(showMeet ? meetOpen : naSeries, showMeet ? meetHigh : naSeries, showMeet ? meetLow : naSeries, showMeet ? meetClose : naSeries, title, { color: bodyCol, wickcolor: wickCol, bordercolor: bodyCol });
}

// Index-candle S-signal triangles (yellow): any strike's CE-S triangles up below the chart
// candle, PE-S triangles down above it (multiple strikes on one bar collapse to one triangle).
const ceSFlagArr = new Array(chartTimesMs.length).fill(0);
const peSFlagArr = new Array(chartTimesMs.length).fill(0);
// Per chart bucket only the LAST 1m signal counts for the index-candle triangle: if CE-S and
// PE-S both occur inside one chart bar, only the later minute's side gets the triangle.
const lastMByBar = new Array(chartTimesMs.length).fill(-1);
const lastSideByBar = new Array(chartTimesMs.length).fill("");
for (const sg of sigLabelsData) {
  if (sg.m >= lastMByBar[sg.bar]) { lastMByBar[sg.bar] = sg.m; lastSideByBar[sg.bar] = sg.side; }
}
for (let b = 0; b < chartTimesMs.length; b++) {
  if (lastSideByBar[b] === "CE") ceSFlagArr[b] = 1;
  else if (lastSideByBar[b] === "PE") peSFlagArr[b] = 1;
}
const extIndexGate = showExtSIndex ? 1 : 0; // index triangles are independent of the meet-candle labels
plotshape(seriesOf(ceSFlagArr).mul(extIndexGate), "CE-S (index)", {
  style: shape.triangleup, location: location.belowbar, color: "#FFEB3B", size: size.small,
});
plotshape(seriesOf(peSFlagArr).mul(extIndexGate), "PE-S (index)", {
  style: shape.triangledown, location: location.abovebar, color: "#FFEB3B", size: size.small,
});

// Strike volume sum as boxes pinned to the exact pane bottom (yloc.pane: y is percent of pane
// height, 0 = bottom edge), heights relative to the rolling maximum sum (Combined mode), or
// divergent CE-up/PE-down halves of the band (CE / PE separate mode). Drawn bars: today
// when Current day only is on (capped at 1200 boxes), otherwise the last sumLookback bars.
// Summed 1m volume per chart bar, per side and total: volLowerArrays alternates CE, PE per strike.
const sumAt = (c) => {
  let ce = 0, pe = 0;
  volLowerArrays.forEach((arr, idx) => {
    const vs = arr[c.i] ?? [];
    for (const v of vs) {
      if (!Number.isFinite(v)) continue;
      if (idx % 2 === 0) ce += v; else pe += v;
    }
  });
  return { ce, pe, total: ce + pe };
};
const sumVol = eachBar((c) => (needData && showSumVolume ? sumAt(c).total : NaN));
const ceSumVol = eachBar((c) => (needData && showSumVolume && sumMode === "CE / PE separate" ? sumAt(c).ce : NaN));
const peSumVol = eachBar((c) => (needData && showSumVolume && sumMode === "CE / PE separate" ? sumAt(c).pe : NaN));

const sumMax = ta.highest(sumVol, sumLookback);
const sepMax = math.max(ta.highest(ceSumVol, sumLookback), ta.highest(peSumVol, sumLookback));
const combinedSumColor = color.new("#81C784", sumTransparency); // Combined mode: single light-green for all bars
// Sum box edge colour = chart background, so the border reads as a transparent gap.
let sumEdgeColor = "#FFFFFF";
try { sumEdgeColor = chart.bg_color; } catch {}
const sumState = persist({ boxes: [] });
let sigLabels = [];
eachBar((c) => {
  const boxes = sumState.value.boxes;
  for (const b of boxes) box.delete(b);
  boxes.length = 0;
  for (const l of sigLabels) label.delete(l);
  sigLabels = [];
  if (c.get(barstate.islast) !== 1) return;

  // Fill the first-touch table (created before the first eachBar, above).
  if (touchTable) {
    table.cell(touchTable, 0, 0, "Strike", { text_color: "#DBDBDB", text_halign: "left", text_size: size.small });
    table.cell(touchTable, 1, 0, "First touch", { text_color: "#DBDBDB", text_halign: "left", text_size: size.small });
    const sortedTouch = [...touchResults].sort((a, b) => {
      const x = Number.isFinite(a.touchSec) ? a.touchSec : Infinity;
      const y = Number.isFinite(b.touchSec) ? b.touchSec : Infinity;
      return x !== y ? x - y : (b.strike || 0) - (a.strike || 0);
    });
    if (onlyFirstTouch) {
      // Time-based (not strike-based): the earliest touch TIME is shown; every strike that
      // touched in that same minute is listed together in the single row.
      const first = sortedTouch.find((r) => Number.isFinite(r.touchSec));
      const tied = first ? sortedTouch.filter((r) => r.touchSec === first.touchSec) : sortedTouch.slice(0, 1);
      table.cell(touchTable, 0, 1, tied.map((r) => Number.isFinite(r.strike) ? String(r.strike) : "na").join(", "), { text_color: "#DBDBDB", text_halign: "left", text_size: size.small });
      table.cell(touchTable, 1, 1, first ? str.format_time(first.touchSec * 1000, "HH:mm", syminfo.timezone) : "-", { text_color: first ? "#22c55e" : "#787B86", text_halign: "left", text_size: size.small });
    } else {
      let trow = 0;
      for (const r of sortedTouch) {
        trow++;
        table.cell(touchTable, 0, trow, Number.isFinite(r.strike) ? String(r.strike) : "na", { text_color: "#DBDBDB", text_halign: "left", text_size: size.small });
        table.cell(touchTable, 1, trow, Number.isFinite(r.touchSec) ? str.format_time(r.touchSec * 1000, "HH:mm", syminfo.timezone) : "-", { text_color: Number.isFinite(r.touchSec) ? "#22c55e" : "#787B86", text_halign: "left", text_size: size.small });
      }
    }
  }

  // Fill the opening-5m stats table (bottom-right): per CE / PE / Total, strikes whose today's
  // first-5-minutes volume beats BOTH previous trading days (valid strikes only).
  if (open5Table && needData) {
    const statOf = (side) => {
      let valid = 0, beat = 0;
      for (const r of openVolResults) {
        const [p2, p1, today] = side === "CE" ? r.ce : r.pe;
        if (!Number.isFinite(p2) || !Number.isFinite(p1) || !Number.isFinite(today)) continue;
        valid++;
        if (today > p1 && today > p2) beat++;
      }
      return { valid, beat };
    };
    const ceS = statOf("CE");
    const peS = statOf("PE");
    const totS = { valid: ceS.valid + peS.valid, beat: ceS.beat + peS.beat };
    const pctOf = (s) => s.valid > 0 ? (s.beat / s.valid * 100).toFixed(1).replace(/\.0$/, "") + "%" : "–";
    const ocell = (col, row, text, color, bg) =>
      table.cell(open5Table, col, row, text, { text_color: color, bgcolor: bg ?? "#00000000", text_size: size.small, text_halign: col === 0 ? "left" : "center" });
    ocell(0, 0, "1st5m>prev2d", "#DBDBDB");
    ocell(1, 0, "Strikes", "#DBDBDB");
    ocell(2, 0, "%", "#DBDBDB");
    // Highlight the higher side: CE row greenish when CE beat-count leads, PE row reddish when PE leads.
    const ceWinBg = ceS.beat > peS.beat ? color.new("#22C55E", 75) : null;
    const peWinBg = peS.beat > ceS.beat ? color.new("#EF4444", 75) : null;
    const orow = (r, label, s, labelColor, bg) => {
      ocell(0, r, label, labelColor, bg);
      ocell(1, r, s.valid > 0 ? s.beat + "/" + s.valid : "0/0", "#DBDBDB", bg);
      ocell(2, r, pctOf(s), "#DBDBDB", bg);
    };
    orow(1, "CE", ceS, "#FF4B4B", ceWinBg);
    orow(2, "PE", peS, "#4CAF50", peWinBg);
    orow(3, "Total", totS, "#FFFFFF");
  }

  // CombinedExt support-signal labels (yellow): CE-S below, PE-S above that strike's meet candle;
  // optionally the same signals also labelled on the chart (index/spot) candle at the same bar.
  if (showExtS && needData) {
    for (const sg of sigLabelsData) {
      sigLabels.push(label.new(sg.bar, sg.side === "CE" ? sg.meetLow : sg.meetHigh, sg.side + "-S", {
        xloc: xloc.bar_index, yloc: yloc.price,
        style: sg.side === "CE" ? label.style_label_down : label.style_label_up,
        color: "#FFEB3B", textcolor: "#000000", size: size.small,
      }));
    }
  }

  if (!showSumVolume || !needData) return;

  const separate = sumMode === "CE / PE separate";
  const mx = c.get(separate ? sepMax : sumMax);
  if (!Number.isFinite(mx) || !(mx > 0)) return;

  let count = 0;
  if (currentDayOnly) {
    while (count < 1200 && c.i - count >= 0 && c.get(time, count) >= todayStart) count++;
  } else {
    count = Math.min(sumLookback, c.i + 1);
  }
  const centerPct = sumBandPct / 2;
  for (let k = count - 1; k >= 0; k--) {
    if (separate) {
      const ceV = c.get(ceSumVol, k);
      if (Number.isFinite(ceV) && ceV > 0) {
        boxes.push(box.new(c.i - k, centerPct + (ceV / mx) * centerPct, c.i - k + 1, centerPct, {
          xloc: xloc.bar_index,
          yloc: yloc.pane,
          border_width: sumBorderWidth,
          border_color: sumEdgeColor,
          bgcolor: color.new("#ef4444", sumTransparency),
        }));
      }
      const peV = c.get(peSumVol, k);
      if (Number.isFinite(peV) && peV > 0) {
        boxes.push(box.new(c.i - k, centerPct, c.i - k + 1, Math.max(0, centerPct - (peV / mx) * centerPct), {
          xloc: xloc.bar_index,
          yloc: yloc.pane,
          border_width: sumBorderWidth,
          border_color: sumEdgeColor,
          bgcolor: color.new("#22c55e", sumTransparency),
        }));
      }
      continue;
    }
    const v = c.get(sumVol, k);
    if (!Number.isFinite(v) || v <= 0) continue;
    const topPct = (v / mx) * sumBandPct;
    boxes.push(box.new(c.i - k, topPct, c.i - k + 1, 0, {
      xloc: xloc.bar_index,
      yloc: yloc.pane,
      border_width: sumBorderWidth,
      border_color: sumEdgeColor,
      bgcolor: combinedSumColor,
    }));
  }
});
