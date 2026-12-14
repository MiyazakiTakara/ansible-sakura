/* Sakura Reports data visualisation system.
 *
 * One engine (Apache ECharts, vendored, SVG renderer) behind one small API.
 * Every chart is a <figure> with: a question as its title, the plot, a data
 * table twin (always in the DOM, collapsed), a live region for keyboard
 * reading, and optional links from marks to the measurement they come from.
 * Builders only shape data the caller passes in; nothing is computed or
 * invented here. Strings reach the tooltip only through S.esc. */
"use strict";
(() => {
const S = window.Sakura, html = S.html;
const V = S.viz = {};
const specs = new Map();   // id -> { build, scope }
const live = new Map();    // id -> echarts instance, only for charts that are on screen or in an open group
let seq = 0;

/* ------------------------------------------------------------ palette (tokens) */
V.colors = () => {
  const cs = getComputedStyle(document.documentElement);
  const v = (n) => cs.getPropertyValue(n).trim();
  return {
    ink: v("--ink"), ink2: v("--ink-2"), line: v("--line"), surface: v("--surface"), track: v("--chart-track"),
    cat: [1, 2, 3, 4, 5].map((i) => v("--viz-" + i)),
    bar: v("--viz-bar"), accent: v("--accent"),
    status: { OK: v("--viz-ok"), WARNING: v("--viz-warn"), ERROR: v("--viz-err"), UNKNOWN: v("--viz-unk"),
      NOT_RECORDED: v("--viz-notrec"), NA: v("--viz-na"), NOT_RUN: v("--viz-notrun"), SKIPPED: v("--viz-na") },
    sev: { critical: v("--viz-sev-critical"), high: v("--viz-sev-high"), medium: v("--viz-sev-medium"), low: v("--viz-sev-low"), info: v("--viz-sev-info") },
    seq: [v("--viz-seq-0"), v("--viz-seq-1"), v("--viz-seq-1b"), v("--viz-seq-2")], seqInk: v("--viz-seq-ink"),
    band: [v("--viz-band-0"), v("--viz-band-1"), v("--viz-band-2")],
    /* text-bearing state cells reuse the status tag pairs (AA text on tinted fill) */
    tag: { OK: [v("--ok-bg"), v("--ok")], ERROR: [v("--err-bg"), v("--err")], WARNING: [v("--warn-bg"), v("--warn")], NA: [v("--na-bg"), v("--na")] },
  };
};
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const font = "IBM Plex Sans, system-ui, sans-serif";

/* ------------------------------------------------------------ shared option pieces */
const tip = (fmt) => ({
  trigger: "item", confine: true, className: "viz-tip", borderWidth: 0, padding: 0,
  backgroundColor: "transparent", extraCssText: "box-shadow:none", transitionDuration: 0,
  formatter: (p) => fmt(Array.isArray(p) ? p[0] : p),
});
/* Tooltip body: value first, then context lines. Everything escaped. */
V.tipBody = (value, lines = []) => `<div class="viz-tip-in"><b>${S.esc(value)}</b>${lines.filter(Boolean).map((l) => `<span>${S.esc(l)}</span>`).join("")}</div>`;
const axisText = (c) => ({ color: c.ink2, fontFamily: font, fontSize: 12 });
/* phones: fewer value ticks, labels that would collide are dropped (the table keeps every value) */
const narrow = () => window.innerWidth <= 720;
const valueAxis = (c, extra = {}) => ({ type: "value", splitNumber: narrow() ? 3 : 5, ...(narrow() && extra.max === 100 && !extra.interval ? { interval: 50 } : {}), ...extra, axisLabel: { ...axisText(c), hideOverlap: true, ...(extra.axisLabel || {}) }, splitLine: { lineStyle: { color: c.line, width: 1 } },
  axisLine: { show: false }, axisTick: { show: false }, nameTextStyle: axisText(c) });
const catAxis = (c, data, extra = {}) => ({ type: "category", data, axisLabel: { ...axisText(c), color: c.ink }, axisLine: { lineStyle: { color: c.line } },
  axisTick: { show: false }, ...extra });
const base = (c) => ({ animation: false, aria: { enabled: true, decal: { show: false } }, textStyle: { fontFamily: font, color: c.ink2 } });
/* Reference line (threshold): dashed, secondary ink, carries name and number. */
/* pos "start" for vertical lines over an inverted category axis, where the
 * line starts at the top of the plot. */
const refLine = (c, axis, value, label, pos = "end") => ({ [axis]: value, label: { formatter: label, color: c.ink2, fontFamily: font, fontSize: 11,
  position: narrow() ? "insideEndTop" : pos, distance: 4 }, lineStyle: { color: c.ink2, type: [6, 4], width: 1.5 } });
const markLines = (c, refs = [], axis = "xAxis", pos) => refs.length ? { silent: true, symbol: "none", animation: false, data: refs.map((r) => refLine(c, axis, r.value, r.label, pos)) } : undefined;

/* ------------------------------------------------------------ builders */
/* bars: one or more series over categories; stacked when series share stack. */
V.bars = (c, { cats, series, horizontal = false, unit = "", max, refs = [], fmt = (v) => `${v}${unit}`, axisFmt, stacked = false, labels = true, inverse = true, min, forceLegend = false }) => {
  const radius = horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0];
  const last = series.length - 1;
  return {
    ...base(c),
    grid: { left: 8, right: labels && !stacked ? 56 : 16, top: series.length > 1 || forceLegend ? 36 : refs.length ? 24 : 12, bottom: 8, containLabel: true },
    legend: series.length > 1 || forceLegend ? { top: 0, left: 0, icon: "rect", itemWidth: 12, itemHeight: 12, textStyle: { color: c.ink, fontFamily: font, fontSize: 12 }, selectedMode: false } : undefined,
    tooltip: tip((p) => V.tipBody(fmt(p.value), [`${p.seriesName !== "series0" && series.length > 1 ? p.seriesName + ", " : ""}${p.name}`, p.data && p.data.note, p.data && p.data.goto ? "Select to open the measurement" : ""])),
    [horizontal ? "yAxis" : "xAxis"]: catAxis(c, cats, horizontal ? { inverse } : { axisLabel: { ...axisText(c), color: c.ink, interval: 0, hideOverlap: true } }),
    [horizontal ? "xAxis" : "yAxis"]: valueAxis(c, { max, min, minInterval: 1, axisLabel: { ...axisText(c), formatter: axisFmt || (unit ? (v) => `${v}${unit}` : undefined) } }),
    series: series.map((s, i) => ({
      type: "bar", name: s.name, stack: stacked ? "all" : undefined, barMaxWidth: 24, barGap: "20%", barCategoryGap: "35%",
      data: s.data.map((d) => (d && typeof d === "object" ? { ...d, itemStyle: { color: d.color || s.color, ...(d.itemStyle || {}) } } : d)),
      itemStyle: { color: s.color, borderRadius: stacked ? (i === last ? radius : 0) : radius, borderColor: stacked ? c.surface : undefined, borderWidth: stacked ? 1 : 0 },
      emphasis: { focus: "none", itemStyle: { opacity: 0.85 } },
      label: labels && (!stacked || i === last) ? { show: true, position: horizontal ? "right" : "top", color: c.ink, fontFamily: font, fontSize: 12,
        formatter: (p) => (stacked ? fmt(s.totals ? s.totals[p.dataIndex] : p.value) : fmt(typeof p.value === "object" ? p.value.value : p.value)) } : undefined,
      markLine: i === 0 ? markLines(c, refs, horizontal ? "xAxis" : "yAxis", horizontal && inverse ? "start" : "end") : undefined,
    })),
  };
};

/* pie / donut: one whole split into at most 6 disjoint parts. */
V.pie = (c, { items, donut = false, centre, fmt = (v) => String(v) }) => {
  const total = items.reduce((n, i) => n + i.value, 0);
  /* phones: legend below the ring instead of beside it */
  const narrow = window.innerWidth <= 720;
  const cx = narrow ? "50%" : "30%", cy = narrow ? "40%" : "50%";
  return {
    ...base(c),
    tooltip: tip((p) => V.tipBody(`${fmt(p.value)} (${Math.round(p.percent)}%)`, [p.name])),
    legend: { orient: narrow ? "horizontal" : "vertical", ...(narrow ? { left: "center", bottom: 0 } : { right: 0, top: "middle" }), icon: "rect", itemWidth: 12, itemHeight: 12, selectedMode: false,
      textStyle: { color: c.ink, fontFamily: font, fontSize: 12 }, formatter: (n) => { const it = items.find((x) => x.name === n); return `${n}  ${fmt(it.value)}`; } },
    title: donut && centre ? { text: centre[0], subtext: centre[1], left: cx, top: cy, textAlign: "center", textVerticalAlign: "middle",
      textStyle: { color: c.ink, fontFamily: font, fontSize: 28, fontWeight: 600, lineHeight: 30 }, subtextStyle: { color: c.ink2, fontFamily: font, fontSize: 12, lineHeight: 16 }, itemGap: 4 } : undefined,
    series: [{ type: "pie", radius: narrow ? (donut ? ["40%", "62%"] : [0, "62%"]) : donut ? ["52%", "78%"] : [0, "78%"], center: [cx, cy], avoidLabelOverlap: true,
      label: { show: false }, labelLine: { show: false }, padAngle: total > 1 ? 1 : 0,
      itemStyle: { borderColor: c.surface, borderWidth: 2, borderRadius: donut ? 3 : 0 },
      emphasis: { scale: false, itemStyle: { opacity: 0.85 } },
      data: items.map((i) => ({ name: i.name, value: i.value, goto: i.goto, itemStyle: { color: i.color } })) }],
  };
};

/* scatter: one series of named points (hosts), threshold lines on both axes. */
V.scatter = (c, { points, xName, yName, xRefs = [], yRefs = [], unit = "%", max = 100 }) => ({
  ...base(c),
  grid: { left: 36, right: 48, top: 28, bottom: 28, containLabel: true },
  tooltip: tip((p) => V.tipBody(p.data.name, [`${xName}: ${p.data.value[0]}${unit}`, `${yName}: ${p.data.value[1]}${unit}`, p.data.note, p.data.goto ? "Select to open the measurement" : ""])),
  xAxis: valueAxis(c, { name: xName, nameLocation: "middle", nameGap: 26, min: 0, max, axisLabel: { ...axisText(c), formatter: `{value}${unit}` } }),
  yAxis: valueAxis(c, { name: yName, nameLocation: "middle", nameGap: 44, min: 0, max, axisLabel: { ...axisText(c), formatter: `{value}${unit}` } }),
  series: [{ type: "scatter", symbolSize: 12,
    itemStyle: { color: c.cat[0], borderColor: c.surface, borderWidth: 2 },
    /* names every point while there are few; with many, only flagged ones */
    label: { show: points.length <= 12, position: "right", formatter: (p) => p.data.name, color: c.ink, fontFamily: font, fontSize: 12 },
    labelLayout: { hideOverlap: true },
    data: points.map((p) => ({ name: p.name, value: [p.x, p.y], goto: p.goto, note: p.note, itemStyle: p.color ? { color: p.color } : undefined,
      label: points.length > 12 && p.flag ? { show: true } : undefined })),
    markLine: { silent: true, symbol: "none", data: [...xRefs.map((r) => refLine(c, "xAxis", r.value, r.label)), ...yRefs.map((r) => refLine(c, "yAxis", r.value, r.label))] } }],
});

/* Sequential colour with a luminance step at the midpoint: the lower half runs
 * seq-0 to seq-1 under the normal ink, the upper half seq-1b to seq-2 under
 * seq-ink. A continuous ramp must pass a mid luminance where neither ink reaches
 * 4.5:1; the step keeps every cell label at AA (checked for both themes). */
const hex = (h) => [1, 3, 5].map((i) => parseInt(h.trim().slice(i, i + 2), 16));
const mix = (a, b, t) => "#" + hex(a).map((x, i) => Math.round(x + (hex(b)[i] - x) * t).toString(16).padStart(2, "0")).join("");
const seqCell = (c, v, min, max) => {
  const t = Math.min(1, Math.max(0, (v - min) / (max - min || 1)));
  return t <= 0.5 ? { color: mix(c.seq[0], c.seq[1], t * 2), ink: c.ink } : { color: mix(c.seq[2], c.seq[3], (t - 0.5) * 2), ink: c.seqInk };
};

/* heatmap: host x metric, sequential single hue (magnitude) or fixed per-cell colour (state). */
V.heatmap = (c, { xCats, yCats, cells, min = 0, max = 100, fmt = (v) => `${v}%`, labelFmt }) => ({
  ...base(c),
  grid: { left: 8, right: 8, top: 8, bottom: 8, containLabel: true },
  tooltip: tip((p) => V.tipBody(p.data.text || (p.data.value[2] === null ? "No data" : fmt(p.data.value[2])), [`${yCats[p.data.value[1]]}, ${xCats[p.data.value[0]]}`, p.data.note, p.data.goto ? "Select to open the measurement" : ""])),
  xAxis: catAxis(c, xCats, { position: "top", splitArea: { show: false }, axisLabel: { ...axisText(c), color: c.ink, interval: 0, formatter: (v) => (narrow() ? v.replace(" ", "\n") : v), lineHeight: 14 } }),
  yAxis: catAxis(c, yCats, { inverse: true }),

  series: [{ type: "heatmap", data: cells.map((x) => ({ value: [x.x, x.y, x.v], goto: x.goto, note: x.note, text: x.text,
      itemStyle: { color: x.v === null ? c.track : x.color || seqCell(c, x.v, min, max).color },
      label: !x.color && x.v !== null ? { color: seqCell(c, x.v, min, max).ink } : undefined })),
    itemStyle: { borderColor: c.surface, borderWidth: 2, borderRadius: 3 },
    label: { show: true, fontFamily: font, fontSize: 12, formatter: (p) => (labelFmt ? labelFmt(p.data) : p.data.value[2] === null ? "–" : fmt(p.data.value[2])),
      color: c.ink },
    emphasis: { itemStyle: { borderColor: c.ink, borderWidth: 2 } } }],
});

/* bullet: value bar over qualitative threshold bands, one row per item. */
V.bullet = (c, { rows, bands, max = 100, unit = "%", fmt = (v) => `${v}${unit}`, bandLabels = ["below warning", "warning", "high"] }) => {
  const cats = rows.map((r) => r.name);
  const level = (v) => (bands && v >= bands[1] ? 2 : bands && v >= bands[0] ? 1 : 0);
  const colorFor = (v) => (level(v) === 2 ? c.status.ERROR : level(v) === 1 ? c.status.WARNING : c.bar);
  return {
    ...base(c),
    grid: { left: 8, right: 64, top: bands ? 24 : 8, bottom: 8, containLabel: true },
    tooltip: tip((p) => { const r = rows[p.dataIndex]; return V.tipBody(r.text || fmt(r.value), [r.name, bands ? `Rule thresholds ${bands[0]}${unit} and ${bands[1]}${unit}: ${bandLabels[level(r.value)]}` : "No thresholds (not assessed)", r.note, r.goto ? "Select to open the measurement" : ""]); }),
    yAxis: catAxis(c, cats, { inverse: true }),
    xAxis: valueAxis(c, { min: 0, max, axisLabel: { ...axisText(c), formatter: (v) => fmt(v) } }),
    series: [
      ...(bands ? [{ type: "custom", silent: true, z: 1, renderItem: (params, api) => {
        const y = api.coord([0, api.value(0)])[1], h = api.size([0, 1])[1] * 0.62;
        const seg = (a, b, fill) => { const x0 = api.coord([a, 0])[0], x1 = api.coord([Math.min(b, max), 0])[0]; return { type: "rect", shape: { x: x0, y: y - h / 2, width: Math.max(0, x1 - x0), height: h }, style: { fill } }; };
        return { type: "group", children: [seg(0, bands[0], c.band[0]), seg(bands[0], bands[1], c.band[1]), seg(bands[1], max, c.band[2])] };
      }, data: rows.map((_, i) => [i]) }] : []),
      { type: "bar", z: 3, barWidth: 8, data: rows.map((r) => ({ value: r.value, goto: r.goto, itemStyle: { color: colorFor(r.value), borderRadius: [0, 4, 4, 0] } })),
        label: { show: true, position: "right", distance: 6, color: c.ink, fontFamily: font, fontSize: 12, formatter: (p) => rows[p.dataIndex].text || fmt(rows[p.dataIndex].value) },
        markLine: bands ? { silent: true, symbol: "none", data: bands.map((b) => refLine(c, "xAxis", b, `${fmt(b)}`, "start")) } : undefined },
    ],
  };
};

/* dumbbell: two measurements of the same thing per row (before/after, a/b). */
V.dumbbell = (c, { rows, aName, bName, xType = "value", xCats, fmt = (v) => String(v), max, interval, refs = [] }) => {
  const cats = rows.map((r) => r.name);
  const pos = (v) => (xType === "category" ? xCats.indexOf(v) : v);
  return {
    ...base(c),
    grid: { left: 8, right: 24, top: refs.length ? 52 : 36, bottom: 8, containLabel: true },
    legend: { top: 0, left: 0, data: [aName, bName], itemWidth: 12, itemHeight: 12, selectedMode: false, textStyle: { color: c.ink, fontFamily: font, fontSize: 12 } },
    tooltip: tip((p) => { const r = rows[p.dataIndex]; return V.tipBody(`${aName}: ${r.a === null ? "Not recorded" : fmt(r.a)}, ${bName}: ${r.b === null ? "Not recorded" : fmt(r.b)}`, [r.name, r.note, r.goto ? "Select to open the measurement" : ""]); }),
    yAxis: catAxis(c, cats, { inverse: true }),
    xAxis: xType === "category" ? catAxis(c, xCats, { boundaryGap: true, splitLine: { show: true, lineStyle: { color: c.line } } }) : valueAxis(c, { min: 0, max, interval, axisLabel: { ...axisText(c), formatter: (v) => fmt(v) } }),
    series: [
      { type: "custom", silent: true, z: 1, renderItem: (params, api) => {
        const r = rows[params.dataIndex];
        if (r.a === null || r.b === null) return null;
        const p1 = api.coord([pos(r.a), params.dataIndex]), p2 = api.coord([pos(r.b), params.dataIndex]);
        return { type: "line", shape: { x1: p1[0], y1: p1[1], x2: p2[0], y2: p2[1] }, style: { stroke: c.ink2, lineWidth: 2 } };
      }, data: rows.map((_, i) => [i]), markLine: xType === "value" ? markLines(c, refs, "xAxis", "start") : undefined },
      { type: "scatter", name: aName, z: 3, symbolSize: 16, itemStyle: { color: c.surface, borderColor: c.cat[3], borderWidth: 3 },
        data: rows.map((r, i) => ({ value: r.a === null ? null : [pos(r.a), i], goto: r.goto })) },
      { type: "scatter", name: bName, z: 4, symbol: "diamond", symbolSize: 11, itemStyle: { color: c.cat[0], borderColor: c.surface, borderWidth: 2 },
        data: rows.map((r, i) => ({ value: r.b === null ? null : [pos(r.b), i], goto: r.goto })) },
    ],
  };
};

/* histogram: counts in fixed-width bins drawn on a value axis, so a threshold
 * lands exactly on a bin edge; empty bins stay visible as gaps. */
V.histogram = (c, { values, bin = 5, lo = 0, hi = 100, refs = [], unit = "%", what = "values" }) => {
  const n = Math.ceil((hi - lo) / bin);
  const bins = Array.from({ length: n }, (_, i) => ({ a: lo + i * bin, b: lo + (i + 1) * bin, items: [] }));
  values.forEach((v) => bins[Math.min(n - 1, Math.max(0, Math.floor((v.value - lo) / bin)))].items.push(v));
  const level = (b) => (refs.length > 1 && b.a >= refs[1].value ? c.status.ERROR : refs.length && b.a >= refs[0].value ? c.status.WARNING : c.bar);
  const shown = bins.filter((b) => b.items.length);
  return {
    ...base(c),
    grid: { left: 8, right: 24, top: 28, bottom: 8, containLabel: true },
    tooltip: tip((p) => { const b = shown[p.dataIndex]; return V.tipBody(S.plural(b.items.length, what.replace(/s$/, ""), what), [`${b.a}–${b.b}${unit}`, b.items.map((v) => v.name).join(", ")]); }),
    xAxis: valueAxis(c, { min: lo, max: hi, interval: 10, axisLabel: { ...axisText(c), formatter: `{value}${unit}` } }),
    yAxis: valueAxis(c, { minInterval: 1 }),
    series: [{ type: "custom", renderItem: (params, api) => {
        const b = shown[params.dataIndex];
        const p0 = api.coord([b.a, b.items.length]), p1 = api.coord([b.b, 0]);
        return { type: "group", children: [
          { type: "rect", shape: { x: p0[0] + 1, y: p0[1], width: Math.max(1, p1[0] - p0[0] - 2), height: p1[1] - p0[1], r: [4, 4, 0, 0] }, style: { fill: level(b) } },
          { type: "text", style: { text: String(b.items.length), x: (p0[0] + p1[0]) / 2, y: p0[1] - 4, align: "center", verticalAlign: "bottom", fill: c.ink, font: `12px ${font}` } }] };
      }, data: shown.map((b) => [b.a, b.items.length]),
      markLine: refs.length ? { silent: true, symbol: "none", data: refs.map((r) => refLine(c, "xAxis", r.value, r.label)) } : undefined }],
  };
};

/* timeline: one bar per run from its recorded start to finish. */
V.timeline = (c, { rows, t0, t1 }) => {
  const cats = rows.map((r) => r.name);
  return {
    ...base(c),
    grid: { left: 8, right: 24, top: 8, bottom: 8, containLabel: true },
    tooltip: tip((p) => { const r = rows[p.dataIndex]; return V.tipBody(S.duration(r.start, r.end), [r.name, `${S.when(r.start).time} to ${S.when(r.end).time}`, r.note]); }),
    yAxis: catAxis(c, cats, { inverse: true, axisLabel: { ...axisText(c), color: c.ink, width: 220, overflow: "truncate" } }),
    xAxis: { type: "time", min: t0, max: t1, axisLabel: { ...axisText(c), formatter: (v) => S.when(new Date(v).toISOString()).time, hideOverlap: true },
      splitLine: { show: true, lineStyle: { color: c.line } }, axisLine: { show: false }, axisTick: { show: false } },
    series: [{ type: "custom", encode: { x: [1, 2], y: 0 }, renderItem: (params, api) => {
      const i = api.value(0), a = api.coord([api.value(1), i]), b = api.coord([api.value(2), i]);
      const h = Math.min(14, api.size([0, 1])[1] * 0.6);
      const r = rows[params.dataIndex];
      return { type: "rect", shape: { x: a[0], y: a[1] - h / 2, width: Math.max(3, b[0] - a[0]), height: h, r: 3 },
        style: { fill: r.rc ? c.status.ERROR : c.bar } };
    }, data: rows.map((r, i) => ({ value: [i, new Date(r.start).getTime(), new Date(r.end).getTime()], goto: r.goto })) }],
  };
};

/* ------------------------------------------------------------ figure + mount */
/* spec.build(colors) -> { option, summary, table: { head, rows: [[cells...]] }, points: [{ text, s, d, goto }] } */
V.figure = ({ title, sub, build, height = 260, wide = false, note, level = 4 }) => {
  const id = "viz-" + (++seq);
  specs.set(id, { build });
  return html`<figure class="viz${wide ? " viz-wide" : ""}" data-viz="${id}">
    <figcaption>${level === 3 ? html`<h3>${title}</h3>` : html`<h4>${title}</h4>`}${sub ? html`<p>${sub}</p>` : ""}</figcaption>
    <div class="viz-plot" style="height:${height}px" tabindex="0" role="img" data-plot></div>
    <p class="visually-hidden" aria-live="polite" data-live></p>
    ${note ? html`<p class="chart-note">${note}</p>` : ""}
    <p class="chart-note" data-cap hidden></p>
    <details class="viz-data"><summary>Data table</summary><div data-table></div></details>
  </figure>`;
};

/* Lifecycle
 * - mount(): builds every figure's option, data table and accessible summary
 *   (cheap, no ECharts), and initialises ECharts only for figures that are not
 *   inside a closed group. Closed groups cost no SVG and no listeners.
 * - a group opening activates its charts; a group closing disposes them.
 * - one ResizeObserver watches every live plot: it covers window resizing,
 *   device rotation and disclosures changing the plot width.
 * - crossing the 720 px breakpoint rebuilds the options (phone layouts).
 * - reset() disposes everything when the page is re-rendered. */
const ro = new ResizeObserver((entries) => entries.forEach((en) => {
  const chart = live.get(en.target.closest("figure.viz")?.dataset.viz);
  if (chart && en.contentRect.width > 0) chart.resize();
}));
const closedGroup = (fig) => { const d = fig.closest("details.viz-group"); return !!d && !d.open; };
const release = (id) => {
  const chart = live.get(id); if (!chart) return;
  ro.unobserve(chart.getDom()); chart.dispose(); live.delete(id);
};
const activate = (fig) => {
  const out = fig._out; if (!out || fig.hidden || closedGroup(fig)) return;
  const id = fig.dataset.viz, plot = fig.querySelector("[data-plot]");
  let chart = live.get(id);
  if (!chart) {
    chart = echarts.init(plot, null, { renderer: "svg" });
    live.set(id, chart);
    chart.on("click", (p) => { const g = p.data && p.data.goto; if (g && V.onGoto) V.onGoto(g); });
    ro.observe(plot);
  }
  chart.setOption(out.option, true);
};
V.reset = () => { [...live.keys()].forEach(release); specs.clear(); seq = 0; };
V.stats = () => ({ figures: specs.size, live: live.size });

/* Grid rows: two figures share a row only when they are of similar height.
 * A figure left alone in its row (last of an odd count, before a wide one, or
 * next to a figure more than 1.8 times taller or shorter) spans both columns,
 * so no row is left half empty. */
const plotH = (f) => parseFloat(f.querySelector("[data-plot]").style.height) || 260;
V.layout = (root = document) => root.querySelectorAll(".viz-grid").forEach((grid) => {
  const figs = [...grid.children].filter((f) => f.matches("figure.viz") && !f.hidden);
  figs.forEach((f) => f.classList.remove("viz-span"));
  for (let k = 0; k < figs.length; k++) {
    const f = figs[k], next = figs[k + 1];
    if (f.classList.contains("viz-wide")) continue;
    const pairable = next && !next.classList.contains("viz-wide") && Math.max(plotH(f), plotH(next)) / Math.min(plotH(f), plotH(next)) <= 1.8;
    if (pairable) { k++; continue; }
    f.classList.add("viz-span");
  }
});

const renderTable = (t) => html`<div class="table-wrap" tabindex="0"><table class="data"><thead><tr>${t.head.map((h, i) => html`<th scope="col" class="${t.num && t.num.includes(i) ? "num" : ""}">${h}</th>`)}</tr></thead>
  <tbody>${t.rows.map((r) => html`<tr>${r.map((cell, i) => (i === 0 ? html`<th scope="row">${cell}</th>` : html`<td class="${t.num && t.num.includes(i) ? "num" : ""}">${cell}</td>`))}</tr>`)}</tbody></table></div>`;

V.mount = (root = document) => {
  if (!window.echarts) return;
  root.querySelectorAll("figure.viz[data-viz]").forEach((fig) => {
    const spec = specs.get(fig.dataset.viz);
    if (!spec) return;
    const plot = fig.querySelector("[data-plot]");
    const out = spec.build(V.colors());
    fig._out = out;
    fig._points = out.points || [];
    plot.setAttribute("aria-label", out.summary + (fig._points.length ? " Use the arrow keys to read each value." : ""));
    fig.querySelector("[data-table]").innerHTML = renderTable(out.table).v;
    const cap = fig.querySelector("[data-cap]"); cap.textContent = out.cap || ""; cap.hidden = !out.cap;
    fig.hidden = out.empty === true;
    if (fig.hidden) release(fig.dataset.viz);
    if (!fig._kb) { keyboard(fig); fig._kb = true; }
    activate(fig);
  });
  V.layout(root);
  root.querySelectorAll("details.viz-group").forEach((d) => {
    if (d._lazy) return; d._lazy = true;
    d.addEventListener("toggle", () => d.querySelectorAll("figure.viz[data-viz]").forEach((fig) => (d.open ? activate(fig) : release(fig.dataset.viz))));
  });
};
V.refresh = () => V.mount(document);
/* phone and desktop layouts differ in legend position, ticks and labels */
matchMedia("(max-width: 720px)").addEventListener("change", () => { if (specs.size) V.refresh(); });

/* Keyboard: arrows move through the marks, Enter opens the measurement. */
const keyboard = (fig) => {
  const plot = fig.querySelector("[data-plot]"), out = fig.querySelector("[data-live]");
  let i = -1;
  const show = () => {
    const pts = fig._points, chart = live.get(fig.dataset.viz); if (!pts.length || !chart) return;
    const p = pts[i];
    chart.dispatchAction({ type: "downplay" });
    chart.dispatchAction({ type: "highlight", seriesIndex: p.s, dataIndex: p.d });
    chart.dispatchAction({ type: "showTip", seriesIndex: p.s, dataIndex: p.d });
    out.textContent = `${i + 1} of ${pts.length}. ${p.text}${p.goto ? ". Press Enter to open the measurement." : ""}`;
  };
  plot.addEventListener("keydown", (e) => {
    const pts = fig._points; if (!pts.length) return;
    if (["ArrowRight", "ArrowDown"].includes(e.key)) { i = (i + 1) % pts.length; show(); e.preventDefault(); }
    else if (["ArrowLeft", "ArrowUp"].includes(e.key)) { i = (i - 1 + pts.length) % pts.length; show(); e.preventDefault(); }
    else if (e.key === "Home") { i = 0; show(); e.preventDefault(); }
    else if (e.key === "End") { i = pts.length - 1; show(); e.preventDefault(); }
    else if (e.key === "Enter" && i >= 0 && pts[i].goto && V.onGoto) { V.onGoto(pts[i].goto); e.preventDefault(); }
    else if (e.key === "Escape" && live.get(fig.dataset.viz)) { const chart = live.get(fig.dataset.viz); chart.dispatchAction({ type: "hideTip" }); chart.dispatchAction({ type: "downplay" }); out.textContent = ""; i = -1; }
  });
  plot.addEventListener("blur", () => { const chart = live.get(fig.dataset.viz); if (chart) { chart.dispatchAction({ type: "hideTip" }); chart.dispatchAction({ type: "downplay" }); } });
};
})();
