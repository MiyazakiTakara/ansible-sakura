"""Interactive chart specs (issue #41, stage 9): typed, checked, honest about missing values."""
import json
import math
import re
from pathlib import Path

import sakura_report_registry as registry
from sakura_reports_web import charts, renderers
from sakura_reports_web.security import json_script
import unittest

from tests_web import test_report_view as rv
from tests_web.test_report_view import BACKUP, DEMO, MAINTENANCE, SCALE_COMPREHENSIVE, UPDATES, FixturePages, demo_check, ids

TLS = "20261211T054540-62b8e9f0fcf8"

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "sakura_reports_web" / "static" / "js"
SPEC = re.compile(r'<script type="application/json" data-chart-spec>(.*?)</script>', re.S)


def specs_of(page):
    return [json.loads(block) for block in SPEC.findall(page)]


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for x in value:
            yield from strings(x)
    elif isinstance(value, dict):
        for x in value.values():
            yield from strings(x)


def numbers(value, key=""):
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        yield key, value
    elif isinstance(value, list):
        for x in value:
            yield from numbers(x, key)
    elif isinstance(value, dict):
        for k, x in value.items():
            yield from numbers(x, k)


class ChartSpecPageTests(FixturePages):
    """Every chart spec of the 39 reports, as the page carries it."""

    def test_every_figure_with_a_chart_form_carries_a_valid_spec(self):
        kinds = set()
        for rid, page in self.pages.items():
            with self.subTest(rid):
                figures = page.count('<figure class="viz')
                found = specs_of(page)
                self.assertEqual(len(found), page.count('data-chart="'))
                self.assertEqual(len(found), figures, "every figure of these reports has a chart form")
                for spec in found:
                    self.assertEqual(spec["v"], charts.VERSION)
                    self.assertIn(spec["kind"], charts.KINDS)
                    self.assertTrue(spec["summary"])
                    charts.clean(spec)  # what the page carries passes the check again
                    kinds.add(spec["kind"])
        self.assertEqual(kinds, set(charts.KINDS))

    def test_every_chart_link_has_a_target_in_the_page(self):
        for rid, page in self.pages.items():
            with self.subTest(rid):
                anchors = ids(page)
                for spec in specs_of(page):
                    for key, value in self._gotos(spec):
                        self.assertIn(value, anchors, f"{spec['kind']} {key}")

    def _gotos(self, value, key=""):
        if isinstance(value, dict):
            for k, x in value.items():
                if k == "goto" and x:
                    yield k, x
                else:
                    yield from self._gotos(x, k)
        elif isinstance(value, list):
            for x in value:
                yield from self._gotos(x, key)

    def test_numbers_are_finite_and_texts_carry_units(self):
        for rid, page in self.pages.items():
            for spec in specs_of(page):
                for key, n in numbers(spec):
                    self.assertTrue(math.isfinite(n), (rid, key))
                if spec["kind"] in ("bars", "bullet") and spec.get("orient") == "h":
                    for row in spec["rows"]:
                        # The tooltip value is the table's text: exact, with its unit when the unit has one.
                        self.assertTrue(row["text"])
                        if spec["axis"]["unit"]:
                            self.assertRegex(row["text"], r"\d")

    def test_a_missing_value_is_never_a_number(self):
        for rid, page in self.pages.items():
            for spec in specs_of(page):
                if spec["kind"] == "heatmap":
                    for cell in spec["cells"]:
                        if cell["value"] is None and cell["tone"] is None:
                            self.assertIn(cell["text"], ("No data", "No swap configured", "Not recorded"))
                if spec["kind"] in ("bars", "bullet"):
                    self.assertTrue(all(isinstance(r["value"], (int, float)) for r in spec["rows"]))

    def test_resource_heatmap_keeps_missing_values_missing(self):
        # One host without CPU, without a swap total and with no swap at all on another: no cell becomes 0.
        model = self.model(SCALE_COMPREHENSIVE)
        rows = [r for s in model["results"] for c in s["checks"] if c["file"] == "diagnostyka-rozszerzona.yml"
                for r in c["rows"] if r.get("values")]
        first, second = rows[0], rows[1]
        first["values"].pop("CPU busy percent", None)
        first["values"].pop("Swap total MiB", None)
        second["values"]["Swap total MiB"] = {**second["values"]["Swap total MiB"], "value": 0}
        spec = renderers.resources_extra(model)["figures"][0]["chart"]
        cells = {(spec["rows"][c["y"]]["host"], spec["columns"][c["x"]]): c for c in spec["cells"]}
        self.assertEqual((cells[first["host"], "CPU busy"]["value"], cells[first["host"], "CPU busy"]["text"]),
                         (None, "No data"))
        self.assertEqual((cells[first["host"], "Swap"]["value"], cells[first["host"], "Swap"]["text"]),
                         (None, "Not recorded"))
        self.assertEqual((cells[second["host"], "Swap"]["value"], cells[second["host"], "Swap"]["text"]),
                         (None, "No swap configured"))

    def test_stacked_counts_never_add_overlapping_categories(self):
        page = self.pages[UPDATES]
        spec = next(s for s in specs_of(page) if s["kind"] == "stacked" and "Ubuntu security" in
                    [x["name"] for x in s["series"]])
        self.assertEqual([x["name"] for x in spec["series"]], ["Ubuntu security", "Other candidates"])
        model = self.model(UPDATES)
        audits = {r["host"]: r["records"]["audit"] for c in model["results"] for ch in c["checks"]
                  if ch["file"] == "aktualizacje-audyt-szczegolowy.yml" for r in ch["rows"] if "audit" in r["records"]}
        for i, cat in enumerate(spec["categories"]):
            security, other = (s["data"][i] for s in spec["series"])
            a = audits[cat["host"]]
            self.assertEqual(security + other, a["kandydaci"])  # held candidates are a subset, never added
            self.assertEqual(security, a["ubuntu_security"])

    def test_aggregates_can_be_recounted_per_host_without_double_counting(self):
        for rid, page in self.pages.items():
            for spec in specs_of(page):
                if spec["kind"] in ("pie", "donut"):
                    for item in spec["items"]:
                        self.assertEqual(sum(item["hosts"].values()), item["value"], (rid, item["name"]))
                if spec["kind"] == "stacked" and spec["scope"] == "tally":
                    for j, series in enumerate(spec["series"]):
                        for i in range(len(spec["categories"])):
                            n = sum(1 for p in spec["pairs"] if p[0] == i and p[2] == series["key"])
                            self.assertEqual(n, series["data"][i] or 0, (rid, series["name"]))
                if spec["kind"] == "histogram":
                    for i, b in enumerate(spec["bins"]):
                        self.assertEqual(sum(1 for it in spec["items"] if it[0] == i), b["count"])
                        self.assertEqual(sorted(it[2] for it in spec["items"] if it[0] == i), sorted(b["labels"]))

    def test_timeline_rows_keep_their_own_times(self):
        for rid, page in self.pages.items():
            for spec in specs_of(page):
                if spec["kind"] != "timeline":
                    continue
                runs = {r["run_id"]: r for r in self.store.get(rid)[1]["runs"]}
                for row in spec["rows"]:
                    run = runs[row["name"].split(" ", 1)[0]]
                    self.assertEqual(row["start"], int(charts.view._moment(run["started"]).timestamp() * 1000))
                    self.assertEqual(row["end"], int(charts.view._moment(run["finished"]).timestamp() * 1000))
                    self.assertGreaterEqual(row["end"], row["start"])

    def test_before_after_draws_only_recorded_sides(self):
        spec = next(s for s in specs_of(self.pages[MAINTENANCE]) if s["kind"] == "dumbbell")
        for row in spec["rows"]:
            if row["atext"] in ("Not recorded", "Not applicable", "Ambiguous"):
                self.assertIsNone(row["a"])
            if row["btext"] in ("Not recorded", "Not applicable", "Ambiguous"):
                self.assertIsNone(row["b"])

    def test_backup_grid_states_are_words_with_tones(self):
        spec = next(s for s in specs_of(self.pages[BACKUP]) if s["kind"] == "heatmap")
        self.assertTrue(all(c["tone"] in ("ok", "err", "na") and c["text"] for c in spec["cells"]))

    def test_scale_report_charts_keep_every_row_for_the_filter_and_cap_the_drawing(self):
        page = self.pages[SCALE_COMPREHENSIVE]
        ranked = [s for s in specs_of(page) if s["kind"] in ("bars", "bullet") and s.get("orient") == "h"]
        self.assertTrue(any(len(s["rows"]) > s["cap"] for s in ranked))
        for s in ranked:
            self.assertLessEqual(s["cap"], 20)
        self.assertNotIn("{'shown'", page)  # the cap note is text, not a dictionary
        self.assertRegex(page, r"Showing the 20 [a-z ]+ of \d+ [a-z]+\. The data table lists all \d+\.")

    def test_host_filter_lists_the_hosts_the_charts_hold(self):
        for rid in (UPDATES, SCALE_COMPREHENSIVE):
            page = self.pages[rid]
            chips = re.findall(r'<input type="checkbox" value="([^"]+)" data-chart-host checked>', page)
            held = set().union(*(charts.hosts_of(s) for s in specs_of(page)))
            self.assertEqual(set(chips), held)
            self.assertEqual(len(chips), len(set(chips)))
            self.assertIn("data-host-filter hidden", page)  # shown only by JavaScript

    def test_tools_are_hidden_until_javascript_shows_them(self):
        for rid, page in self.pages.items():
            with self.subTest(rid):
                self.assertIn('data-copy="report-id"', page)
                self.assertRegex(page, r'<button class="btn btn-quiet btn-s copy"[^>]* hidden>Copy ID</button>')
                for tool in re.findall(r"<[^>]+data-(?:expand-group|finding-filters|host-filter)[^>]*>", page):
                    self.assertIn(" hidden", tool)


