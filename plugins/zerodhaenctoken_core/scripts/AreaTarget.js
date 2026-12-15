/*
 * AreaTarget 1.3.2 — a port of TheurgyLabs' Pine indicator to OakScript.
 *
 * A chart reading tool, not a signal engine: support / resistance zones built from swing pivots, momentum shift (MS)
 * markers on a CHoCH of the MS pivots, and a corner table with the structure trend and the Tetrad meter. Zones never
 * move; a swing inside a zone (or within "Merge within" ATR) adds a touch instead of making a new zone; the first close
 * through a zone flips it (dashed) and the second deletes it. Only the zones nearest to price, "Zones each side" of
 * it, and any zone price is inside are drawn, from the swing bar to the right edge.
 *
 * The Pine source drew its boxes, labels and lines again on the last bar. OakScript runs the whole script again when
 * the bars change, so every object is created once, on the last bar, and none need deleting.
 */
indicator("AreaTarget 1.3.2", {
  shorttitle: "AreaTarget 1.3",
  overlay: true,
  max_boxes_count: 100,
  max_labels_count: 100,
  max_lines_count: 50,
});

// ── INPUTS ──────────────────────────────────────────────────────────────────────
const G_S = "1 · Swings and zones";
const iLen = input.int(20, "Swing length (bars)", {
  minval: 3, maxval: 100, group: G_S,
  tooltip: "A pivot must stand above (or below) this many bars on both sides. It appears that many bars later.",
  display: display.none,
});
const iNSide = input.int(3, "Zones each side of price", { minval: 1, maxval: 8, group: G_S, display: display.none });
const iDepth = input.float(0.5, "Zone depth cap (ATR)", {
  minval: 0.1, maxval: 3, step: 0.1, group: G_S,
  tooltip: "A zone runs from the wick to the body edge of the pivot bar, at most this deep.",
  display: display.none,
});
const iMerge = input.float(0.5, "Merge within (ATR)", {
  minval: 0.05, maxval: 3, step: 0.05, group: G_S,
  tooltip: "A new swing this close to an existing zone joins it as a touch instead of making a new zone.",
  display: display.none,
});
const iKill = input.int(2, "Delete a zone after this many closes through it", {
  minval: 1, maxval: 10, group: G_S,
  tooltip: "1: the first close through deletes it (no flips). 2: the first flips it, the second deletes it. Higher keeps range levels longer in chop.",
  display: display.none,
});
const iMaxAge = input.int(300, "Forget after (bars with no touch or flip)", {
  minval: 20, maxval: 5000, group: G_S, display: display.none,
});
const iPrices = input.bool(true, "Price labels", { group: G_S, display: display.none });
const iFrom = input.string("Swing", "Draw zones from", {
  options: ["Swing", "Confirmation"], group: G_S,
  tooltip: "Swing: the box starts at the swing bar, where the level is. Confirmation: it starts where AreaTarget first knew the zone, one swing length later.",
  display: display.none,
});

const G_M = "2 · Momentum shift (MS)";
const iMsSrc = input.string("Structure", "MS source", {
  options: ["Structure", "PMO cross", "Off"], group: G_M,
  tooltip: "Structure: a CHoCH on the swing pivots. PMO cross: the PMO 35 / 20 crosses its 10-bar signal (PrimoX's leg change).",
  display: display.none,
});
const iMsLen = input.int(20, "MS swing length (bars)", {
  minval: 3, maxval: 100, group: G_M,
  tooltip: "Swing length for the structure behind MS and the trend in the table. 20 suits daily and intraday charts; 8 to 10 on weekly.",
  display: display.none,
});
const iSw = input.bool(false, "Strong / weak high and low lines", { group: G_M, display: display.none });

