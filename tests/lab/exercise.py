"""Integration against a dedicated local sshd and authenticated TLS SMTP sink."""
import contextlib
import datetime as dt
import email
import importlib.util
import io
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
from unittest.mock import patch

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword

import sakura_cli as cli
import sakura_console as core
import sakura_jobs as jobs
import sakura_report_lifecycle as life
import sakura_server_cli as server

BASE = "[ubuntu]\n[oracle_linux]\n[test]\n[production]\n[linux:children]\nubuntu\noracle_linux\n"


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def invoke(api, root, *args, expected=0):
    with contextlib.redirect_stdout(io.StringIO()) as output:
        rc = cli.main(root, api, list(args))
    check(rc == expected, "Unexpected CLI result for " + args[0])
    return output.getvalue()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Sink:
    def __init__(self):
        self.messages = []

    async def handle_DATA(self, smtp, session, envelope):
        if not session.authenticated or not session.ssl:
            return "550 authentication and TLS required"
        self.messages.append((envelope.mail_from, tuple(envelope.rcpt_tos), envelope.original_content))
        return "250 accepted"


def smtp_lab(store, lab):
    cert, key = lab / "smtp.crt", lab / "smtp.key"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    sink = Sink()
    password = "synthetic-smtp-only"

    def authenticate(server, session, envelope, mechanism, auth_data):
        if isinstance(auth_data, LoginPassword) and auth_data.login == b"lab" and auth_data.password == password.encode():
            return AuthResult(success=True)
        return AuthResult(success=False, handled=False)

    port = free_port()
    cfg = {**store.config(), "smtp_host": "localhost", "smtp_port": port,
           "smtp_tls": "starttls", "smtp_user": "lab", "smtp_password": password,
           "sender": "reports@example.invalid", "recipients": "lab@example.invalid",
           "smtp_auto_retry": True}
    store.save(cfg)
    check("smtp_password" not in store.raw_config(), "Plaintext SMTP password persisted")
    # Before starting a listener, reserve the port without listen() so connect fails.
    with socket.socket() as blocked:
        blocked.bind(("127.0.0.1", port))
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}):
            when = core.now()
            report = {"title": "Lab mail", "target": "lab-node", "started": when,
                      "finished": when, "status": "OK", "runs": [],
                      "delivery": {"status": "Nie wysłano"}}
            saved = store.save_report(report, store.config())
    check(saved["delivery"].get("retryable") is True, "Pre-submission connection error not queued")
    controller = Controller(sink, hostname="127.0.0.1", port=port, tls_context=tls,
                            require_starttls=True, auth_required=True,
                            auth_require_tls=True, authenticator=authenticate)
    controller.start()
    try:
        # Trust only the synthetic lab certificate; no verification bypass.
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}):
            rows, skipped = life.report_rows(store)
            at = life.utcnow() + dt.timedelta(minutes=16)
            check(life.retry_locked(store, store.config(), rows, at) == (1, 1),
                  "Actual authenticated SMTP retry failed")
            check(life.retry_locked(store, store.config(), life.report_rows(store)[0], at) == (0, 0),
                  "Sent report was retried again")
            check(len(sink.messages) == 1, "Expected exactly one accepted SMTP message")
            sender, recipients, body = sink.messages[0]
            check(sender == cfg["sender"] and recipients == (cfg["recipients"],), "Unexpected recipients")
            message = email.message_from_bytes(body, policy=email.policy.default)
            check(message.get_body(preferencelist=("plain",)) is not None, "Missing plain part")
            check(message.get_body(preferencelist=("html",)) is not None, "Missing HTML part")
            check(password.encode() not in body, "Password leaked into email")
        print("PASS: verified STARTTLS, real SMTP authentication, saved report retry and MIME parts")
    finally:
        controller.stop()