class SpecCheckTests(unittest.TestCase):
    """``charts.clean``: the closed shape every spec must have before it reaches a page."""

    BASE = {"kind": "bars", "orient": "h", "scope": "rows", "summary": "s",
            "rows": [{"label": "web-01", "host": "web-01", "value": 1, "text": "1", "goto": "m-x--web-01",
                      "tone": "bar"}]}

    def spec(self, **change):
        out = json.loads(json.dumps(self.BASE))
        out["rows"][0].update(change)
        return out

    def test_a_valid_spec_passes_and_gets_a_version(self):
        self.assertEqual(charts.clean(self.spec())["v"], charts.VERSION)

    def test_refused_shapes(self):
        for change in ({"value": float("nan")}, {"value": float("inf")}, {"tone": "red"},
                       {"goto": "javascript:alert(1)"}, {"goto": "#x"}, {"goto": "a b"}, {"label": "x" * 401},
                       {"value": object()}):
            with self.subTest(change):
                with self.assertRaises(charts.Invalid):
                    charts.clean(self.spec(**change))
                self.assertIsNone(charts.safe(self.spec(**change)))
        for top in ({"kind": "line"}, {"kind": None}, {"scope": "all"}):
            with self.subTest(top):
                with self.assertRaises(charts.Invalid):
                    charts.clean({**self.BASE, **top})

    def test_hostile_text_stays_text_in_the_page_block(self):
        hostile = '</script><script>alert(1)</script><img src=x onerror=alert(2)>&amp; '
        block = str(json_script(charts.clean(self.spec(label=hostile)), marker="chart-spec"))
        inner = block[len('<script type="application/json" data-chart-spec>'):-len("</script>")]
        self.assertNotRegex(inner, "[<>& ]")
        self.assertEqual(json.loads(inner)["rows"][0]["label"], hostile)
        with self.assertRaises(ValueError):
            json_script({}, marker='x" onload="1')

    def test_missing_values_are_left_out_of_rankings(self):
        fig = {"type": "bar", "title": "T", "rows": [
            {"label": "a", "host": "a", "value": 5, "text": "5", "goto": None, "severity": None},
            {"label": "b", "host": "b", "value": None, "text": "", "goto": None, "severity": None}],
               "axis": {"unit": "", "factor": 1, "decimals": 0}, "unit": "count", "shown": 2}
        spec = charts.from_figure(fig)
        self.assertEqual([r["label"] for r in spec["rows"]], ["a"])
        self.assertEqual(spec["table_hosts"], ["a", "b"])  # the table still lists b

    def test_heatmap_cell_without_a_value_keeps_none(self):
        spec = charts.clean(charts.heatmap("T", ["CPU"], [("a", "a", None)], [(0, 0, None, "No data", None)], ["a"]))
        self.assertIsNone(spec["cells"][0]["value"])

    def test_scripts_choose_builders_by_kind_never_by_playbook(self):
        names = [n for n in registry.CHECKS] + [n[:-4] for n in registry.CHECKS]
        for script in ("charts.js", "report.js"):
            text = (JS / script).read_text()
            self.assertNotIn(".yml", text)
            for name in names:
                self.assertNotIn(name, text, script)
            self.assertNotRegex(text, r"innerHTML\s*=|insertAdjacentHTML|document\.write|eval\(|new Function")
        charts_js = (JS / "charts.js").read_text()
        for kind in charts.KINDS:
            self.assertRegex(charts_js, rf"build\.{kind}\s*=")