const G_D = "3 · Corner table";
const iTbl = input.bool(true, "Show (structure trend, Tetrad meter)", { group: G_D, display: display.none });
const iPos = input.string("Bottom Right", "Position", {
  options: ["Top Left", "Top Center", "Top Right", "Middle Left", "Middle Center", "Middle Right",
    "Bottom Left", "Bottom Center", "Bottom Right"],
  group: G_D, display: display.none,
});

// ── COLORS ───────────────────────────────────────────────────────────────────
const C_TXT = "#d0d0d0";
const C_HDR = "#1a1a2e";
const C_ROW = "#0d0d1a";
const C_BORDER = "#333355";
const C_GREEN = "#00FF88";
const C_RED = "#FF4444";
const C_GOLD = "#FFD700";
const C_NONE = "#00000000";

// ── HELPERS ──────────────────────────────────────────────────────────────────
const fPx = (p) => (Number.isNaN(p) ? "—" : str.tostring(p, format.mintick));
const fSigned = (v) => (Number.isNaN(v) ? "—" : (v >= 0 ? "+" : "") + str.tostring(v, "0.00"));
const clamp = (v) => (Number.isNaN(v) ? NaN : Math.max(-1, Math.min(1, v)));
// One chart bar in ms. A gap between the last two bars can be a session break, so the right-edge labels use the
// timeframe's bar length instead.
const BAR_MS = timeframe.in_seconds() * 1000;

// ── SWING PIVOTS ─────────────────────────────────────────────────────────────
const atr = ta.atr(14);
// MS pivots: built-in highs and lows, iMsLen bars on both sides, confirmed iMsLen bars after the pivot.
const msPH = ta.pivothigh(high, iMsLen, iMsLen);
const msPL = ta.pivotlow(low, iMsLen, iMsLen);
// Zone pivots: highs and lows found separately, so a lower high in a fall and a higher low in a rally both count.
const zPH = ta.pivothigh(high, iLen, iLen);
const zPL = ta.pivotlow(low, iLen, iLen);

// ── PMO (as PrimoX 1.5) AND TETRAD METER (as Tetrad 1.3) ─────────────────────
// f_smooth: an EMA that holds its last value while the source is na. (persist: resumable)
const prevClose = close.offset(1);
const roc1 = prevClose.gt(0).iff(close.div(prevClose).sub(1).mul(100), NaN);
const pmoState = persist({ smoothIn: NaN, smoothOut: NaN });
const pmo = eachBar((c) => {
  const ps = pmoState.value;
  const r = c.get(roc1);
  if (!Number.isNaN(r)) ps.smoothIn = Number.isNaN(ps.smoothIn) ? r : ps.smoothIn + (2 / 35) * (r - ps.smoothIn);
  const r10 = Number.isNaN(ps.smoothIn) ? NaN : ps.smoothIn * 10;
  if (!Number.isNaN(r10)) ps.smoothOut = Number.isNaN(ps.smoothOut) ? r10 : ps.smoothOut + (2 / 20) * (r10 - ps.smoothOut);
  return ps.smoothOut;
});
const sig = ta.ema(pmo, 10);
const pmoUp = pmo.gt(sig).and(pmo.offset(1).lte(sig.offset(1)));
const pmoDn = pmo.lt(sig).and(pmo.offset(1).gte(sig.offset(1)));

const rsi = ta.rsi(close, 14);
const rLo = ta.lowest(rsi, 14);
const rHi = ta.highest(rsi, 14);
const rRange = rHi.sub(rLo);
const stRaw = rRange.gt(0).iff(rsi.sub(rLo).div(rRange).mul(100), NaN);
const stK = ta.sma(stRaw, 3);
const [mLine, mSig, mHist] = ta.macd(close, 12, 26, 9);
const hSd = ta.stdev(mHist, 100);
const basis = ta.sma(close, 20);
const bbSd = ta.stdev(close, 20);
// Four clamped sub-meters, then a 3-bar EMA and a 1.25 gain: the Tetrad 1.3 meter.
const vSum = eachBar((c) => {
  const v1 = clamp((c.get(rsi) - 50) / 20);
  const v2 = clamp((c.get(stK) - 50) / 30);
  const hs = c.get(hSd);
  const v3 = hs > 0 ? clamp(c.get(mHist) / (2 * hs)) : NaN;
  const bs = c.get(bbSd);
  const v4 = bs > 0 ? clamp((c.close - c.get(basis)) / (2 * bs)) : NaN;
  return v1 + v2 + v3 + v4;
});
const m = ta.ema(vSum, 3).mul(1.25);

