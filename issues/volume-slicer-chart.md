# Feature request — Volume Slicer: a time-and-price sliced volume profile (chart or indicator)

Status: **DRAFT — not filed**. Prepared 28/11/2026 from a chart session on OpenTrader 0.5.3 and a review of the 50charts.in product page. Follows the shape of `.github/ISSUE_TEMPLATE/feature_request.yml` (label: enhancement). File only on the user's explicit instruction.

**Area:** Chart (candles, scales, scrolling, zoom)  ·  **Importance:** I would use it regularly  ·  **Labels:** enhancement

---

### What do you want to do?

I want a **Volume Slicer** view — either as a chart type or as an indicator, whichever fits the app better: a volume profile that is sliced by **both price and time**, so I can see how volume and value redistribute through a trading session instead of one profile for the whole day. The app already offers TPO and Volume Profile both as chart types and as studies, so either presentation would work for me.

The app already has a Session Volume Profile (one profile per session), TPO profiles, a Visible Range Volume Profile, and a Volume footprint (buy/sell cells per bar). What I am missing is a series of profiles, one per time slice, placed next to each other along the time axis, with each slice's Value Area and VWAP marked and a visual cue for who was in control in the first versus the second half of the slice.

I trade index options and futures on NSE with a broker data plugin, and reading how value migrates from one 15- or 30-minute slice to the next is the main reason I would use this.

### Proposed behaviour

1. A **Volume slicer** option presented either in the chart-type menu or in the Indicators dialog as a study — this is a presentation choice, and I have no preference. If it is a chart type, it sits alongside the existing profile and footprint types; if it is an indicator, it behaves like the existing TPO / Volume Profile studies. The existing chart types and studies stay unchanged.
2. A setting for the **slice size**, offering 15min, 30min, 60min, 75min, Daily, Weekly and Monthly (or a custom size), so the profile can match the timeframe I am studying.
3. Each slice shows a horizontal volume profile: price rows on the vertical axis, volume as the length of each row, and a clear **Point of Control**, **Value Area High / Low** and **VWAP** for that slice.
4. The volume rows are **colour-coded from the VWAP of the first half against the VWAP of the second half** of the slice, so a shift in control within the slice is visible at a glance.
5. Slices are placed side by side along the time axis and keep their own scale and labels, so the movement of the value area from slice to slice can be read directly.
6. The profile should be built from the **finest intraday data the symbol actually has** — ticks when the source serves them, otherwise the smallest seconds interval, otherwise 1-minute bars — with graceful degradation when only coarse data exists. This is the same data-selection problem as issue #426; that request covers the footprint chart's sub-bars, and this one is a separate view that would benefit from the same underlying choice.
7. For Daily / Weekly / Monthly slices, build from the daily series the app already loads, as the other profile chart types do.

### Do you know another charting app that does this?

Yes — **50charts.in**, a paid AmiBroker plugin aimed at Indian markets. Their product page describes the feature as:

> "Volume sliced by Time & Price, in timeframes - 15min, 30min, 60min, 75min, Daily, Weekly & Monthly. It also highlights Value Area, VWAP, color coded profile based on VWAP of first and second half of the candle. Volume Slicer chart works with Tick level accuracy."

Their stated prerequisite is a 1-minute or tick data provider into AmiBroker; their FAQ says Volume Profile and Volume Slicer can run on a 1-minute or a 1-tick chart, with tick data giving better accuracy. That is the behaviour I am asking for, not a request to reproduce their implementation. The app's own Visible Range Volume Profile and price-anchored profile primitives show that the rendering side is already partly in place.

### Area of the app

Chart (candles, scales, scrolling, zoom) — a new chart type in the chart-type menu, or an indicator alongside the TPO / Volume Profile studies, depending on how it is delivered. Either way it has its own settings in the chart settings dialog or the study's input dialog.

### Importance

I would use it regularly — it is the view I would open first for intraday index and option analysis.

### Workarounds you use today

- Open several charts at different times of day and compare their Session Volume Profiles and Visible Range profiles manually.
- Use the Volume footprint chart's per-bar cells to infer intraday volume distribution, which does not show a sliced profile, a value area or a VWAP per slice.
- Use an external AmiBroker-based tool (50charts) with a separate tick-data vendor, which means maintaining a second charting setup and data feed.

### Anything else

- This is a **separate request from #426**: that one asks the Volume footprint chart to use the finest available sub-bar data; this one asks for the Volume Slicer view. They are related through the data source, but each can be planned and closed on its own.
- I have no strong preference between a chart type and an indicator — the app already offers TPO and Volume Profile in both forms, so matching either pattern is fine. The data and the displayed behaviour are what matter to me.
- The app already has the building blocks for the rendering side: Session Volume Profile and TPO chart types, the Visible Range Volume Profile study and the pane-anchored profile primitives used by built-in studies.
- A screenshot of the reference result is on the 50charts product page (`feature8.jpg` on https://www.50charts.in/); I have not attached one here.
- Data honesty: if the source supplies no tick or seconds data, the profile will be an approximation from 1-minute bars, as with the app's other volume profiles. The slice's Value Area and VWAP should be clearly computed from whatever data was actually used.
