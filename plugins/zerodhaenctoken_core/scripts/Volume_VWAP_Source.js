/*
 * VWAP (Source Volume) — companion study to Volume Histogram.
 *
 * Port of the built-in standard VWAP's calculation (the built-in itself is a module-format
 * indicator, so its code cannot be pasted into an OakScript script; the same maths is written
 * here): cumulative sum(source*volume)/sum(volume) restarted each session (daily here), plus
 * bands at multiples of the weighted standard deviation (or % of VWAP). Like the built-in,
 * the value exists from the day's 1st bar (that bar's source price when its volume is the
 * first in). Differences: the volume is the Source symbol's (empty = chart volume), the
 * source price is the CHART candle's (Source input, default hlc3 like the built-in), and
 * bars with missing source volume are skipped instead of poisoning the cumulative sums.
 *
 * Why a separate study: Volume Histogram is a scale.none (hidden-scale) script so its volume
 * columns sit exactly on the pane bottom; that declaration scale applies to the whole script
 * and would crush a price-scale VWAP onto the volume scale. This companion has no hidden
 * scale, so the VWAP line sits at the correct chart price. Add both studies to one chart.
 */
indicator("VWAP (Source Volume)", { shorttitle: "SrcVWAP", overlay: true, precision: 2 });

const showVwap = input.bool(true, "Show VWAP");
const symbolInput = input.symbol("", "Source symbol", { tooltip: "Empty = chart symbol volume. Pick another symbol (e.g. NFO:NIFTY1!) to weight the chart source price by that symbol's volume." });
const srcMode = input.string("hlc3", "Source", { options: ["hlc3", "hlcc4", "close", "open", "high", "low", "ohlc4"], tooltip: "Chart price weighted by volume (built-in VWAP default: hlc3)." });
const calcMode = input.string("Standard Deviation", "Bands Calculation Mode", { options: ["Standard Deviation", "Percentage"], group: "Bands", tooltip: "Unit of the band distance: standard deviations, or percent of the VWAP with 'Percentage' (a multiplier of 1 = 1%)." });
const showBand1 = input.bool(true, "", { group: "Bands", inline: "band_1" });
const bandMult1 = input.float(1, "Bands Multiplier #1", { group: "Bands", inline: "band_1", minval: 0, step: 0.5 });
const showBand2 = input.bool(false, "", { group: "Bands", inline: "band_2" });
const bandMult2 = input.float(2, "Bands Multiplier #2", { group: "Bands", inline: "band_2", minval: 0, step: 0.5 });
const showBand3 = input.bool(false, "", { group: "Bands", inline: "band_3" });
const bandMult3 = input.float(3, "Bands Multiplier #3", { group: "Bands", inline: "band_3", minval: 0, step: 0.5 });

const sourceSymbol = symbolInput && symbolInput.trim() ? symbolInput : "";
let srcVolume = volume;
if (sourceSymbol) {
  srcVolume = request.security(sourceSymbol, "", () => volume, { ignore_invalid_symbol: true });
}

// Chart source price (built-in VWAP uses the chart bar's source; only its volume is swapped).
let srcPrice = high.add(low).add(close).div(3); // hlc3 (built-in default)
if (srcMode === "hlcc4") srcPrice = high.add(low).add(close.mul(2)).div(4);
else if (srcMode === "close") srcPrice = close;
else if (srcMode === "open") srcPrice = open;
else if (srcMode === "high") srcPrice = high;
else if (srcMode === "low") srcPrice = low;
else if (srcMode === "ohlc4") srcPrice = open.add(high).add(low).add(close).div(4);

const newDay = timeframe.change("D");

// Built-in VWAP core, with its own cumulative state per output series.
const makeVwapSeries = (bandMult, isUpper) => {
  let cumPV = 0;
  let cumVol = 0;
  let cumPPV = 0;
  return eachBar((c) => {
    const isNewDay = c.i === 0 || c.get(newDay) === 1;
    if (isNewDay) { cumPV = 0; cumVol = 0; cumPPV = 0; }
    const src = c.get(srcPrice);
    const vol = c.get(srcVolume);
    if (Number.isFinite(src) && Number.isFinite(vol) && vol > 0) { cumPV += src * vol; cumVol += vol; cumPPV += src * src * vol; }
    if (cumVol <= 0) return NaN;
    const vw = cumPV / cumVol;
    if (bandMult === null) return vw;
    const sd = Math.sqrt(Math.max(0, cumPPV / cumVol - vw * vw));
    const basis = calcMode === "Percentage" ? vw * 0.01 : sd;
    return isUpper ? vw + basis * bandMult : vw - basis * bandMult;
  });
};

const vwap = makeVwapSeries(null, true);
const band1Up = makeVwapSeries(bandMult1, true);
const band1Dn = makeVwapSeries(bandMult1, false);
const band2Up = makeVwapSeries(bandMult2, true);
const band2Dn = makeVwapSeries(bandMult2, false);
const band3Up = makeVwapSeries(bandMult3, true);
const band3Dn = makeVwapSeries(bandMult3, false);

plot(showVwap ? vwap : NaN, "VWAP", { color: "#2962FF", linewidth: 1, style: plot.style_linebr });
plot(showBand1 ? band1Up : NaN, "Upper Band #1", { color: "#4CAF50", linewidth: 1, style: plot.style_linebr });
plot(showBand1 ? band1Dn : NaN, "Lower Band #1", { color: "#4CAF50", linewidth: 1, style: plot.style_linebr });
plot(showBand2 ? band2Up : NaN, "Upper Band #2", { color: "#808000", linewidth: 1, style: plot.style_linebr });
plot(showBand2 ? band2Dn : NaN, "Lower Band #2", { color: "#808000", linewidth: 1, style: plot.style_linebr });
plot(showBand3 ? band3Up : NaN, "Upper Band #3", { color: "#089981", linewidth: 1, style: plot.style_linebr });
plot(showBand3 ? band3Dn : NaN, "Lower Band #3", { color: "#089981", linewidth: 1, style: plot.style_linebr });
