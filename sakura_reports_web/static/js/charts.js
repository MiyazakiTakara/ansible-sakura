/* Sakura Reports: interactive charts over the server-rendered figures (issue #41, stage 9).
 *
 * Every figure is already complete without this file: static bars where a
 * chart form exists, a data table, and notes for values that are not drawn.
 * This file reads the typed chart spec the server put next to each figure
 * (<script type="application/json" data-chart-spec>) and draws it with the
 * vendored Apache ECharts (SVG renderer, no CDN).
 *
 * - One builder per chart kind; the playbook a chart came from is never read.
 * - Builders only place recorded values. A missing value stays missing; the
 *   only arithmetic is counting rows again when the host filter narrows them,
 *   and a row total of counts the server already keeps apart.
 * - Every text shown in a tooltip or read aloud was formatted by the server
 *   and is escaped here before ECharts sees it.
 * - Lifecycle: a chart starts when its figure is on screen in an open group,
 *   is disposed when its group closes, resizes with one ResizeObserver, and
 *   redraws when the theme, the phone breakpoint or the host filter changes.
 */
(function () {
  "use strict";
  if (!window.echarts || !window.JSON || !window.ResizeObserver) return;
  var echarts = window.echarts;
  var FONT = "IBM Plex Sans, system-ui, sans-serif";
  var KINDS = { bars: 1, bullet: 1, stacked: 1, pie: 1, donut: 1, histogram: 1, scatter: 1, heatmap: 1, dumbbell: 1, timeline: 1 };
  var figures = [];
  var selected = null;  // null: every host; otherwise an object of selected host names
  var allHosts = [];
  var palette = null;
  var narrowQuery = window.matchMedia("(max-width: 720px)");
  var darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

  /* ---------------------------------------------------------------- text */
  function esc(value) {
    return String(value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function tipBody(value, lines) {
    return '<div class="viz-tip-in"><b>' + esc(value) + "</b>" + (lines || []).filter(Boolean).map(function (l) {
      return "<span>" + esc(l) + "</span>";
    }).join("") + "</div>";
  }
  var MINUS = "−";
  function number(value, decimals) {
    var text = Math.abs(value).toLocaleString("en-GB", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
    return (value < 0 && /[1-9]/.test(text) ? MINUS : "") + text;
  }
  function compact(value) {
    var steps = [[1e12, "T"], [1e9, "G"], [1e6, "M"], [1e3, "k"]];
    for (var i = 0; i < steps.length; i++) {
      if (Math.abs(value) >= steps[i][0]) {
        var shown = value / steps[i][0];
        return number(shown, Math.abs(shown) >= 10 ? 0 : 1) + steps[i][1];
      }
    }
    return number(value, Number.isInteger(value) ? 0 : 1);
  }
  function plural(n, one, many) { return n + " " + (n === 1 ? one : many || one + "s"); }

  /* ---------------------------------------------------------------- colours from the design tokens */
  function colors() {
    if (palette) return palette;
    var cs = getComputedStyle(document.documentElement);
    var v = function (n) { return cs.getPropertyValue(n).trim(); };
    palette = {
      ink: v("--ink"), ink2: v("--ink-2"), line: v("--line"), surface: v("--surface"), track: v("--chart-track"),
      tone: {
        bar: v("--viz-bar"), ok: v("--viz-ok"), warn: v("--viz-warn"), err: v("--viz-err"), unk: v("--viz-unk"),
        na: v("--viz-na"), notrec: v("--viz-notrec"), notrun: v("--viz-notrun"),
        c0: v("--viz-1"), c1: v("--viz-2"), c2: v("--viz-3"), c3: v("--viz-4"), c4: v("--viz-5"),
        critical: v("--viz-sev-critical"), high: v("--viz-sev-high"), medium: v("--viz-sev-medium"),
        low: v("--viz-sev-low"), info: v("--viz-sev-info"),
        "band-0": v("--viz-band-0"), "band-1": v("--viz-band-1"), "band-2": v("--viz-band-2")
      },
      tag: { ok: [v("--ok-bg"), v("--ok")], err: [v("--err-bg"), v("--err")], warn: [v("--warn-bg"), v("--warn")],
             na: [v("--na-bg"), v("--na")] },
      seq: [v("--viz-seq-0"), v("--viz-seq-1"), v("--viz-seq-1b"), v("--viz-seq-2")], seqInk: v("--viz-seq-ink")
    };
    return palette;
  }
  function tone(c, name) { return c.tone[name] || c.tone.bar; }
  /* Sequential ramp with a luminance step at the midpoint, so every cell label keeps AA contrast (DESIGN.md 5a). */
  function rgb(h) { h = h.replace("#", ""); return [0, 2, 4].map(function (i) { return parseInt(h.slice(i, i + 2), 16); }); }
  function mix(a, b, t) {
    var x = rgb(a), y = rgb(b);
    return "#" + x.map(function (n, i) { return Math.round(n + (y[i] - n) * t).toString(16).padStart(2, "0"); }).join("");
  }
  function seqCell(c, v, lo, hi) {
    var t = Math.min(1, Math.max(0, (v - lo) / ((hi - lo) || 1)));
    return t <= 0.5 ? { fill: mix(c.seq[0], c.seq[1], t * 2), ink: c.ink } : { fill: mix(c.seq[2], c.seq[3], (t - 0.5) * 2), ink: c.seqInk };
  }

  /* ---------------------------------------------------------------- shared option pieces */
  function narrow() { return narrowQuery.matches; }
  /* The plot's accessible name: ECharts writes it from aria.label.description on every draw. */
  function describe(spec) { return spec.summary + " Use the arrow keys to read each value, and Enter to open its measurement."; }
  function base(c, spec) {
    return { animation: false, textStyle: { fontFamily: FONT, color: c.ink2 },
             aria: { enabled: true, label: { description: describe(spec) }, decal: { show: false } } };
  }
  function tooltip(format) {
    return { trigger: "item", confine: true, className: "viz-tip", borderWidth: 0, padding: 0,
             backgroundColor: "transparent", extraCssText: "box-shadow:none", transitionDuration: 0, hideDelay: 0,
             formatter: function (p) { return format(Array.isArray(p) ? p[0] : p); } };
  }
  function axisText(c) { return { color: c.ink2, fontFamily: FONT, fontSize: 12 }; }
  function valueAxis(c, extra) {
    extra = extra || {};
    var out = { type: "value", splitNumber: narrow() ? 3 : 5, axisLine: { show: false }, axisTick: { show: false },
                splitLine: { lineStyle: { color: c.line, width: 1 } }, nameTextStyle: axisText(c) };
    Object.keys(extra).forEach(function (k) { out[k] = extra[k]; });
    out.axisLabel = Object.assign({ hideOverlap: true }, axisText(c), extra.axisLabel || {});
    return out;
  }
  function catAxis(c, data, extra) {
    var out = { type: "category", data: data, axisLine: { lineStyle: { color: c.line } }, axisTick: { show: false },
                axisLabel: Object.assign({}, axisText(c), { color: c.ink }) };
    Object.keys(extra || {}).forEach(function (k) { out[k] = extra[k]; });
    return out;
  }
  /* Threshold lines carry their number; the note under the chart names them. The numbers sit
     above the plot in steps, so close thresholds never collide with each other or the axis. */
  var STEP = 13;
  function refLine(c, axis, ref, position, k, i) {
    var d = {};
    d[axis] = ref.value * (k || 1);
    d.label = { formatter: ref.short || ref.label, color: c.ink2, fontFamily: FONT, fontSize: 11, position: position, distance: 4 + STEP * (i || 0) };
    d.lineStyle = { color: c.ink2, type: [6, 4], width: 1.5 };
    return d;
  }
  /* ``top``: the end of a vertical line that is at the top of the plot ("start" over an inverted category axis). */
  function markLines(c, refs, axis, k, top) {
    return refs && refs.length ? { z: 2, silent: true, symbol: "none", animation: false,
      data: refs.map(function (r, i) { return refLine(c, axis, r, top, k, i); }) } : undefined;
  }
  function refsRoom(refs) { return refs && refs.length ? 14 + STEP * refs.length : 8; }
  /* Axis ticks in the display unit: whole numbers print without decimals. */
  function tickFormat(a) {
    return function (v) {
      var t = a.compact ? compact(v) : number(v, Number.isInteger(v) ? 0 : Math.min(2, Math.max(1, a.decimals)));
      return a.unit ? t + a.sep + a.unit : t;
    };
  }
  /* A round step for about ``n`` intervals up to ``x``, and the axis end on that step. */
  function niceStep(x, n) {
    var raw = x / n, p = Math.pow(10, Math.floor(Math.log10(raw)));
    var steps = [1, 2, 2.5, 5, 10];
    for (var i = 0; i < steps.length; i++) if (steps[i] * p >= raw) return steps[i] * p;
    return 10 * p;
  }
  function goHint(g) { return g ? "Select to open the measurement" : ""; }
  /* The plot width the builder draws for, set before each build. */
  var plotWidth = 600;
  var measure = null;
  function textWidth(t) {
    if (!measure) { measure = document.createElement("canvas").getContext("2d"); }
    if (!measure) return t.length * 7;
    measure.font = "12px " + FONT;
    return measure.measureText(t).width;
  }
  /* Room above the plot for a legend that wraps: items are laid out as ECharts does (icon, gap, text, item gap). */
  function legendRoom(names) {
    var rows = 1, x = 5;
    names.forEach(function (n) {
      var w = 12 + 5 + textWidth(n) + 10;
      if (x + w > plotWidth - 5 && x > 5) { rows += 1; x = 5; }
      x += w;
    });
    return 5 + rows * 22 + 8;
  }
  function legend(c, names) {
    return { top: 0, left: 0, data: names, icon: "rect", itemWidth: 12, itemHeight: 12, selectedMode: false,
             textStyle: { color: c.ink, fontFamily: FONT, fontSize: 12 } };
  }

  /* ---------------------------------------------------------------- the host filter applied to a spec */
  /* ``active``: the selection the builder being run applies; only Visual summary charts follow the filter. */
  var active = null;
  function shown(host) { return active === null || (host !== null && host !== undefined && host !== "" && !!active[host]); }
  function filterRows(rows) { return active === null ? rows : rows.filter(function (r) { return shown(r.host); }); }

  /* ---------------------------------------------------------------- builders: spec -> { option, points, height, empty } */
  var build = {};

  build.bars = function (c, spec) {
    if (spec.orient === "v") return categoryBars(c, spec);
    var all = filterRows(spec.rows);
    var rows = all.slice(0, spec.cap || all.length);
    if (!rows.length) return { empty: true };
    var bullet = spec.kind === "bullet" && spec.bands && spec.bands.length;
    var k = spec.axis.factor;  // values are drawn in the display unit, so the axis gets round ticks
    var refMax = k * Math.max.apply(null, [spec.max].concat((spec.refs || []).map(function (r) { return r.value; })));
    var percent = spec.axis.unit === "%" && spec.min === 0 && spec.max === 100;
    var top = 0;
    all.forEach(function (r) { top = Math.max(top, r.value * k); });
    top = Math.max(top, refMax);
    var parts = narrow() ? 3 : 5;
    var step = percent ? (narrow() ? 50 : 25) : top > 0 ? niceStep(top, parts) : 1;
    if (spec.axis.decimals === 0) step = Math.max(1, Math.round(step));
    var maxOf = percent ? 100 : Math.max(step, Math.ceil(top / step) * step);
    var series = [];
    if (bullet) {
      series.push({ type: "custom", silent: true, z: 1, data: rows.map(function (_, i) { return [i]; }),
        renderItem: function (params, api) {
          var y = api.coord([0, api.value(0)])[1], h = api.size([0, 1])[1] * 0.62;
          return { type: "group", children: spec.bands.map(function (b) {
            var x0 = api.coord([b.from * k, 0])[0], x1 = api.coord([b.to * k, 0])[0];
            return { type: "rect", shape: { x: x0, y: y - h / 2, width: Math.max(0, x1 - x0), height: h }, style: { fill: tone(c, b.tone) } };
          }) };
        } });
    }
    var barIndex = series.length;
    series.push({
      type: "bar", z: 3, barMaxWidth: bullet ? 8 : 22, barCategoryGap: "35%",
      data: rows.map(function (r) {
        return { value: r.value * k, goto: r.goto, itemStyle: { color: tone(c, r.tone), borderRadius: r.value < 0 ? [4, 0, 0, 4] : [0, 4, 4, 0] } };
      }),
      /* On a surface patch, so a threshold line or band behind the number never strikes it through. */
      label: { show: true, position: "right", distance: 4, color: c.ink, fontFamily: FONT, fontSize: 12,
               backgroundColor: c.surface, padding: [2, 3], borderRadius: 2,
               formatter: function (p) { return rows[p.dataIndex].text; } },
      emphasis: { focus: "none", itemStyle: { opacity: 0.85 } },
      markLine: markLines(c, spec.refs, "xAxis", k, "start"),
      markArea: spec.zone ? { silent: true, itemStyle: { color: c.tone["band-2"] },
        label: { show: true, position: "insideTop", color: c.ink2, fontFamily: FONT, fontSize: 11, formatter: spec.zone.label },
        data: [[{ xAxis: spec.zone.from * k }, { xAxis: spec.zone.to * k }]] } : undefined
    });
    var o = base(c, spec);
    o.grid = { left: 8, right: 72, top: refsRoom(spec.refs), bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) {
      var r = rows[p.dataIndex];
      if (!r) return "";
      var band = bullet ? spec.bands.filter(function (b) { return r.value >= b.from && r.value < b.to; })[0] : null;
      return tipBody(r.text, [r.label, band ? "Rule thresholds: " + band.label : "", goHint(r.goto)]);
    });
    o.yAxis = catAxis(c, rows.map(function (r) { return r.label; }), { inverse: true,
      axisLabel: Object.assign({}, axisText(c), { color: c.ink, width: narrow() ? 110 : 200, overflow: "truncate" }) });
    var lo = Math.min(0, spec.min * k);
    o.xAxis = valueAxis(c, { min: lo < 0 ? -Math.ceil(-lo / step) * step : 0, max: maxOf, interval: step,
                             axisLabel: { formatter: tickFormat(spec.axis) } });
    o.series = series;
    return { option: o, height: Math.max(140, rows.length * (bullet ? 30 : 28) + 56),
             points: rows.map(function (r, i) { return { s: barIndex, d: i, text: r.label + ": " + r.text, goto: r.goto }; }),
             filtered: all.length, capped: all.length > rows.length ? rows.length : 0 };
  };
  build.bullet = build.bars;

  /* How many hosts or items hold each value of a category field: vertical bars, recounted under the host filter. */
  function categoryBars(c, spec) {
    var counts = spec.rows.map(function () { return 0; });
    if (active === null) counts = spec.rows.map(function (r) { return r.value; });
    else spec.facts.forEach(function (f) { if (shown(f[1])) counts[f[0]] += 1; });
    var total = counts.reduce(function (a, b) { return a + b; }, 0);
    if (!total) return { empty: true };
    var rows = spec.rows.map(function (r, i) { return { label: r.label, value: counts[i], text: counts[i] + " of " + total + " " + spec.of }; })
      .filter(function (r) { return r.value > 0; });
    var o = base(c, spec);
    o.grid = { left: 8, right: 16, top: 24, bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) { var r = rows[p.dataIndex]; return tipBody(r.text, [r.label]); });
    o.xAxis = catAxis(c, rows.map(function (r) { return r.label; }), { axisLabel: Object.assign({}, axisText(c), { color: c.ink, interval: 0, hideOverlap: true }) });
    o.yAxis = valueAxis(c, { min: 0, max: total, minInterval: 1 });
    o.series = [{ type: "bar", barMaxWidth: 40, data: rows.map(function (r) { return { value: r.value, itemStyle: { color: c.tone.bar, borderRadius: [4, 4, 0, 0] } }; }),
      label: { show: true, position: "top", color: c.ink, fontFamily: FONT, fontSize: 12 }, emphasis: { itemStyle: { opacity: 0.85 } } }];
    return { option: o, height: 240, points: rows.map(function (r, i) { return { s: 0, d: i, text: r.label + ": " + r.text }; }) };
  }

  build.stacked = function (c, spec) {
    var cats = spec.categories, series = spec.series;
    var data;
    if (spec.scope === "tally" && active !== null) {
      /* Per check: count each (check, host, state) pair of the selected hosts again; a pair has one state. */
      var keyIndex = {};
      series.forEach(function (s, j) { keyIndex[s.key] = j; });
      data = series.map(function () { return cats.map(function () { return 0; }); });
      spec.pairs.forEach(function (p) { if (shown(p[1]) && keyIndex[p[2]] !== undefined) data[keyIndex[p[2]]][p[0]] += 1; });
    } else {
      data = series.map(function (s) { return s.data.slice(); });
    }
    var keep = cats.map(function (cat, i) {
      var any = data.some(function (d) { return d[i]; });
      return any && (spec.scope !== "rows" || shown(cat.host));
    });
    var idx = cats.map(function (_, i) { return i; }).filter(function (i) { return keep[i]; });
    if (!idx.length) return { empty: true };
    var used = series.map(function (s, j) { return idx.some(function (i) { return data[j][i]; }); });
    var totals = idx.map(function (i) { return data.reduce(function (n, d) { return n + (d[i] || 0); }, 0); });
    var last = -1;
    used.forEach(function (u, j) { if (u) last = j; });
    var o = base(c, spec);
    var names = series.filter(function (_, j) { return used[j]; }).map(function (s) { return s.name; });
    o.legend = legend(c, names);
    o.grid = { left: 8, right: 48, top: legendRoom(names), bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) {
      var i = idx[p.dataIndex], cat = cats[i];
      return tipBody(p.seriesName + ": " + p.value, [cat.label, "Row total " + totals[p.dataIndex], goHint(cat.goto)]);
    });
    o.yAxis = catAxis(c, idx.map(function (i) { return cats[i].label; }), { inverse: true,
      axisLabel: Object.assign({}, axisText(c), { color: c.ink, width: narrow() ? 110 : 200, overflow: "truncate" }) });
    o.xAxis = valueAxis(c, { min: 0, minInterval: 1 });
    var points = [];
    o.series = series.map(function (s, j) {
      if (!used[j]) return { type: "bar", name: s.name, stack: "all", data: [] };
      idx.forEach(function (i, k) { if (data[j][i]) points.push({ s: j, d: k, text: cats[i].label + ", " + s.name + ": " + data[j][i], goto: cats[i].goto }); });
      return { type: "bar", name: s.name, stack: "all", barMaxWidth: 22, barCategoryGap: "35%",
        itemStyle: { color: tone(c, s.tone), borderColor: c.surface, borderWidth: 1, borderRadius: j === last ? [0, 4, 4, 0] : 0 },
        emphasis: { focus: "none", itemStyle: { opacity: 0.85 } },
        data: idx.map(function (i) { var v = data[j][i]; return v ? { value: v, goto: cats[i].goto } : null; }) };
    });
    /* Row totals: a zero-length bar at the end of every stack carries the label, so each row shows its total. */
    o.series.push({ type: "bar", name: "Total", stack: "all", silent: true, tooltip: { show: false }, barMaxWidth: 22,
      itemStyle: { color: "transparent" }, data: idx.map(function () { return 0; }),
      label: { show: true, position: "right", color: c.ink, fontFamily: FONT, fontSize: 12,
               formatter: function (p) { return String(totals[p.dataIndex]); } } });
    points.sort(function (a, b) { return a.d - b.d || a.s - b.s; });
    return { option: o, height: Math.max(150, idx.length * 28 + 64), points: points, filtered: idx.length };
  };

  function pie(c, spec) {
    var items = spec.items.map(function (it) {
      var v = it.value;
      if (active !== null) {
        v = 0;
        Object.keys(it.hosts).forEach(function (h) { if (shown(h)) v += it.hosts[h]; });
      }
      return { name: it.name, value: v, tone: it.tone };
    }).filter(function (it) { return it.value > 0; });
    if (!items.length) return { empty: true };
    var total = items.reduce(function (n, i) { return n + i.value; }, 0);
    var donut = spec.kind === "donut", small = narrow();
    var cx = small ? "50%" : "30%", cy = small ? "40%" : "50%";
    var o = base(c, spec);
    o.tooltip = tooltip(function (p) { return tipBody(plural(p.value, "finding") + " (" + Math.round(p.percent) + "%)", [p.name]); });
    o.legend = { orient: small ? "horizontal" : "vertical", icon: "rect", itemWidth: 12, itemHeight: 12, selectedMode: false,
                 textStyle: { color: c.ink, fontFamily: FONT, fontSize: 12 },
                 formatter: function (n) { var it = items.filter(function (x) { return x.name === n; })[0]; return n + "  " + (it ? it.value : ""); } };
    if (small) { o.legend.left = "center"; o.legend.bottom = 0; } else { o.legend.right = 0; o.legend.top = "middle"; }
    if (donut) o.title = { text: String(total), subtext: total === 1 ? "finding" : "findings", left: cx, top: cy, textAlign: "center", textVerticalAlign: "middle",
                           textStyle: { color: c.ink, fontFamily: FONT, fontSize: 28, fontWeight: 600, lineHeight: 30 },
                           subtextStyle: { color: c.ink2, fontFamily: FONT, fontSize: 12, lineHeight: 16 }, itemGap: 4 };
    o.series = [{ type: "pie", radius: small ? (donut ? ["40%", "62%"] : [0, "62%"]) : (donut ? ["52%", "78%"] : [0, "78%"]),
      center: [cx, cy], label: { show: false }, labelLine: { show: false }, padAngle: total > 1 ? 1 : 0,
      itemStyle: { borderColor: c.surface, borderWidth: 2, borderRadius: donut ? 3 : 0 },
      emphasis: { scale: false, itemStyle: { opacity: 0.85 } },
      data: items.map(function (it) { return { name: it.name, value: it.value, itemStyle: { color: tone(c, it.tone) } }; }) }];
    return { option: o, height: small ? 300 : 240,
             points: items.map(function (it, i) { return { s: 0, d: i, text: it.name + ": " + plural(it.value, "finding") }; }) };
  }
  build.pie = pie;
  build.donut = pie;

  build.histogram = function (c, spec) {
    var bins = spec.bins.map(function (b) { return { from: b.from, to: b.to, tone: b.tone, text: b.text, labels: [], count: 0 }; });
    spec.items.forEach(function (it) { if (shown(it[1])) { bins[it[0]].count += 1; bins[it[0]].labels.push(it[2]); } });
    var drawn = bins.filter(function (b) { return b.count; });
    if (!drawn.length) return { empty: true };
    var unit = spec.axis.unit, fmt = tickFormat(spec.axis), k = spec.axis.factor;
    var top = Math.max.apply(null, drawn.map(function (b) { return b.count; }));
    var o = base(c, spec);
    o.grid = { left: 8, right: 24, top: 28, bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) {
      var b = drawn[p.dataIndex];
      var names = b.labels.length > 12 ? b.labels.slice(0, 12).join(", ") + " and " + (b.labels.length - 12) + " more" : b.labels.join(", ");
      return tipBody(plural(b.count, spec.what.replace(/s$/, ""), spec.what), [b.text, names]);
    });
    o.xAxis = valueAxis(c, { min: spec.lo * k, max: spec.hi * k, interval: unit === "%" ? (narrow() ? 25 : 10) : undefined,
                             axisLabel: { formatter: fmt } });
    o.yAxis = valueAxis(c, { minInterval: 1, min: 0, max: top + Math.max(1, Math.ceil(top * 0.15)) });
    o.series = [{ type: "custom", data: drawn.map(function (b) { return [b.from * k, b.count, b.to * k]; }),
      encode: { x: [0, 2], y: 1 },
      renderItem: function (params, api) {
        var b = drawn[params.dataIndex];
        var p0 = api.coord([b.from * k, b.count]), p1 = api.coord([b.to * k, 0]);
        return { type: "group", children: [
          { type: "rect", shape: { x: p0[0] + 1, y: p0[1], width: Math.max(1, p1[0] - p0[0] - 2), height: p1[1] - p0[1], r: [4, 4, 0, 0] },
            style: { fill: tone(c, b.tone) } },
          { type: "text", silent: true, style: { text: String(b.count), x: (p0[0] + p1[0]) / 2, y: p0[1] - 4, align: "center", verticalAlign: "bottom",
            fill: c.ink, font: "12px " + FONT } }] };
      },
      markLine: markLines(c, spec.refs, "xAxis", k, "end") }];
    o.grid.top = Math.max(28, refsRoom(spec.refs));
    return { option: o, height: 260, points: drawn.map(function (b, i) { return { s: 0, d: i, text: b.text + ": " + plural(b.count, spec.what.replace(/s$/, ""), spec.what) }; }) };
  };

  build.scatter = function (c, spec) {
    var pts = filterRows(spec.points);
    if (!pts.length) return { empty: true };
    var o = base(c, spec);
    var pct = function (v) { return v + "%"; };
    o.grid = { left: 36, right: 48, top: 28, bottom: 28, containLabel: true };
    o.tooltip = tooltip(function (p) { var q = pts[p.dataIndex]; return tipBody(q.name, [spec.x.name + ": " + q.xtext, spec.y.name + ": " + q.ytext, goHint(q.goto)]); });
    o.xAxis = valueAxis(c, { name: spec.x.name, nameLocation: "middle", nameGap: 26, min: 0, max: spec.x.max, axisLabel: { formatter: pct } });
    o.yAxis = valueAxis(c, { name: spec.y.name, nameLocation: "middle", nameGap: 44, min: 0, max: spec.y.max, axisLabel: { formatter: pct } });
    var many = pts.length > 12;
    /* With many points only those at or past a threshold are named, and only while they stay few and
       there is room: crowded names would cover each other. The tooltip and keyboard name every point. */
    var flagged = pts.filter(function (q) { return q.flag; }).length;
    var nameFlagged = many && !narrow() && flagged <= 6;
    o.series = [{ type: "scatter", z: 3, symbolSize: 12, itemStyle: { color: c.tone.c0, borderColor: c.surface, borderWidth: 2 },
      label: { show: !many, position: "right", formatter: function (p) { return p.data.name; }, color: c.ink, fontFamily: FONT, fontSize: 12,
        backgroundColor: c.surface, padding: [3, 4], lineHeight: 14, borderRadius: 2 },  // a threshold line never strikes a host name
      labelLayout: { hideOverlap: true },
      data: pts.map(function (q) { return { name: q.name, value: [q.x, q.y], goto: q.goto, label: nameFlagged && q.flag ? { show: true } : undefined }; }) },
      /* The threshold lines sit in their own series below the points and their labels. */
      { type: "scatter", z: 1, silent: true, data: [], tooltip: { show: false }, markLine: { z: 1, silent: true, symbol: "none", animation: false,
        data: (spec.x.refs || []).map(function (r, i) { return refLine(c, "xAxis", r, "end", 1, i); })
          .concat((spec.y.refs || []).map(function (r) { return refLine(c, "yAxis", r, "end", 1, 0); })) } }];
    o.grid.top = Math.max(28, refsRoom(spec.x.refs));
    return { option: o, height: 320, filtered: pts.length,
             points: pts.map(function (q, i) { return { s: 0, d: i, text: q.name + ": " + spec.x.name + ": " + q.xtext + ", " + spec.y.name + ": " + q.ytext, goto: q.goto }; }) };
  };

  build.heatmap = function (c, spec) {
    var rowIdx = [];
    spec.rows.forEach(function (r, i) { if (shown(r.host)) rowIdx.push(i); });
    if (!rowIdx.length) return { empty: true };
    var pos = {};
    rowIdx.forEach(function (i, k) { pos[i] = k; });
    var cells = spec.cells.filter(function (x) { return pos[x.y] !== undefined; });
    var o = base(c, spec);
    o.grid = { left: 8, right: 8, top: 8, bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) {
      var x = cells[p.dataIndex], r = spec.rows[x.y];
      return tipBody(x.text, [r.label + ", " + spec.columns[x.x], goHint(r.goto)]);
    });
    o.xAxis = catAxis(c, spec.columns, { position: "top", axisLabel: Object.assign({}, axisText(c), { color: c.ink, interval: 0,
      formatter: function (v) { return narrow() ? v.replace(" ", "\n") : v; }, lineHeight: 14 }) });
    o.yAxis = catAxis(c, rowIdx.map(function (i) { return spec.rows[i].label; }), { inverse: true,
      axisLabel: Object.assign({}, axisText(c), { color: c.ink, width: narrow() ? 96 : 180, overflow: "truncate" }) });
    o.series = [{ type: "heatmap", itemStyle: { borderColor: c.surface, borderWidth: 2, borderRadius: 3 },
      emphasis: { itemStyle: { borderColor: c.ink, borderWidth: 2 } },
      label: { show: true, fontFamily: FONT, fontSize: 12, color: c.ink },
      data: cells.map(function (x) {
        var fill, ink, label;
        if (x.tone) { var pair = c.tag[x.tone] || c.tag.na; fill = pair[0]; ink = pair[1]; label = x.text; }
        else if (x.value === null) { fill = c.track; ink = c.ink2; label = x.text; }  // "No data", never 0
        else { var s = seqCell(c, x.value, spec.min, spec.max); fill = s.fill; ink = s.ink; label = number(x.value, x.value >= 10 ? 0 : 1) + "%"; }
        /* The third coordinate only places the cell: ECharts skips a "-" cell, so a state or a missing
           value would leave a hole. What the cell means is its text, label, colour and tooltip. */
        return { value: [x.x, pos[x.y], 1], goto: spec.rows[x.y].goto,
                 itemStyle: { color: fill }, label: { color: ink, formatter: label, width: narrow() ? 64 : 110, overflow: "truncate" } };
      }) }];
    return { option: o, height: rowIdx.length * 36 + 64, filtered: rowIdx.length,
             points: cells.map(function (x, i) { return { s: 0, d: i, text: spec.rows[x.y].label + ", " + spec.columns[x.x] + ": " + x.text, goto: spec.rows[x.y].goto }; }) };
  };

  build.dumbbell = function (c, spec) {
    var rows = filterRows(spec.rows);
    if (!rows.length) return { empty: true };
    var scale = spec.scale, k = scale ? 1 : spec.axis.factor;
    var fmt = scale ? function (v) { return scale[v]; } : tickFormat(spec.axis);
    var o = base(c, spec);
    o.legend = legend(c, spec.names);
    o.grid = { left: 8, right: 24, top: legendRoom(spec.names), bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) {
      var r = rows[p.dataIndex];
      return tipBody(spec.names[0] + ": " + r.atext + ", " + spec.names[1] + ": " + r.btext, [r.name, r.note, goHint(r.goto)]);
    });
    o.yAxis = catAxis(c, rows.map(function (r) { return r.name; }), { inverse: true,
      axisLabel: Object.assign({}, axisText(c), { color: c.ink, width: narrow() ? 120 : 260, overflow: "truncate" }) });
    o.xAxis = scale ? catAxis(c, scale, { boundaryGap: true, splitLine: { show: true, lineStyle: { color: c.line } } })
                    : valueAxis(c, { min: 0, minInterval: spec.axis.decimals === 0 ? 1 : 0, axisLabel: { formatter: fmt } });
    o.series = [
      { type: "custom", silent: true, z: 1, data: rows.map(function (_, i) { return [i]; }),
        renderItem: function (params, api) {
          var r = rows[params.dataIndex];
          if (r.a === null || r.b === null) return null;
          var p1 = api.coord([r.a * k, params.dataIndex]), p2 = api.coord([r.b * k, params.dataIndex]);
          return { type: "line", shape: { x1: p1[0], y1: p1[1], x2: p2[0], y2: p2[1] }, style: { stroke: c.ink2, lineWidth: 2 } };
        } },
      { type: "scatter", name: spec.names[0], z: 3, symbolSize: 16, itemStyle: { color: c.surface, borderColor: c.tone.c3, borderWidth: 3 },
        data: rows.map(function (r, i) { return { value: r.a === null ? null : [r.a * k, i], goto: r.goto }; }) },
      { type: "scatter", name: spec.names[1], z: 4, symbol: "diamond", symbolSize: 12, itemStyle: { color: c.tone.c0, borderColor: c.surface, borderWidth: 2 },
        data: rows.map(function (r, i) { return { value: r.b === null ? null : [r.b * k, i], goto: r.goto }; }) }];
    var points = [];
    rows.forEach(function (r, i) {
      points.push({ s: r.b !== null ? 2 : 1, d: i, text: r.name + ": " + spec.names[0] + " " + r.atext + ", " + spec.names[1] + " " + r.btext, goto: r.goto });
    });
    return { option: o, height: Math.max(150, rows.length * 34 + 72), points: points, filtered: rows.length };
  };

  var clock = null;
  function time(ms, zone) {
    if (!clock) {
      try { clock = new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }); }
      catch (e) { clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }); }
    }
    return clock.format(new Date(ms));
  }
  build.timeline = function (c, spec) {
    var rows = spec.rows;
    var o = base(c, spec);
    o.grid = { left: 8, right: 24, top: 8, bottom: 8, containLabel: true };
    o.tooltip = tooltip(function (p) { var r = rows[p.dataIndex]; return tipBody(r.text, [r.name, r.when, r.rc ? "Exit code " + r.rc : "", goHint(r.goto)]); });
    o.yAxis = catAxis(c, rows.map(function (r) { return r.name; }), { inverse: true,
      axisLabel: Object.assign({}, axisText(c), { color: c.ink, width: narrow() ? 120 : 240, overflow: "truncate" }) });
    var span = Math.max(1000, spec.t1 - spec.t0);
    o.xAxis = { type: "time", min: spec.t0, max: spec.t0 + span, splitNumber: narrow() ? 3 : 6,
                axisLabel: Object.assign({}, axisText(c), { hideOverlap: true, formatter: function (v) { return time(v, spec.zone); } }),
                splitLine: { show: true, lineStyle: { color: c.line } }, axisLine: { show: false }, axisTick: { show: false } };
    o.series = [{ type: "custom", encode: { x: [1, 2], y: 0 },
      data: rows.map(function (r, i) { return { value: [i, r.start, r.end], goto: r.goto }; }),
      renderItem: function (params, api) {
        var i = api.value(0), a = api.coord([api.value(1), i]), b = api.coord([api.value(2), i]);
        var h = Math.min(14, api.size([0, 1])[1] * 0.6);
        return { type: "rect", shape: { x: a[0], y: a[1] - h / 2, width: Math.max(3, b[0] - a[0]), height: h, r: 3 },
                 style: { fill: tone(c, rows[params.dataIndex].tone) } };
      } }];
    return { option: o, height: Math.max(120, rows.length * 28 + 48),
             points: rows.map(function (r, i) { return { s: 0, d: i, text: r.name + ": " + r.text + ", " + r.when + (r.rc ? ", exit code " + r.rc : ""), goto: r.goto }; }) };
  };

  /* ---------------------------------------------------------------- following a mark to its measurement */
  function reveal(id) {
    var target = document.getElementById(id);
    if (!target) return;
    for (var node = target; node; node = node.parentElement) if (node.tagName === "DETAILS" && !node.open) node.open = true;
    if (window.location.hash !== "#" + id) {
      try { window.history.pushState(null, "", "#" + id); } catch (e) { /* the page still scrolls */ }
    }
    target.scrollIntoView({ block: "start" });
    if (!target.hasAttribute("tabindex") && !/^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/.test(target.tagName)) target.setAttribute("tabindex", "-1");
    target.focus({ preventScroll: true });
    target.classList.add("is-target");
    window.setTimeout(function () { target.classList.remove("is-target"); }, 2400);
  }

  /* ---------------------------------------------------------------- lifecycle */
  var resizer = new ResizeObserver(function (entries) {
    entries.forEach(function (en) {
      var f = en.target._sakuraFigure;
      if (f && f.chart && en.contentRect.width > 0) f.chart.resize();
    });
  });
  var seen = "IntersectionObserver" in window ? new IntersectionObserver(function (entries) {
    entries.forEach(function (en) {
      var f = en.target._sakuraFigure;
      if (!f) return;
      f.visible = en.isIntersecting || f.visible;
      if (en.isIntersecting) start(f);
    });
  }, { rootMargin: "300px 0px" }) : null;

  function inClosedGroup(f) {
    for (var node = f.el.parentElement; node; node = node.parentElement) if (node.tagName === "DETAILS" && !node.open) return true;
    return false;
  }

  function render(f) {
    var out;
    active = f.inSummary ? selected : null;
    plotWidth = f.plot.clientWidth || f.el.clientWidth || 600;
    try { out = build[f.spec.kind](colors(), f.spec); }
    catch (e) { active = null; fallback(f); return; }
    active = null;
    f.out = out;
    f.empty.hidden = !out.empty;
    f.plot.hidden = !!out.empty;
    if (out.empty) { release(f); return; }
    f.plot.style.height = out.height + "px";
    f.points = out.points || [];
    f.plot.setAttribute("aria-label", describe(f.spec));
    if (f.chart) { f.chart.setOption(out.option, true); f.chart.resize(); }
  }

  function start(f) {
    if (f.failed || f.chart || inClosedGroup(f) || (seen && !f.visible)) return;
    render(f);
    if (!f.out || f.out.empty || f.failed) return;
    try {
      f.chart = echarts.init(f.plot, null, { renderer: "svg" });
      f.chart.setOption(f.out.option, true);
    } catch (e) { fallback(f); return; }
    /* With a mouse or the keyboard a mark opens its measurement at once. A first tap on a touch screen
       shows the value instead (there is no hover); a second tap on the same mark opens it. */
    f.chart.on("click", function (p) {
      var g = p.data && p.data.goto;
      if (!g) return;
      var key = p.seriesIndex + ":" + p.dataIndex;
      if (f.pointer === "touch" && f.tapped !== key) {
        f.tapped = key;
        f.chart.dispatchAction({ type: "showTip", seriesIndex: p.seriesIndex, dataIndex: p.dataIndex });
        return;
      }
      f.tapped = null;
      reveal(g);
    });
    resizer.observe(f.plot);
  }

  function release(f) {
    if (!f.chart) return;
    resizer.unobserve(f.plot);
    f.chart.dispose();
    f.chart = null;
  }

  /* A chart that cannot be drawn leaves the static figure exactly as the server rendered it. */
  function fallback(f) {
    release(f);
    f.failed = true;
    f.el.classList.remove("has-chart");
    [f.plot, f.live, f.empty, f.scope, f.refsNote].forEach(function (n) { if (n && n.parentNode) n.parentNode.removeChild(n); });
  }

  function redrawAll() {
    palette = null;
    figures.forEach(function (f) { if (f.chart) render(f); });
  }

  /* ---------------------------------------------------------------- keyboard: arrows read the marks, Enter opens */
  function keyboard(f) {
    var i = -1;
    function show() {
      var p = f.points[i];
      if (!p || !f.chart) return;
      f.chart.dispatchAction({ type: "downplay" });
      f.chart.dispatchAction({ type: "highlight", seriesIndex: p.s, dataIndex: p.d });
      f.chart.dispatchAction({ type: "showTip", seriesIndex: p.s, dataIndex: p.d });
      f.live.textContent = (i + 1) + " of " + f.points.length + ". " + p.text + (p.goto ? ". Press Enter to open the measurement." : "");
    }
    function hide() {
      if (!f.chart) return;
      f.chart.dispatchAction({ type: "hideTip" });
      f.chart.dispatchAction({ type: "downplay" });
    }
    f.plot.addEventListener("keydown", function (e) {
      var n = f.points.length;
      if (!n) return;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") i = (i + 1) % n;
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") i = (i - 1 + n) % n;
      else if (e.key === "Home") i = 0;
      else if (e.key === "End") i = n - 1;
      else if (e.key === "Enter" && i >= 0 && f.points[i].goto) { reveal(f.points[i].goto); e.preventDefault(); return; }
      else if (e.key === "Escape") { hide(); f.live.textContent = ""; i = -1; return; }
      else return;
      e.preventDefault();
      show();
    });
    f.plot.addEventListener("blur", hide);
    f.reset = function () { i = -1; };
  }

  /* ---------------------------------------------------------------- host filter */
  function hostsOf(spec) {
    var out = {};
    function add(h) { if (h) out[h] = 1; }
    ["rows", "categories", "points"].forEach(function (k) { (spec[k] || []).forEach(function (x) { add(x && x.host); }); });
    (spec.items || []).forEach(function (it) { if (Array.isArray(it)) add(it[1]); else Object.keys(it.hosts || {}).forEach(add); });
    (spec.pairs || []).forEach(function (p) { add(p[1]); });
    (spec.facts || []).forEach(function (p) { add(p[1]); });
    return out;
  }

  /* Data table rows follow the filter when each row is one host; otherwise the table keeps every row and says so. */
  function applyTable(f) {
    var table = f.el.querySelector("table.data");
    var rows = table && table.tBodies[0] ? table.tBodies[0].rows : [];
    var map = f.spec.table_hosts;
    if (!map || map.length !== rows.length) return false;
    for (var i = 0; i < rows.length; i++) rows[i].hidden = !(selected === null || (map[i] && selected[map[i]]));
    return true;
  }

  function applyScope(f) {
    if (!f.inSummary) return;
    var followed = applyTable(f);
    var parts = [];
    if (selected !== null) {
      var mine = Object.keys(f.hosts), on = mine.filter(function (h) { return selected[h]; }).length;
      if (f.spec.scope === "none") parts.push("Not split by host: this chart shows the whole report.");
      else {
        if (mine.length) parts.push("Selected hosts: " + on + " of " + mine.length + " in this chart.");
        if (!followed) parts.push("The data table lists every host.");
      }
    }
    f.scope.textContent = parts.join(" ");
    f.scope.hidden = !parts.length;
  }

  function setHosts(list, announce) {
    var all = list.length === allHosts.length;
    selected = all ? null : {};
    if (!all) list.forEach(function (h) { selected[h] = true; });
    figures.forEach(function (f) {
      if (f.failed) return;
      applyScope(f);
      if (f.reset) f.reset();
      if (f.chart) render(f);
      else if (f.visible && !inClosedGroup(f)) start(f);
    });
    document.querySelectorAll("#summary details.viz-group").forEach(function (g) {
      var mark = g.querySelector("[data-group-scope]");
      if (!mark) return;
      var hosts = {};
      figures.forEach(function (f) { if (g.contains(f.el)) Object.keys(f.hosts).forEach(function (h) { hosts[h] = 1; }); });
      var n = Object.keys(hosts).length, on = Object.keys(hosts).filter(function (h) { return selected === null || selected[h]; }).length;
      mark.textContent = selected !== null && n ? on + " of " + n + " hosts" : "";
    });
    var line = document.querySelector("[data-host-scope]");
    if (line) {
      var tail = " This filter changes the charts and their data tables in Visual summary only. Tiles, Requires attention, Results, Hosts, Coverage and Execution always list every host.";
      line.textContent = (all ? "Showing all " + allHosts.length + " hosts." : "Showing " + list.length + " of " + allHosts.length + " hosts: " + list.join(", ") + ".") + tail
        + (announce ? " Charts updated; other sections unchanged." : "");
    }
  }

  function setupHostFilter() {
    var box = document.querySelector("[data-host-filter]");
    if (!box) return;
    var inputs = Array.prototype.slice.call(box.querySelectorAll("input[data-chart-host]"));
    allHosts = inputs.map(function (i) { return i.value; });
    function current() { return inputs.filter(function (i) { return i.checked; }).map(function (i) { return i.value; }); }
    box.addEventListener("change", function (e) {
      if (!e.target.matches("input[data-chart-host]")) return;
      if (!current().length) {
        e.target.checked = true;  // one host always stays selected; "All hosts" resets
        var line = box.querySelector("[data-host-scope]");
        if (line) line.textContent = "At least one host stays selected. Use All hosts to show every host again.";
        return;
      }
      setHosts(current(), true);
    });
    var reset = box.querySelector("[data-all-hosts]");
    if (reset) reset.addEventListener("click", function () { inputs.forEach(function (i) { i.checked = true; }); setHosts(current(), true); });
    box.hidden = false;
  }

  /* ---------------------------------------------------------------- setup */
  function wrapTable(fig) {
    var holder = fig.querySelector(":scope > .viz-table");
    if (!holder) return;
    var d = document.createElement("details");
    d.className = "viz-data";
    var s = document.createElement("summary");
    s.textContent = "Data table";
    d.appendChild(s);
    while (holder.firstChild) d.appendChild(holder.firstChild);
    holder.appendChild(d);
  }

  function setup(fig) {
    var block = fig.querySelector("script[data-chart-spec]");
    var spec;
    try { spec = JSON.parse(block.textContent); } catch (e) { return; }
    if (!spec || spec.v !== 1 || !KINDS[spec.kind] || !build[spec.kind]) return;
    var f = { el: fig, spec: spec, chart: null, visible: false, points: [], hosts: hostsOf(spec), inSummary: !!fig.closest("#summary") };
    f.plot = document.createElement("div");
    f.plot.className = "viz-plot";
    f.plot.tabIndex = 0;
    f.plot.setAttribute("role", "img");
    f.plot.setAttribute("aria-label", describe(spec));
    f.plot._sakuraFigure = f;
    f.plot.addEventListener("pointerdown", function (e) {
      if (e.pointerType !== f.pointer) f.tapped = null;
      f.pointer = e.pointerType;
    }, { passive: true });
    f.live = document.createElement("p");
    f.live.className = "visually-hidden";
    f.live.setAttribute("aria-live", "polite");
    f.empty = document.createElement("p");
    f.empty.className = "hint viz-empty";
    f.empty.textContent = "No values for the selected hosts. Choose more hosts, or All hosts.";
    f.empty.hidden = true;
    f.scope = document.createElement("p");
    f.scope.className = "chart-note chart-scope";
    f.scope.hidden = true;
    var caption = fig.querySelector("figcaption");
    caption.parentNode.insertBefore(f.scope, caption.nextSibling);
    caption.parentNode.insertBefore(f.live, f.scope.nextSibling);
    caption.parentNode.insertBefore(f.empty, f.live.nextSibling);
    caption.parentNode.insertBefore(f.plot, f.empty.nextSibling);
    var refs = (spec.refs || []).map(function (r) { return r.label; });
    [spec.x, spec.y].forEach(function (axis) { if (axis) (axis.refs || []).forEach(function (r) { refs.push(axis.name + " " + r.label); }); });
    if (refs.length) {
      f.refsNote = document.createElement("p");
      f.refsNote.className = "chart-note";
      f.refsNote.textContent = "Dashed lines: rule thresholds stored with the report, " + refs.join(", ") + ".";
      f.plot.parentNode.insertBefore(f.refsNote, f.plot.nextSibling);
    }
    wrapTable(fig);
    fig.classList.add("has-chart");
    keyboard(f);
    figures.push(f);
    if (seen) seen.observe(f.plot); else f.visible = true;
  }

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll("figure.viz[data-chart]"), setup);
    if (!figures.length) return;
    setupHostFilter();
    /* Groups: opening starts the charts that are on screen, closing disposes them. */
    Array.prototype.forEach.call(document.querySelectorAll("details"), function (d) {
      if (!figures.some(function (f) { return d.contains(f.el); })) return;
      d.addEventListener("toggle", function () {
        figures.forEach(function (f) {
          if (!d.contains(f.el)) return;
          if (d.open) { if (!inClosedGroup(f)) start(f); } else release(f);
        });
      });
    });
    figures.forEach(function (f) { if (!seen) start(f); });
    /* Theme: the toggle sets data-theme on <html>; without a choice the system setting applies. */
    new MutationObserver(redrawAll).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    darkQuery.addEventListener("change", redrawAll);
    narrowQuery.addEventListener("change", redrawAll);
  }

  window.SakuraCharts = {
    stats: function () {
      return { figures: figures.length, live: figures.filter(function (f) { return f.chart; }).length,
               failed: figures.filter(function (f) { return f.failed; }).length };
    },
    reveal: reveal,
    /* What a drawn chart reads out, in keyboard order: lets tests compare it with the table and counts. */
    points: function (el) {
      var f = figures.filter(function (x) { return x.el === el; })[0];
      return f && f.chart ? f.points.map(function (p) { return p.text; }) : null;
    }
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
