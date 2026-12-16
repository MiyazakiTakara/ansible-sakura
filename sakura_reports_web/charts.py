"""Typed chart specifications for the interactive report charts (issue #41, stage 9).

The server-rendered figure (static bars and a data table) stays the content.
This module turns the same view-model figure into a small JSON document that
``static/js/charts.js`` draws with Apache ECharts. The browser picks a builder
by ``kind`` (one per chart form), never by playbook name, and computes nothing
but positions: every number is a value the view model recorded, every text in
a tooltip was formatted here.

Rules the specs keep (DESIGN.md 5a):

- A missing value is never a number: rows without one are left out (the figure
  lists them under the chart), heatmap cells keep ``None`` and show "No data".
- Categories that overlap are never summed: a stacked series is only built
  from counts that exclude each other, as the view model prepared them.
- Nothing is invented: no history, no trend, no derived score.

``clean`` checks every spec before it reaches the page: known kind and tones,
finite numbers or None, bounded strings, anchors that are plain identifiers.
A spec that fails is dropped and the page keeps its static figure.
"""
import datetime as dt
import math
import re

import sakura_reports_view as view

fmt = view.fmt  # the viewer reads controller modules only through the view model

VERSION = 1
KINDS = frozenset(("bars", "bullet", "stacked", "pie", "donut", "histogram", "scatter", "heatmap", "dumbbell",
                   "timeline"))
TONES = frozenset(("bar", "ok", "warn", "err", "unk", "na", "notrec", "notrun", "c0", "c1", "c2", "c3", "c4",
                   "critical", "high", "medium", "low", "info", "band-0", "band-1", "band-2"))
SCOPES = frozenset(("rows", "tally", "none"))
ANCHOR = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
MAX_TEXT = 400
MAX_SUMMARY = 4000
MAX_ITEMS = 5000

STATE_TONE = {"OK": "ok", "WARNING": "warn", "ERROR": "err", "UNKNOWN": "unk", "FAILED": "unk", "NA": "na",
              "NOT_RECORDED": "notrec", "NOT_RUN": "notrun", "SKIPPED": "na", "NOT_ASSESSED": "notrec"}
BAR_TONE = {"critical": "err", "high": "err", "medium": "warn"}
EVENT_TONE = {"Unreachable": "notrun", "Task failure": "unk"}
LEVEL_NAME = {0: "Warning", 1: "High", 2: "Critical"}


class Invalid(ValueError):
    pass


