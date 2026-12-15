"""Stage 3 (issue #41): the web viewer is opt-in and isolated from the controller.

The controller's modules, callback plugins and installer never import the
viewer or its dependencies, so Sakura Ansible behaves exactly as before
whether or not the viewer is installed. The viewer's own tests run in its own
virtual environment (tests_web, .github/workflows/reports-web.yml).
"""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
WEB = {"sakura_reports_web", "fastapi", "starlette", "uvicorn", "jinja2", "pydantic", "anyio", "httpx"}


def imports(path):
    tree = ast.parse(path.read_text(), str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module.split(".")[0]


class WebIsolationTests(unittest.TestCase):
    def test_controller_code_never_imports_the_viewer(self):
        files = sorted(ROOT.glob("*.py")) + sorted((ROOT / "callback_plugins").glob("*.py"))
        self.assertGreater(len(files), 20)
        for path in files:
            with self.subTest(path.name):
                self.assertFalse(set(imports(path)) & WEB)

    def test_the_installer_and_playbooks_do_not_install_or_start_it(self):
        for path in [ROOT / "install.sh"] + sorted((ROOT / "playbooks").glob("*.yml")):
            text = path.read_text()
            for word in ("sakura_reports_web", "sakura-reports-web", "uvicorn", "fastapi"):
                self.assertNotIn(word, text, path.name)

    def test_the_viewer_reads_reports_only_through_publication(self):
        package = ROOT / "sakura_reports_web"
        allowed = {"sakura_report_publish", "sakura_report_model", "sakura_reports_view"}
        for path in sorted(package.glob("*.py")):
            with self.subTest(path.name):
                own = {name for name in imports(path) if name.startswith("sakura")} - {"sakura_reports_web"}
                self.assertLessEqual(own, allowed)

    def test_the_main_suite_does_not_need_the_viewer_dependencies(self):
        for path in sorted((ROOT / "tests").glob("*.py")):
            with self.subTest(path.name):
                self.assertFalse(set(imports(path)) & (WEB - {"sakura_reports_web"}))


if __name__ == "__main__":
    unittest.main()


class ProfileNamesTests(unittest.TestCase):
    def test_the_view_names_every_built_in_profile(self):
        # The report list offers a filter per built-in profile, taken from the view model's
        # names; a profile added to the registry must be named there too.
        import sakura_report_profiles as profiles
        import sakura_reports_view as view
        built_in = {k for k in view.PROFILE_KIND if k not in ("check", "maintenance", "legacy")}
        self.assertEqual(set(profiles.PROFILES), built_in)