class NewMetricChartTests(unittest.TestCase):
    """A playbook added only through the registry gets interactive charts with no JavaScript change."""

    setUp = rv.NewPlaybookPageTests.setUp  # the helpers only: its tests run in test_report_view
    page = rv.NewPlaybookPageTests.page

    def test_declared_charts_become_typed_specs(self):
        registry._checks[DEMO] = demo_check(categories=True)
        for hosts in (6, 40):
            with self.subTest(hosts=hosts):
                page = self.page(hosts, categories=True)
                found = {s["summary"].split("?")[0] + "?": s for s in specs_of(page)}
                heap = found["Which hosts use the most heap?"]
                self.assertIn(heap["kind"], ("bars", "bullet"))
                self.assertTrue(heap["refs"], "thresholds from the declared policy")
                self.assertNotIn("app-03", [r["host"] for r in heap["rows"]])  # recorded nothing: not drawn
                mode = found["Which mode is each node in?"]
                self.assertEqual((mode["kind"], mode["orient"], mode["scope"]), ("bars", "v", "tally"))
                self.assertEqual([r["label"] for r in mode["rows"]][:1], ["Active"])
                self.assertEqual(sum(r["value"] for r in mode["rows"]), len(mode["facts"]))
                self.assertEqual(sum(r["value"] for r in mode["rows"]), hosts - 3)
                for spec in specs_of(page):
                    charts.clean(spec)


