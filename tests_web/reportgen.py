"""Many published reports for list tests and the dev preview.

Each report is a copy of one of the review fixtures (design/sakura-reports/
fixtures/reports) with a new report ID and finish time, published through the
real publication code (sakura_report_publish.publish), so every file passes
the same validation the viewer applies. Nothing here is real report data.
"""
import copy
import datetime as dt
import hashlib
import json
from pathlib import Path

import sakura_report_publish as publish

FIXTURES = Path(__file__).resolve().parents[1] / "design" / "sakura-reports" / "fixtures" / "reports"
WARSAW = dt.timezone(dt.timedelta(hours=1))


def templates():
    return [json.loads(p.read_text()) for p in sorted(FIXTURES.glob("*.json"))]


def report_id(moment, n):
    return moment.strftime("%Y%m%dT%H%M%S") + "-" + hashlib.sha256(str(n).encode()).hexdigest()[:12]


def publish_many(directory, count, start=dt.datetime(2026, 12, 14, 6, 0, tzinfo=WARSAW), step_minutes=37):
    """Publish ``count`` reports into ``directory``, newest at ``start``, one every ``step_minutes``.

    Returns the report IDs, newest first.
    """
    base = templates()
    ids = []
    for n in range(count):
        report = copy.deepcopy(base[n % len(base)])
        moment = start - dt.timedelta(minutes=step_minutes * n)
        rid = report_id(moment, n)
        report["report_id"] = rid
        report["finished"] = moment.isoformat(timespec="seconds")
        publish.publish(report, directory, rid)
        ids.append(rid)
    return ids
