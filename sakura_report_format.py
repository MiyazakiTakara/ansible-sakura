"""One formatter for tables, tooltips, data tables and chart axes (issue #41, stage 1a).

Units come from the registry catalogue (``sakura_report_registry.UNITS``).
The viewer's JavaScript never formats numbers itself: the server sends each
chart the display unit, factor and decimals chosen here.

Conventions: "." decimal point, "," grouping, a true minus sign, a
non-breaking space between number and unit, Europe/Warsaw times. A missing
value is "No data"; it is never shown as zero.
"""
from dataclasses import dataclass
import datetime as dt
import ipaddress
import math
from zoneinfo import ZoneInfo

from sakura_report_registry import UNITS

NBSP = " "
MINUS = "−"
NO_DATA = "No data"
ZONE = ZoneInfo("Europe/Warsaw")
TIME_TABLE = (("d", 86400), ("h", 3600), ("min", 60), ("s", 1))
NO_SPACE = frozenset(("%", "/s", "/min"))


@dataclass(frozen=True)
class Scale:
    """Multiply a raw value by ``factor``, show ``decimals`` and append ``label``."""
    label: str
    factor: float
    decimals: int

    def public(self):
        return {"unit": self.label, "factor": self.factor, "decimals": self.decimals}


def _numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def number(value, decimals=0):
    """Group thousands, use a true minus sign, never show "-0"."""
    text = f"{abs(value):,.{decimals}f}"
    negative = value < 0 and any(c not in "0.," for c in text)
    return (MINUS if negative else "") + text


def _join(text, label):
    if not label:
        return text
    return text + (label if label in NO_SPACE else NBSP + label)


def _significant(largest):
    """Decimals for three significant digits of the largest value in a column."""
    largest = abs(largest)
    if largest >= 100 or largest == 0:
        return 0
    return 1 if largest >= 10 else 2


def scale(unit_id, values):
    """One display unit per column, axis or statistic tile, chosen from the largest value."""
    unit = UNITS[unit_id]
    numbers = [v for v in values if _numeric(v)]
    largest = max((abs(v) for v in numbers), default=0)
    if unit.ladder:
        base = largest * unit.base
        label, step = unit.ladder[0]
        for name, factor in unit.ladder:
            if base >= factor:
                label, step = name, factor
        factor = unit.base / step
        scaled = largest * factor
        integral = all(float(v * factor).is_integer() for v in numbers)
        decimals = 0 if integral and step <= unit.base else _significant(scaled)
        return Scale(label, factor, decimals)
    decimals = unit.decimals if unit.decimals is not None else _significant(largest)
    return Scale(unit.label, 1, decimals)


def compact(value):
    """Axis labels only: 12k, 1.2M. Tables always show the exact value."""
    for limit, suffix in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= limit:
            shown = value / limit
            return number(shown, 0 if abs(shown) >= 10 else 1) + suffix
    return number(value, 0 if float(value).is_integer() else 1)


def duration(seconds):
    """Tables show the two largest parts, for example "3 d 4 h"."""
    if not _numeric(seconds):
        return NO_DATA
    sign = MINUS if seconds < 0 else ""
    remaining = abs(seconds)
    if remaining < 1:
        # Three significant digits: 0.5 ms must not read as "0 ms".
        ms = remaining * 1000
        return sign + number(ms, _significant(ms)) + NBSP + "ms"
    parts = []
    for label, size in TIME_TABLE:
        if remaining >= size or (label == "s" and not parts):
            amount = int(remaining // size)
            remaining -= amount * size
            parts.append(number(amount) + NBSP + label)
        if len(parts) == 2:
            break
    return sign + " ".join(parts)


def _choice_label(field, value):
    return dict(getattr(field, "labels", ()) or ()).get(value)


def value(unit_id, raw, column_scale=None, *, field=None, thresholds=()):
    """Format one value. ``column_scale`` keeps a whole column in one unit."""
    if raw is None:
        return NO_DATA
    unit = UNITS[unit_id]
    if unit_id == "bool":
        return _choice_label(field, raw) or ("Yes" if raw is True else "No")
    if unit_id == "status":
        return _choice_label(field, raw) or str(raw)
    if unit_id == "timestamp":
        moment = dt.datetime.fromisoformat(raw).astimezone(ZONE)
        return f"{moment.day} {moment:%b %Y, %H:%M}"
    if unit_id == "ip":
        return ipaddress.ip_address(raw).compressed
    if unit_id in ("list", "port"):
        items = raw if isinstance(raw, list) else [raw]
        return ", ".join(str(x) for x in items) if items else "None"
    if not unit.kinds & {"count", "integer", "decimal", "percent"} or not _numeric(raw):
        return str(raw)
    if unit.dimension == "duration":
        return duration(raw * unit.base)
    if unit_id == "points" and field is not None and field.range:
        return number(raw, 0 if float(raw).is_integer() else 1) + " / " + number(field.range[1])
    s = column_scale or scale(unit_id, [raw])
    decimals = s.decimals
    shown = raw * s.factor
    # Never let rounding make a value look equal to a threshold it has not reached,
    # and never show a recorded non-zero value as zero (a column shares one unit).
    for threshold in thresholds:
        while decimals < 6 and raw != threshold and round(shown, decimals) == threshold * s.factor:
            decimals += 1
    while decimals < 6 and raw != 0 and round(shown, decimals) == 0:
        decimals += 1
    text = number(shown, decimals)
    label = s.label
    if unit_id == "count" and field is not None and field.noun:
        label = field.noun
    return _join(text, label)


def column(unit_id, values, *, field=None, thresholds=()):
    """Format a table column with one shared scale."""
    shared = scale(unit_id, values) if UNITS[unit_id].kinds & {"count", "integer", "decimal", "percent"} else None
    return [value(unit_id, v, shared, field=field, thresholds=thresholds) for v in values]


def exact(unit_id, raw):
    """The recorded value and source unit, for accessible text and tooltips."""
    if raw is None:
        return NO_DATA
    unit = UNITS[unit_id]
    if not _numeric(raw):
        return str(raw)
    label = unit_id if unit.ladder else unit.label
    return _join(number(raw, 0 if float(raw).is_integer() else 2), label)


def axis(unit_id, values):
    """What the chart builder needs; JavaScript only multiplies and appends the label."""
    s = scale(unit_id, values)
    return {**s.public(), "compact": UNITS[unit_id].compact_axis}