def _num(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _sep(unit_label):
    return "" if unit_label in fmt.NO_SPACE else fmt.NBSP


def _axis(fig):
    a = fig.get("axis")
    if not a:
        return {"unit": "", "factor": 1, "decimals": 0, "compact": False, "sep": ""}
    return {"unit": a["unit"], "factor": a["factor"], "decimals": a["decimals"], "compact": bool(a.get("compact")),
            "sep": _sep(a["unit"])}


def _flat(levels):
    return [x for b in levels or [] for x in (b if isinstance(b, list) else [b])]


def _plural(n, word, words=None):
    return f"{n} {word if n == 1 else (words or word + 's')}"


# ------------------------------------------------------------ view-model figures

def from_figure(fig):
    """The spec for a view-model figure, or None when the figure has no chart form."""
    if fig.get("empty"):
        return None
    if view_categories(fig):
        return categories(fig)
    build = {"donut": pie, "pie": pie, "stacked": stacked, "bar": bars, "bullet": bars, "histogram": histogram,
             "dumbbell": dumbbell, "timeline": timeline}.get(fig.get("type"))
    return build(fig) if build else None


def view_categories(fig):
    return bool(fig.get("categories")) and isinstance(fig["categories"][0], dict)


def pie(fig):
    """Donut (severity) or pie (area). Slices exclude each other; ``hosts`` lets a filter recount a slice."""
    items = []
    for i, it in enumerate(fig["items"]):
        tone = it.get("level") or ("notrec" if it["name"] == "Other areas" else f"c{min(i, 4)}")
        items.append({"name": it["name"], "value": it["value"], "tone": tone, "hosts": it.get("hosts") or {}})
    total = sum(i["value"] for i in items)
    what = "findings"
    return {"kind": fig["type"], "items": items, "what": what, "scope": "tally",
            "summary": f"{fig['title']} {_plural(total, 'finding')}: "
                       + ", ".join(f"{i['name']} {i['value']}" for i in items) + "."}


def stacked(fig):
    """Horizontal stacked bars, one row per category; every series counts something the others do not."""
    keys = [s.get("level") or s.get("key") or s["name"] for s in fig["series"]]
    tones = [k if k in view.LEVELS else STATE_TONE.get(k) or EVENT_TONE.get(k) or f"c{i % 5}"
             for i, k in enumerate(keys)]
    anchors = fig.get("anchors") or [None] * len(fig["categories"])
    by_check = "pairs" in fig
    cats = [{"label": c, "goto": a, "host": None if by_check else c} for c, a in zip(fig["categories"], anchors)]
    spec = {"kind": "stacked", "categories": cats,
            "series": [{"name": s["name"], "tone": t, "key": k, "data": [_num(x) for x in s["data"]]}
                       for s, t, k in zip(fig["series"], tones, keys)],
            "scope": "tally" if by_check else "rows", "what": "pairs" if by_check else "items",
            "summary": f"{fig['title']} " + "; ".join(
                f"{c}: " + ", ".join(f"{s['name']} {s['data'][i]}" for s in fig["series"] if s["data"][i])
                for i, c in enumerate(fig["categories"][:12]))
            + (f"; and {len(fig['categories']) - 12} more in the data table." if len(fig["categories"]) > 12
               else ".")}
    if by_check:
        spec["pairs"] = [[i, h, k] for i, h, k in fig["pairs"]]
    if fig.get("table"):
        spec["table_hosts"] = None if by_check else [row[0] for row in fig["table"]["rows"]]
    return spec


def _bands(fig, high):
    """Threshold bands of a bullet chart, from the stored policy: what each band means, in order along the axis."""
    levels = _flat(fig.get("bands"))
    if fig.get("direction") != "higher_is_worse" or len(levels) < 2 or any(_num(x) is None for x in levels):
        return []
    edges = [0] + levels[:2] + [max(high, levels[1])]
    names = ["below warning", "warning", "high"]
    return [{"from": edges[i], "to": edges[i + 1], "tone": f"band-{i}", "label": names[i]} for i in range(3)]


def _refs(fig):
    unit = fig.get("unit")
    return [{"value": v, "short": view.value_text(unit, v), "label": f"{LEVEL_NAME.get(i, 'Level')} {view.value_text(unit, v)}"}
            for i, v in enumerate(_flat(fig.get("bands"))) if _num(v) is not None]


def bars(fig):
    """A ranking: one horizontal bar per host or item, threshold lines from the stored policy."""
    rows = [r for r in fig["rows"] if _num(r["value"]) is not None]
    if not rows:
        return None
    axis = _axis(fig)
    refs = _refs(fig)
    values = [r["value"] for r in rows] + [r["value"] for r in refs]
    percent = fig.get("unit") == "percent"
    lo, hi = (0, 100) if percent else (min([0] + values), max([0] + values))
    spec = {"kind": "bullet" if fig["type"] == "bullet" else "bars", "orient": "h",
            "rows": [{"label": r["label"], "host": r.get("host"), "value": r["value"], "text": r["text"],
                      "goto": r.get("goto"), "tone": BAR_TONE.get(r.get("severity"), "bar")} for r in rows],
            "axis": axis, "min": lo, "max": hi, "refs": refs, "cap": fig.get("shown") or view.CAP,
            "what": fig.get("what") or "hosts", "order": (fig.get("cap") or {}).get("order"),
            "scope": "rows", "direction": fig.get("direction"),
            "summary": _ranking_summary(fig, rows)}
    if fig["type"] == "bullet":
        spec["bands"] = _bands(fig, hi)
    if lo < 0:
        spec["zone"] = {"from": lo, "to": 0, "label": "Expired" if fig.get("unit") == "days_remaining"
                        else "Below zero"}
    spec["table_hosts"] = [r.get("host") for r in fig["rows"]]
    return spec


def _ranking_summary(fig, rows):
    shown = rows[:5]
    text = "; ".join(f"{r['label']} {r['text']}" for r in shown)
    more = f"; {len(rows) - len(shown)} more in the data table" if len(rows) > len(shown) else ""
    return f"{fig['title']} {_plural(len(rows), 'value')}: {text}{more}."


def categories(fig):
    """How many hosts or items hold each value of a category field: vertical bars, no colour ranking."""
    total = sum(c["count"] for c in fig["categories"])
    if not total:
        return None
    what = fig.get("what") or "hosts"
    order = [c["value"] for c in fig["categories"]]
    rows = [{"label": c["label"], "value": c["count"], "text": f"{c['count']} of {total} {what}", "goto": None,
             "tone": "bar", "host": None, "key": i} for i, c in enumerate(fig["categories"])]
    facts = [[order.index(r["value"]), r.get("host")] for r in fig["rows"] if r["value"] in order]
    return {"kind": "bars", "orient": "v", "rows": rows, "facts": facts, "of": what,
            "axis": {"unit": "", "factor": 1, "decimals": 0, "compact": False, "sep": ""}, "min": 0, "max": total,
            "refs": [], "cap": len(rows), "what": what, "scope": "tally",
            "summary": f"{fig['title']} " + "; ".join(f"{r['label']}: {r['text']}" for r in rows) + ".",
            "table_hosts": [r.get("host") for r in fig["rows"]]}


def histogram(fig):
    """Values in fixed bins on a value axis, so a threshold lands on a bin edge. Empty bins stay empty."""
    bins = fig.get("bins") or []
    if not bins:
        return None
    width = bins[0]["to"] - bins[0]["from"]
    percent = fig.get("unit") == "percent"
    lo = 0 if percent else min(b["from"] for b in bins)
    hi = 100 if percent else max(b["to"] for b in bins)
    levels = [v for v in _flat(fig.get("bands")) if _num(v) is not None] if fig.get(
        "direction") == "higher_is_worse" else []

    def tone(b):
        if len(levels) > 1 and b["from"] >= levels[1]:
            return "err"
        return "warn" if levels and b["from"] >= levels[0] else "bar"

    return {"kind": "histogram", "bins": [{"from": b["from"], "to": b["to"], "count": b["count"],
                                           "labels": b["labels"], "text": b["text"], "tone": tone(b)} for b in bins],
            "items": _histogram_items(fig, bins), "lo": lo, "hi": hi, "width": width, "refs": _refs(fig),
            "axis": _axis(fig), "what": fig.get("what") or "values", "scope": "rows",
            "summary": f"{fig['title']} " + "; ".join(f"{b['text']}: {b['count']}" for b in bins) + "."}


def _histogram_items(fig, bins):
    """[bin index, host, label] for every binned value, so a host filter can recount the bins."""
    return [[i, host, label] for i, b in enumerate(bins) for host, label in zip(b.get("hosts") or [], b["labels"])]


def dumbbell(fig):
    """Two recorded values per row (Before and After). A side without a value draws no dot and no line."""
    rows = []
    scale = fig.get("scale")
    for r in fig["rows"]:
        if scale:
            a = scale.index(r["before"]) if r["before"] in scale and r["plotted"][0] else None
            b = scale.index(r["after"]) if r["after"] in scale and r["plotted"][1] else None
            texts = [r["before"] or "Not recorded", r["after"] or "Not recorded"]
        else:
            a, b = _num(r["before"]), _num(r["after"])
            texts = list(r["text"])
        rows.append({"name": r["name"], "host": r.get("host"), "a": a, "b": b, "atext": texts[0],
                     "btext": texts[1], "goto": r.get("goto"), "note": r.get("note") or ""})
    if not any(r["a"] is not None or r["b"] is not None for r in rows):
        return None
    spec = {"kind": "dumbbell", "rows": rows, "names": ["Before", "After"], "scope": "rows",
            "summary": f"{fig['title']} " + "; ".join(f"{r['name']}: Before {r['atext']}, After {r['btext']}"
                                                      for r in rows[:10]) + "."}
    if scale:
        spec["scale"] = scale
    else:
        values = [v for r in rows for v in (r["a"], r["b"]) if v is not None]
        spec["axis"] = fmt.axis(fig["unit"], values)
        spec["axis"]["sep"] = _sep(spec["axis"]["unit"])
    spec["table_hosts"] = [r.get("host") for r in fig["rows"]]
    return spec


def _epoch_ms(iso):
    moment = view._moment(iso)
    return None if moment is None else int(moment.timestamp() * 1000)


def timeline(fig):
    """One bar per run from its own start to its own finish; runs without both times are listed, not drawn."""
    rows = []
    for r in fig["rows"]:
        a, b = _epoch_ms(r.get("start")), _epoch_ms(r.get("end"))
        if a is None or b is None or b < a:
            continue
        rows.append({"name": r["name"], "start": a, "end": b, "rc": r.get("rc"), "goto": r.get("goto"),
                     "text": view.duration_between(r["start"], r["end"]),
                     "when": f"{view.when(r['start'])['time']} to {view.when(r['end'])['time']}",
                     "tone": "err" if r.get("rc") else "bar"})
    if not rows:
        return None
    return {"kind": "timeline", "rows": rows, "t0": min(r["start"] for r in rows), "t1": max(r["end"] for r in rows),
            "zone": fmt.ZONE.key if hasattr(fmt.ZONE, "key") else "Europe/Warsaw", "scope": "none",
            "summary": f"{fig['title']} " + "; ".join(f"{r['name']} {r['text']}" + (f", exit code {r['rc']}"
                                                                                  if r["rc"] else "")
                                                      for r in rows[:12]) + "."}


# ------------------------------------------------------------ dedicated figures (renderers.py)

def stacked_rows(title, rows, series, what="items"):
    """``rows``: (label, host, anchor, [count per series]); ``series``: [(name, tone)]. Counts must exclude each other."""
    return {"kind": "stacked", "categories": [{"label": label, "goto": anchor, "host": host}
                                              for label, host, anchor, _ in rows],
            "series": [{"name": name, "tone": tone, "key": name, "data": [_num(r[3][i]) for r in rows]}
                       for i, (name, tone) in enumerate(series)],
            "scope": "rows", "what": what, "table_hosts": [host for _, host, _, _ in rows],
            "summary": f"{title} " + "; ".join(f"{label}: " + ", ".join(f"{name} {r[i]}" for i, (name, _) in
                                                                         enumerate(series) if r[i])
                                               for label, _, _, r in rows[:12]) + "."}


def heatmap(title, columns, rows, cells, table_hosts):
    """``rows``: [(label, host, anchor)]; ``cells``: [(x, y, value or None, text, tone or None)].

    Magnitude cells take a single-hue ramp from 0 to 100; a cell with a tone is a
    recorded state; a cell without a value is drawn as No data, never as zero.
    """
    return {"kind": "heatmap", "columns": columns,
            "rows": [{"label": label, "host": host, "goto": anchor} for label, host, anchor in rows],
            "cells": [{"x": x, "y": y, "value": _num(v), "text": t, "tone": tone} for x, y, v, t, tone in cells],
            "min": 0, "max": 100, "scope": "rows", "table_hosts": table_hosts,
            "summary": f"{title} {len(rows)} rows by {len(columns)} columns: " + ", ".join(columns) + "."}


def scatter(title, points, x, y):
    """``points``: dicts with name, host, x, y, xtext, ytext, goto; ``x``/``y``: name, unit and threshold lines."""
    flagged = lambda p: any(p["x"] >= r["value"] for r in x["refs"][:1]) or any(  # noqa: E731
        p["y"] >= r["value"] for r in y["refs"][:1])
    return {"kind": "scatter", "points": [{**p, "flag": flagged(p)} for p in points], "x": x, "y": y,
            "scope": "rows", "table_hosts": [p["host"] for p in points],
            "summary": f"{title} {_plural(len(points), 'host')}: " + "; ".join(
                f"{p['name']} {x['name']} {p['xtext']}, {y['name']} {p['ytext']}" for p in points[:10]) + "."}


def ranking(title, rows, unit, what="hosts"):
    """Plain horizontal bars for counts: ``rows`` (label, host, anchor, value)."""
    rows = [r for r in rows if _num(r[3]) is not None]
    if not rows:
        return None
    a = fmt.axis(unit, [r[3] for r in rows])
    return {"kind": "bars", "orient": "h",
            "rows": [{"label": label, "host": host, "goto": anchor, "value": v, "tone": "bar",
                      "text": view.value_text(unit, v)} for label, host, anchor, v in rows],
            "axis": {**a, "sep": _sep(a["unit"])}, "min": 0, "max": max(r[3] for r in rows), "refs": [],
            "cap": len(rows), "what": what, "scope": "rows", "table_hosts": [r[1] for r in rows],
            "summary": f"{title} " + "; ".join(f"{r[0]} {view.value_text(unit, r[3])}" for r in rows[:10]) + "."}


def pairs(title, rows, names, unit):
    """Two counts per host on one value axis: ``rows`` (label, host, anchor, a, b)."""
    out = [{"name": label, "host": host, "goto": anchor, "a": _num(a), "b": _num(b),
            "atext": view.value_text(unit, a) if _num(a) is not None else "Not recorded",
            "btext": view.value_text(unit, b) if _num(b) is not None else "Not recorded", "note": ""}
           for label, host, anchor, a, b in rows]
    if not any(r["a"] is not None or r["b"] is not None for r in out):
        return None
    a = fmt.axis(unit, [v for r in out for v in (r["a"], r["b"]) if v is not None])
    return {"kind": "dumbbell", "rows": out, "names": list(names), "axis": {**a, "sep": _sep(a["unit"])},
            "scope": "rows", "table_hosts": [r[1] for r in rows],
            "summary": f"{title} " + "; ".join(f"{r['name']}: {names[0]} {r['atext']}, {names[1]} {r['btext']}"
                                               for r in out[:10]) + "."}


def hosts_of(spec):
    """Every host a spec can be filtered by."""
    out = set()
    for key in ("rows", "categories", "points"):
        out.update(x.get("host") for x in spec.get(key) or [] if isinstance(x, dict))
    for it in spec.get("items") or []:
        if isinstance(it, dict):
            out.update(it.get("hosts") or {})
        elif isinstance(it, list):
            out.add(it[1])
    out.update(p[1] for p in spec.get("pairs") or [])
    out.update(f[1] for f in spec.get("facts") or [])
    out.discard(None)
    out.discard("")
    return out


# ------------------------------------------------------------ checking

def clean(spec):
    """The spec, checked: anything outside the closed shape raises Invalid."""
    if not isinstance(spec, dict) or spec.get("kind") not in KINDS:
        raise Invalid("unknown chart kind")
    if spec.get("scope", "rows") not in SCOPES:
        raise Invalid("unknown scope")
    count = [0]

    def walk(value, key):
        count[0] += 1
        if count[0] > MAX_ITEMS * 20:
            raise Invalid("too large")
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if not math.isfinite(value):
                raise Invalid("not a finite number")
            return value
        if isinstance(value, str):
            if len(value) > (MAX_SUMMARY if key == "summary" else MAX_TEXT):
                raise Invalid("text too long")
            if key == "goto" and not ANCHOR.match(value):
                raise Invalid("anchor is not an identifier")
            if key == "tone" and value not in TONES:
                raise Invalid("unknown tone")
            return value
        if isinstance(value, (list, tuple)):
            if len(value) > MAX_ITEMS:
                raise Invalid("too many items")
            return [walk(v, key) for v in value]
        if isinstance(value, dict):
            return {str(k): walk(v, str(k)) for k, v in value.items()}
        if isinstance(value, (dt.date, dt.datetime)):
            raise Invalid("dates are sent as numbers")
        raise Invalid(f"unsupported value {type(value).__name__}")

    out = walk(spec, "")
    out["v"] = VERSION
    return out


def safe(spec):
    """``clean(spec)`` or None: an invalid spec leaves the static figure in place."""
    if spec is None:
        return None
    try:
        return clean(spec)
    except Invalid:
        return None
