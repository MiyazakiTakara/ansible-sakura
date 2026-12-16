"""Fingerprints of the report e-mail for every reference report (stage 10 comparison).

    python -I tests/email_snapshot.py <repository> <fixtures directory>

Imports the e-mail code from <repository>, so the same script fingerprints an older checkout
(the "before" side, tests/data/email-before-stage-10.json) and the current one.
"""
import hashlib, json, sys
from pathlib import Path
repo = Path(sys.argv[1]); fixtures = Path(sys.argv[2])
sys.path.insert(0, str(repo))
import sakura_console as c
from sakura_report_html import report_html, display_status, display_title
out = {}
for path in sorted(fixtures.glob("reports/*.json")) + sorted(fixtures.glob("scale/*.json")):
    r = json.loads(path.read_text())
    subject = f'[Sakura Ansible] {display_status(r["status"])}: {display_title(r["title"])}'
    text = c.render(r, compact=bool(r.get("profile")), include_delivery=False)
    page = report_html(r)
    out[path.stem] = {"subject": subject, "text": hashlib.sha256(text.encode()).hexdigest(),
                      "html": hashlib.sha256(page.encode()).hexdigest()}
print(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False))