def smtp_link_lab(store, lab):
    """Stage 10 over real STARTTLS SMTP: the report link is the only difference, and never stops mail."""
    import json
    import sakura_report_link as report_link
    import sakura_report_publish as publish
    cert, key = lab / "smtp.crt", lab / "smtp.key"
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    sink = Sink()
    cfg = store.config()
    published = lab / "published"
    published.mkdir(mode=0o750)
    os.chmod(published, 0o750)
    controller = Controller(sink, hostname="127.0.0.1", port=cfg["smtp_port"], tls_context=tls,
                            require_starttls=True, auth_required=True, auth_require_tls=True,
                            authenticator=lambda *a: AuthResult(success=True))
    before = len(store.reports())
    controller.start()
    try:
        with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}):
            def private(name, value):
                path = store.base / name
                path.write_text(json.dumps(value))
                os.chmod(path, 0o600)

            private(publish.CONFIG_NAME, {"version": 1, "directory": str(published)})
            when = core.now()
            saved = store.save_report({"title": "Lab link", "target": "lab-node", "started": when, "finished": when,
                                       "status": "OK", "runs": [], "delivery": {"status": "Nie wysłano"}}, cfg)
            check(saved["delivery"]["status"] == "Wysłano", "Integration off: message not sent")
            path = store.history / (saved["report_id"] + ".json")
            private(report_link.CONFIG_NAME, {"version": 1, "base_url": "https://reports.example.invalid"})
            check(store.resend(path) == "Wysłano", "Integration on: resend not sent")
            os.chmod(published, 0o777)  # unsafe: publication of the next report fails
            failed = store.save_report({"title": "Lab link", "target": "lab-node", "started": when, "finished": when,
                                        "status": "OK", "runs": [], "delivery": {"status": "Nie wysłano"}}, cfg)
            os.chmod(published, 0o750)
            check(failed["delivery"]["status"] == "Wysłano", "Failed publication stopped the message")
        check(len(sink.messages) == 3, "Expected exactly three accepted SMTP messages")
        parts = []
        for _, _, body in sink.messages:
            message = email.message_from_bytes(body, policy=email.policy.default)
            parts.append((message["Subject"], message.get_body(("plain",)).get_content(),
                          message.get_body(("html",)).get_content()))
        url = "https://reports.example.invalid/reports/" + saved["report_id"]
        off, on, unpublished = parts
        check(off[0] == on[0] == unpublished[0], "Subject changed")
        lines = on[1].splitlines()
        check(lines.count("View full report: " + url) == 1, "Plain text link missing")
        lines.remove("View full report: " + url)
        check(lines == off[1].splitlines(), "Plain text differs beyond the link")
        snippet = ('<p style="margin:0 0 8px"><a href="' + url + '" style="color:#8b3457;font-weight:bold">'
                   'View full report</a></p>')
        check(on[2].count(snippet) == 1 and on[2].replace(snippet, "", 1).splitlines() == off[2].splitlines(),
              "HTML differs beyond the link")
        check("View full report" not in off[1] + off[2] + unpublished[1] + unpublished[2],
              "Link without the integration or without publication")
        check(len(store.reports()) == before + 2, "A resend created a report")
        print("PASS: verified the report link over STARTTLS SMTP: only difference, absent when unpublished")
    finally:
        controller.stop()
        for name in (publish.CONFIG_NAME, report_link.CONFIG_NAME):
            (store.base / name).unlink(missing_ok=True)