// ── ZONES ────────────────────────────────────────────────────────────────────
const zT = []; // top
const zB = []; // bottom
const zP = []; // wick price (the level)
const zN = []; // touches
const zF = []; // swing bar time
const zC = []; // confirmation bar time
const zL = []; // last activity bar (confirmation, touch or flip)
const zS = []; // last outside side: 1 zone above price, -1 below
const zX = []; // closes through

const zDel = (i) => {
  zT.splice(i, 1);
  zB.splice(i, 1);
  zP.splice(i, 1);
  zN.splice(i, 1);
  zF.splice(i, 1);
  zC.splice(i, 1);
  zL.splice(i, 1);
  zS.splice(i, 1);
  zX.splice(i, 1);
};

// Add a swing. isHigh: the wick is at the top. aPiv: ATR at the swing bar (depth). aNow: ATR now (merge reach).
// The swing joins the nearest zone in reach; inside a zone counts as distance 0; a tie goes to the nearer wick.
const zAdd = (wick, body, isHigh, tSwing, aPiv, aNow, barIdx, barTime) => {
  const mrg = iMerge * aNow;
  let best = -1;
  let bD = NaN;
  let bW = NaN;
  for (let i = 0; i < zP.length; i++) {
    const top = zT[i];
    const bot = zB[i];
    const d = wick > top ? wick - top : wick < bot ? bot - wick : 0;
    if (d <= mrg) {
      const w = Math.abs(zP[i] - wick);
      if (best < 0 || d < bD || (d === bD && w < bW)) {
        best = i;
        bD = d;
        bW = w;
      }
    }
  }
  if (best >= 0) {
    zN[best] += 1;
    zL[best] = barIdx;
    return;
  }
  const pad = 0.1 * aPiv;
  const depth = Math.max(Math.min(Math.abs(wick - body), iDepth * aPiv), pad);
  zT.push(isHigh ? wick : wick + depth);
  zB.push(isHigh ? wick - depth : wick);
  zP.push(wick);
  zN.push(1);
  zF.push(tSwing);
  zC.push(barTime);
  zL.push(barIdx);
  zS.push(isHigh ? 1 : -1);
  zX.push(0);
  if (zP.length > 100) zDel(0);
};

// The label pass: prices, texts and colours of the boxes drawn, spread apart afterwards.
const lyP = [];
const lyT = [];
const lyC = [];

const drawZone = (i, c) => {
  const inZ = c.close <= zT[i] && c.close >= zB[i];
  const nT = zN[i];
  const fl = zX[i] > 0;
  const col = inZ ? C_GOLD : zB[i] > c.close ? C_RED : C_GREEN;
  const tr = 80 - Math.min(nT - 1, 3) * 5;
  const lx = iFrom === "Swing" ? zF[i] : zC[i];
  const rx = c.get(time) + 10 * BAR_MS;
  box.new(lx, zT[i], rx, zB[i], {
    xloc: xloc.bar_time,
    border_color: color.new(col, 25),
    border_width: 1,
    border_style: fl ? line.style_dashed : line.style_solid,
    bgcolor: color.new(col, tr),
    extend: extend.right,
  });
  lyP.push(zP[i]);
  lyT.push(fPx(zP[i]) + (nT > 1 ? " x" + String(nT) : "") + (fl ? " flip" : ""));
  lyC.push(col);
};