class ThresholdWordingTests(FixturePages):
    """An "above" statistic reads in the direction of its stored policy, with the warning level it uses."""

    def tile(self, page, label):
        body = re.sub(r"<[^>]+>", " ", page)
        body = re.sub(r"\s+", " ", body)
        i = body.index(label)
        return body[i:i + 160]

    def test_higher_is_worse(self):
        page = self.pages[SCALE_COMPREHENSIVE]
        tile = self.tile(page, "Memory used, at or above the warning level")
        self.assertIn("Hosts at or above the warning level (85.0%)", tile)
        self.assertNotIn("lower is worse", tile)

    def test_lower_is_worse_days_to_certificate_expiry(self):
        page = self.pages[TLS]
        tile = self.tile(page, "Days remaining, at or below the warning level")
        self.assertIn("at or below the warning level (30 d); lower is worse", tile)
        self.assertNotIn("above", tile)

    def test_outside_range_and_mixed_policies(self):
        records = [{"host": "a", "value": 3, "unit": "count", "policy": {"direction": "outside_range", "warning": [1, 5]}},
                   {"host": "b", "value": 9, "unit": "count", "policy": {"direction": "outside_range", "warning": [1, 5]}}]
        stat = rv.view.statistic({}, "x.yml", "k", "above", records)
        self.assertEqual((stat["direction"], stat["warning"], stat["subject"], stat["text"]), ("outside_range", "1 to 5", "hosts", "1 of 2"))
        records[1]["policy"] = {"direction": "higher_is_worse", "warning": 5}
        stat = rv.view.statistic({}, "x.yml", "k", "above", records)
        self.assertIsNone(stat["direction"])  # mixed: the page says "past a warning threshold"
        self.assertIsNone(stat["warning"])

    def test_no_label_lowercases_an_abbreviation(self):
        page = self.pages[SCALE_COMPREHENSIVE]
        self.assertIn("Highest CPU busy", page)
        self.assertNotIn("cPU", page)


class LayoutTests(FixturePages):
    def test_a_chart_alone_in_the_last_row_spans_the_row(self):
        page = self.pages[BACKUP]
        groups = re.findall(r'<div class="viz-grid">(.*?)</div>\s*</div>\s*</details>', page, re.S)
        self.assertTrue(groups)
        for g in groups:
            figs = re.findall(r'<figure class="([^"]+)"(?: data-chart="(\w+)")?', g)
            plain = [f for f in figs if "viz-wide" not in f[0]]
            if figs and "viz-wide" not in figs[-1][0] and figs[-1][1] not in ("pie", "donut"):
                # The last figure is half width only when it has a partner in its row.
                run = 0
                for cls, _ in figs:
                    run = 0 if "viz-wide" in cls else run + 1
                self.assertEqual(run % 2, 0, figs)
        self.assertTrue(any("viz-wide" in f for g in groups for f, _ in re.findall(r'<figure class="([^"]+)"(?: data-chart="(\w+)")?', g)))