def main():
    lab = Path(os.environ["SAKURA_LAB"])
    root = lab / "work"
    (root / "inventory.ini").write_text(BASE)
    (root / "ansible.cfg").write_text("[defaults]\nhost_key_checking = True\nretry_files_enabled = False\n")
    spec = importlib.util.spec_from_file_location("sakura_lab_inventory", core.REPO / "sakura-inventory.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = api
    spec.loader.exec_module(api)
    api.ROOT = root
    api.INV = root / "inventory.ini"
    api.setup_vault()
    # Print only bounded, redacted diagnostic output from inventory parsing in
    # this synthetic lab. Never print stdout: --list includes decrypted vars.
    original_ansible_run = api.ansible_run

    def trace_inventory(args, **kwargs):
        result = original_ansible_run(args, **kwargs)
        if args[0] == "ansible-inventory" and (result.returncode or result.stderr.strip()):
            diagnostic = result.stderr
            for value in ((lab / "password").read_text().strip(), api.read_vault_key()):
                diagnostic = diagnostic.replace(value, "[redacted]")
            print("LAB inventory validation rc=" + str(result.returncode), file=sys.stderr, flush=True)
            print(diagnostic[:1800], file=sys.stderr, flush=True)
        return result

    api.ansible_run = trace_inventory
    (root / "ansible.cfg").write_text("[defaults]\nhost_key_checking = True\nretry_files_enabled = False\nvault_password_file = " + str(api.VAULT_KEY) + "\n")
    address, port = os.environ["SAKURA_LAB_ADDRESS"], os.environ["SAKURA_LAB_PORT"]
    user, fingerprint = os.environ["SAKURA_LAB_USER"], os.environ["SAKURA_LAB_FINGERPRINT"]
    store = core.Store(root)
    automation_key = lab / "automation"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(automation_key)], check=True)
    store.save({**store.config(), "ssh_key": str(automation_key)})
    args = ("server", "add", "lab-node", "--address", address, "--port", port,
            "--user", user, "--os", "ubuntu", "--environment", "test", "--confirm", "ADD")
    # Only the interactive password input is substituted, not SSH or Ansible.
    secret = (lab / "password").read_text().strip()
    with patch.object(server, "password", return_value=secret) as prompt:
        try:
            invoke(api, root, *args, "--fingerprint", "SHA256:wrong")
        except ValueError as exc:
            check("fingerprint" in str(exc).lower(), "Unexpected host identity rejection")
        else:
            raise AssertionError("Wrong fingerprint accepted")
        prompt.assert_not_called()
        output = invoke(api, root, *args, "--fingerprint", fingerprint)
        check("Automation SSH and sudo: PASS" in output, "Registration did not verify automation")
    check("sudo: PASS" in invoke(api, root, "server", "test", "lab-node"), "Real sudo verification failed")
    ciphertext = api.vault_path("lab-node").read_text()
    check(ciphertext.startswith("$ANSIBLE_VAULT;") and secret not in ciphertext, "Sudo password not encrypted")
    print("PASS: pinned SSH host key, actual Ansible ping and password-authenticated sudo")
    with patch.object(server, "password", return_value="deliberately-wrong-password"):
        try:
            invoke(api, root, "server", "sudo", "lab-node", "--confirm", "SAVE")
        except ValueError:
            pass
        else:
            raise AssertionError("Wrong sudo password accepted")
    check(api.vault_path("lab-node").read_text() == ciphertext, "Failed sudo test overwrote Vault")
    invoke(api, root, "server", "edit", "lab-node", "--name", "lab-renamed", "--confirm", "EDIT")
    check("sudo: PASS" in invoke(api, root, "server", "test", "lab-renamed"), "Renamed host access failed")
    check("Automation SSH: PASS | sudo: PASS" in invoke(api, root, "server", "automation",
          "lab-renamed", "--confirm", "AUTHORIZE"), "Idempotent automation enrollment failed")
    print("PASS: registration enrolled distinct automation key; no second fingerprint or password")
    job = {"id": "0123456789ab", "name": "Lab OOM report", "task": "oom-audyt.yml",
           "target": "lab-renamed", "frequency": "daily", "time": "07:00"}
    jobs.save_job(store, job)
    # Exercise the actual unattended runner without starting systemd timers.
    report = store.run(job["task"], unattended=True, target=job["target"], title=job["name"])
    check(report["status"] != "BŁĄD" and report["runs"][0]["rc"] == 0, "Unattended remote diagnostics failed")
    check(any(e["type"] == "operations" for e in report["runs"][0]["events"]), "No remote measurements")
    print("PASS: unattended SSH and sudo, remote diagnostics and saved report")
    # Render real unit files, verify them with systemd's parser, never enable a timer.
    fake_home = lab / "unit-home"
    fake_home.mkdir()
    with patch.object(Path, "home", return_value=fake_home), patch.object(core, "systemctl"):
        jobs.install_job(store, job)
        unit_paths = jobs.unit_paths(job)
    subprocess.run(["systemd-analyze", "verify", *map(str, unit_paths)], check=True,
                   stdout=subprocess.DEVNULL)
    print("PASS: generated systemd service and timer syntax")
    jobs.job_path(store, job["id"]).unlink()
    invoke(api, root, "reports", "create", "custom-lab", "--title", "Lab composite",
           "--checks", "oom-audyt.yml", "journal-audyt.yml")
    profile_job = dict(job, id="abcdef012345", name="Lab composite", task="profile-custom-lab")
    jobs.save_job(store, profile_job)
    composite = jobs.run_job(store, profile_job, unattended=True)
    check(composite["status"] != "BŁĄD" and len(composite["runs"]) == 2,
          "Unattended composite failed")
    check(all(r["rc"] == 0 and r["expected_hosts"] == ["lab-renamed"] for r in composite["runs"]),
          "Unattended composite coverage failed")
    check(composite["profile"]["id"] == "custom-lab", "Wrong saved profile")
    with patch.object(Path, "home", return_value=fake_home), patch.object(core, "systemctl"):
        jobs.install_job(store, profile_job)
        unit_paths = jobs.unit_paths(profile_job)
    subprocess.run(["systemd-analyze", "verify", *map(str, unit_paths)], check=True,
                   stdout=subprocess.DEVNULL)
    jobs.job_path(store, profile_job["id"]).unlink()
    invoke(api, root, "reports", "delete", "custom-lab", "--confirm", "DELETE")
    print("PASS: custom profile, actual unattended composite diagnostics and unit syntax")
    import sakura_backup as backup
    snapshot = backup.create(store)
    check(backup.verify(store, snapshot["id"]) == snapshot, "Snapshot verification failed")
    recovered = backup.restore(store, snapshot["id"], lab / "recovered")
    check((recovered / "host_vars/lab-renamed/sakura-vault.yml").read_text() == ciphertext,
          "Recovered host Vault differs")
    check((recovered / "inventory.ini").read_bytes() == (root / "inventory.ini").read_bytes(),
          "Recovered inventory differs")
    check(len(core.Store(recovered).reports()) == len(store.reports()), "Recovered report history differs")
    check(not (recovered / ".ssh").exists(), "Recovery copied SSH keys")
    print("PASS: verified backup and actual recovery of encrypted host Vault and reports")
    invoke(api, root, "server", "remove", "lab-renamed", "--confirm", "REMOVE")
    check(api.vault_path("lab-renamed").read_text() == ciphertext, "Removal lost Vault")
    check(not api.load()[2], "Removed alias still in inventory")
    print("PASS: rename, failed password rollback and inventory removal retaining encrypted host_vars")
    smtp_lab(store, lab)
    smtp_link_lab(store, lab)


if __name__ == "__main__":
    import email.policy
    main()