const drawPick = (distances, indexes, c) => {
  const cnt = Math.min(iNSide, distances.length);
  if (cnt <= 0) return;
  const order = distances.map((_, k) => k).sort((a, b) => distances[a] - distances[b]);
  for (let j = 0; j < cnt; j++) drawZone(indexes[order[j]], c);
};

// ── STATE ────────────────────────────────────────────────────────────────────
let phLvl = NaN;
let phX = false;
let plLvl = NaN;
let plX = false;
let bias = 0; // 1 bullish, -1 bearish, 0 not set
let biasC = 0; // bias at the last closed bar (table, strong / weak labels)
let trTop = NaN;
let trTopT = NaN;
let trBot = NaN;
let trBotT = NaN;

const chUpOut = [];
const chDnOut = [];
const biasOut = [];
const flipOut = [];

let mLast = NaN;
eachBar((c) => {
  const atrNow = c.get(atr);
  const barIdx = c.i;
  const barTime = c.get(time);
  const confirmed = c.get(barstate.isconfirmed) === 1;
  const closeNow = c.close;

  // Test the levels in force coming into this bar, then install any newly confirmed swing.
  let chUp = 0;
  let chDn = 0;
  const upX = !Number.isNaN(phLvl) && closeNow > phLvl && c.get(close, 1) <= phLvl;
  const dnX = !Number.isNaN(plLvl) && closeNow < plLvl && c.get(close, 1) >= plLvl;
  if (upX && !phX) {
    chUp = bias === -1 ? 1 : 0;
    phX = true;
    bias = 1;
  }
  if (dnX && !plX) {
    chDn = bias === 1 ? 1 : 0;
    plX = true;
    bias = -1;
  }
  const newHi = !Number.isNaN(c.get(msPH));
  const newLo = !Number.isNaN(c.get(msPL));
  if (newHi) {
    phLvl = c.get(high, iMsLen);
    phX = false;
  }
  if (newLo) {
    plLvl = c.get(low, iMsLen);
    plX = false;
  }
  if (confirmed) biasC = bias;

  // Strong / weak high and low: the last confirmed MS pivot, then the extreme since that pivot.
  if (newHi) {
    trTop = c.get(high, iMsLen);
    trTopT = c.get(time, iMsLen);
    for (let k = iMsLen - 1; k >= 0; k--) {
      const h = c.get(high, k);
      if (h > trTop) {
        trTop = h;
        trTopT = c.get(time, k);
      }
    }
  }
  if (newLo) {
    trBot = c.get(low, iMsLen);
    trBotT = c.get(time, iMsLen);
    for (let k = iMsLen - 1; k >= 0; k--) {
      const l = c.get(low, k);
      if (l < trBot) {
        trBot = l;
        trBotT = c.get(time, k);
      }
    }
  }
  if (!Number.isNaN(trTop) && c.high >= trTop) {
    trTop = c.high;
    trTopT = barTime;
  }
  if (!Number.isNaN(trBot) && c.low <= trBot) {
    trBot = c.low;
    trBotT = barTime;
  }

  // Zones move on confirmed closes only.
  let flipEv = 0;
  if (confirmed && !Number.isNaN(atrNow)) {
    // Closes through zones: the first flips, the second deletes. zS holds the last side price closed on, outside
    // the zone; a close on the other side, even after closes inside, is a close through.
    for (let i = zP.length - 1; i >= 0; i--) {
      const s = zS[i];
      const top = zT[i];
      const bot = zB[i];
      const ns = closeNow > top ? -1 : closeNow < bot ? 1 : 0;
      if (ns !== 0 && ns !== s) {
        const x = zX[i] + 1;
        if (x >= iKill) {
          zDel(i);
        } else {
          zX[i] = x;
          zS[i] = ns;
          zL[i] = barIdx;
          flipEv = 1;
        }
      }
    }
    // New pivots.
    const aPivRaw = c.get(atr, iLen);
    const aPiv = Number.isNaN(aPivRaw) ? atrNow : aPivRaw;
    const zph = c.get(zPH);
    if (!Number.isNaN(zph)) {
      zAdd(zph, Math.max(c.get(open, iLen), c.get(close, iLen)), true, c.get(time, iLen), aPiv, atrNow, barIdx, barTime);
    }
    const zpl = c.get(zPL);
    if (!Number.isNaN(zpl)) {
      zAdd(zpl, Math.min(c.get(open, iLen), c.get(close, iLen)), false, c.get(time, iLen), aPiv, atrNow, barIdx, barTime);
    }
    // Age out.
    for (let i = zP.length - 1; i >= 0; i--) {
      if (barIdx - zL[i] > iMaxAge) zDel(i);
    }
  }

  // ── DRAW (last bar only) ─────────────────────────────────────────────────
  if (c.get(barstate.islast) === 1) {
    mLast = c.get(m);
    const dBelow = [];
    const iBelow = [];
    const dAbove = [];
    const iAbove = [];
    for (let i = 0; i < zP.length; i++) {
      if (c.close <= zT[i] && c.close >= zB[i]) drawZone(i, c);
      else if (c.close < zB[i]) {
        dBelow.push(zB[i] - c.close);
        iBelow.push(i);
      } else {
        dAbove.push(c.close - zT[i]);
        iAbove.push(i);
      }
    }
    drawPick(dBelow, iBelow, c);
    drawPick(dAbove, iAbove, c);

    // Labels from low to high; one closer than 1 ATR to the one below it moves up, with a dotted connector.
    if (iPrices && lyP.length > 0) {
      const orderL = lyP.map((_, k) => k).sort((a, b) => lyP[a] - lyP[b]);
      const gap = Number.isNaN(atrNow) ? 0 : atrNow;
      let lastY = NaN;
      const lxT = barTime + 10 * BAR_MS;
      for (const k of orderL) {
        const y = Number.isNaN(lastY) ? lyP[k] : Math.max(lyP[k], lastY + gap);
        if (y !== lyP[k]) {
          line.new(lxT, lyP[k], lxT, y, { xloc: xloc.bar_time, color: color.new(lyC[k], 30), style: line.style_dotted });
        }
        label.new(lxT, y, lyT[k], {
          xloc: xloc.bar_time,
          style: label.style_label_left,
          color: color.new(C_HDR, 20),
          textcolor: lyC[k],
          size: size.small,
        });
        lastY = y;
      }
    }
    lyP.length = 0;
    lyT.length = 0;
    lyC.length = 0;

    if (iSw) {
      const sx = barTime + 20 * BAR_MS;
      if (!Number.isNaN(trTop)) {
        line.new(trTopT, trTop, sx, trTop, { xloc: xloc.bar_time, color: C_RED, style: line.style_dotted });
        label.new(sx, trTop, biasC === -1 ? "Strong High" : "Weak High", {
          xloc: xloc.bar_time, style: label.style_label_down, color: C_NONE, textcolor: C_RED, size: size.tiny,
        });
      }
      if (!Number.isNaN(trBot)) {
        line.new(trBotT, trBot, sx, trBot, { xloc: xloc.bar_time, color: C_GREEN, style: line.style_dotted });
        label.new(sx, trBot, biasC === 1 ? "Strong Low" : "Weak Low", {
          xloc: xloc.bar_time, style: label.style_label_up, color: C_NONE, textcolor: C_GREEN, size: size.tiny,
        });
      }
    }
  }

  chUpOut.push(chUp);
  chDnOut.push(chDn);
  biasOut.push(biasC);
  flipOut.push(confirmed && flipEv === 1 ? 1 : 0);
  return chUp;
});

