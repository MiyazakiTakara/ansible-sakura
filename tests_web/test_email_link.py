"""Stage 10: a "View full report" link from e-mail, opened in the viewer.

The link is built by the controller's own code (sakura_report_link) for the published reference
reports and opened as a recipient would: without a session it leads to sign-in and nothing
else, and after local or Keycloak sign-in the browser lands on that report.

Run with the viewer's virtual environment:
    python -m unittest discover -s tests_web -t .
"""
import json
from pathlib import Path
from urllib.parse import urlsplit

import sakura_report_link as link
from tests_web.test_oidc import OidcViewer
from tests_web.test_web import FIXTURES

ORIGIN = link.normalise("https://reports.example.org")
LEGACY = "20261102T053210-a95d3fc31a98"  # saved before report IDs were stored in reports


def emailed(path):
    """The link the controller puts in the e-mail for this report, and the path a browser requests."""
    report_id = link.report_id_of(json.loads(Path(path).read_text()), path)
    url = ORIGIN + "/reports/" + report_id
    return report_id, urlsplit(url).path


class EmailLinkTests(OidcViewer):
    def kinds(self):
        """Every reference report: current, historical, failed and partial ones."""
        out = {}
        for path in FIXTURES:
            report = json.loads(Path(path).read_text())
            out.setdefault(("legacy" if "report_id" not in report else report["status"]), []).append(path)
        self.assertEqual(sorted(out), sorted(["legacy", "OK", "OSTRZEŻENIE", "BŁĄD"]))
        return out

    def test_without_a_session_the_link_leads_to_sign_in_and_reveals_nothing(self):
        client = self.app_client()
        for path in FIXTURES:
            report_id, target = emailed(path)
            with self.subTest(report=report_id):
                response = client.get(target)
                self.assertEqual((response.status_code, response.headers["location"]), (303, "/login?next=" + target))
                self.assertNotIn(report_id, response.text)
        # An ID that does not exist is treated the same way: the link is no oracle.
        missing = "/reports/20990101T000000-000000000000"
        response = client.get(missing)
        self.assertEqual((response.status_code, response.headers["location"]), (303, "/login?next=" + missing))

    def test_local_sign_in_returns_to_the_report_from_the_email(self):
        for kind, paths in self.kinds().items():
            for path in paths[:2]:
                report_id, target = emailed(path)
                with self.subTest(kind=kind, report=report_id):
                    client = self.app_client()
                    login = client.get(target).headers["location"]
                    page = client.get(login)
                    self.assertIn("Sign in to open report", page.text)
                    response = self.sign_in(client, next_path=target)
                    self.assertEqual((response.status_code, response.headers["location"]), (303, target))
                    page = client.get(target)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(report_id, page.text)

    def test_keycloak_sign_in_returns_to_the_report_from_the_email(self):
        for kind, paths in self.kinds().items():
            for path in paths[:2]:
                report_id, target = emailed(path)
                with self.subTest(kind=kind, report=report_id):
                    client = self.app_client()
                    login = client.get(target).headers["location"]
                    self.assertIn('href="/auth/oidc/start?next=' + target + '"', client.get(login).text)
                    client, response = self.sso_sign_in(client, next_path=target)
                    self.assertEqual((response.status_code, response.headers["location"]), (303, target))
                    page = client.get(target)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(report_id, page.text)

    def test_the_historical_report_without_an_id_field(self):
        legacy = [p for p in FIXTURES if Path(p).stem == LEGACY]
        self.assertEqual(len(legacy), 1)
        self.assertEqual(emailed(legacy[0]), (LEGACY, "/reports/" + LEGACY))
        client = self.app_client()
        response = self.sign_in(client, next_path="/reports/" + LEGACY)
        self.assertEqual(response.headers["location"], "/reports/" + LEGACY)
        self.assertEqual(client.get("/reports/" + LEGACY).status_code, 200)

    def test_an_edited_link_cannot_carry_a_destination_or_a_credential(self):
        report_id, target = emailed(FIXTURES[3])
        client = self.app_client()
        response = client.get(target + "?token=abc&next=https://evil.example")
        self.assertEqual(response.headers["location"], "/login?next=" + target)  # the query is dropped
        for hostile in ("https://evil.example/", "//evil.example", "/reports/../admin", target + "/../../x",
                        "/reports/" + report_id + "?x=1"):
            with self.subTest(next=hostile):
                response = self.sign_in(self.app_client(), next_path=hostile)
                self.assertEqual((response.status_code, response.headers["location"]), (303, "/reports"))
        client, response = self.sso_sign_in(next_path="https://evil.example/")
        self.assertEqual(response.headers["location"], "/reports")