// ── MOMENTUM SHIFT MARKERS ───────────────────────────────────────────────────
const chUpSeries = seriesOf(chUpOut);
const chDnSeries = seriesOf(chDnOut);
const noneSeries = chUpSeries.mul(0);
const msUp = barstate.isconfirmed.eq(1).and(iMsSrc === "Structure" ? chUpSeries : iMsSrc === "PMO cross" ? pmoUp : noneSeries);
const msDn = barstate.isconfirmed.eq(1).and(iMsSrc === "Structure" ? chDnSeries : iMsSrc === "PMO cross" ? pmoDn : noneSeries);
plotshape(msUp, "MS up", {
  style: shape.labelup, location: location.belowbar, color: C_GREEN, text: "MS", textcolor: "#000000", size: size.small,
});
plotshape(msDn, "MS down", {
  style: shape.labeldown, location: location.abovebar, color: C_RED, text: "MS", textcolor: "#ffffff", size: size.small,
});

// ── CORNER TABLE ─────────────────────────────────────────────────────────────
const tPos = iPos === "Top Left" ? position.top_left
  : iPos === "Top Center" ? position.top_center
    : iPos === "Top Right" ? position.top_right
      : iPos === "Middle Left" ? position.middle_left
        : iPos === "Middle Center" ? position.middle_center
          : iPos === "Middle Right" ? position.middle_right
            : iPos === "Bottom Left" ? position.bottom_left
              : iPos === "Bottom Center" ? position.bottom_center
                : position.bottom_right;
const tb = iTbl ? table.new(tPos, 2, 3, "#00000000", C_BORDER, 1, C_BORDER, 1) : null;
const lastBias = biasOut.length ? biasOut[biasOut.length - 1] : 0;
const mShown = Number.isNaN(mLast) ? 0 : mLast;
if (tb) {
  table.cell(tb, 0, 0, "AreaTarget 1.3.2", { text_color: C_TXT, bgcolor: C_HDR, text_size: size.small });
  table.cell(tb, 1, 0, "zones " + String(iLen) + " · MS " + String(iMsLen), { text_color: C_TXT, bgcolor: C_HDR, text_size: size.small });
  table.cell(tb, 0, 1, "Structure", { text_color: C_TXT, bgcolor: C_ROW, text_size: size.small, text_halign: text.align_left });
  table.cell(tb, 1, 1, lastBias === 1 ? "BULLISH" : lastBias === -1 ? "BEARISH" : "—", {
    text_color: lastBias === 1 ? C_GREEN : lastBias === -1 ? C_RED : C_TXT,
    bgcolor: C_ROW, text_size: size.small, text_halign: text.align_right,
  });
  table.cell(tb, 0, 2, "Tetrad", {
    text_color: C_TXT, bgcolor: C_ROW, text_size: size.small, text_halign: text.align_left,
    tooltip: "Tetrad 1.3 meter, -5 (oversold) to +5 (overbought).",
  });
  table.cell(tb, 1, 2, fSigned(mShown), {
    text_color: color.from_gradient(mShown, -5, 5, C_GREEN, C_RED),
    bgcolor: C_ROW, text_size: size.small, text_halign: text.align_right,
  });
}

// ── ALERTS ───────────────────────────────────────────────────────────────────
alertcondition(msUp, "MS up", "{{ticker}} momentum shift up at the close {{close}}");
alertcondition(msDn, "MS down", "{{ticker}} momentum shift down at the close {{close}}");
alertcondition(barstate.isconfirmed.eq(1).and(seriesOf(flipOut)), "Zone flip", "{{ticker}} closed through a zone at {{close}}; it flipped");

// ── DATA WINDOW ──────────────────────────────────────────────────────────────
plot(msUp.iff(1, msDn.iff(-1, 0)), "AreaTarget MS (1 up, -1 down)", { display: display.data_window });
plot(seriesOf(biasOut), "AreaTarget structure (1 bull, -1 bear)", { display: display.data_window });
plot(m, "AreaTarget Tetrad meter", { display: display.data_window });
plot(chUpSeries.mul(0).add(1.32), "AreaTarget BUILD", { display: display.data_window });
