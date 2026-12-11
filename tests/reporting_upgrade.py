"""Exercise old and new installed launchers against disposable controller data."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

BASE = "8a399ef02bb8a848217b948ec81148993a403e74"
REPO = Path(__file__).resolve().parents[1]
INVENTORY = "[ubuntu]\nlab-node ansible_connection=local ansible_become=false\n[oracle_linux]\n[test]\nlab-node\n[production]\n[linux:children]\nubuntu\noracle_linux\n"


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() == 0:
        raise SystemExit("Run only on the unprivileged disposable GitHub runner.")
    head = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    with tempfile.TemporaryDirectory(prefix="sakura-upgrade-") as temp:
        root = Path(temp)
        repo, home = root / "repo", root / "home"
        home.mkdir(mode=0o700)
        work = home / "work"
        work.mkdir(mode=0o700)
        (work / "inventory.ini").write_text(INVENTORY)
        env = dict(os.environ, HOME=str(home), LC_ALL="C.UTF-8")
        for key in ("ANSIBLE_CONFIG", "ANSIBLE_VAULT_PASSWORD_FILE", "ANSIBLE_VAULT_IDENTITY_LIST",
                    "SSH_AUTH_SOCK", "SSH_AGENT_PID", "PYTHONPATH"):
            env.pop(key, None)

        def run(*args, expected=0):
            p = subprocess.run(args, cwd=root, env=env, text=True, capture_output=True, timeout=120)
            if p.returncode != expected:
                raise AssertionError(f"Command failed: {args[0]} rc={p.returncode}\n{p.stdout}\n{p.stderr}")
            return p.stdout

        run("git", "clone", "--shared", "--no-checkout", str(REPO), str(repo))
        run("git", "-C", str(repo), "checkout", "--detach", BASE)
        run("bash", str(repo / "install.sh"), str(work))
        launcher = str(home / ".local/bin/sakura")

        def sakura(*args, expected=0):
            return run(launcher, *args, expected=expected)

        state = work / ".sakura-automation"
        sakura("run", "oom-audyt.yml", "--target", "lab-node")
        old_report, = (state / "reports").glob("*.json")
        old_data = json.loads(old_report.read_text())
        assert "schema_version" not in old_data
        old_text = sakura("report", "--latest")
        sakura("createtask", "--name", "Legacy OOM", "--playbook", "oom-audyt.yml",
               "--target", "lab-node", "--frequency", "daily", "--time", "07:00")
        old_job, = (state / "jobs").glob("*.json")
        settings = state / "settings.json"
        settings.write_text(json.dumps({"smtp_host": "", "smtp_password": "synthetic-only"}))
        settings.chmod(0o600)
        sakura("housekeeping", "migrate-smtp")
        assert "smtp_password_vault" in json.loads(settings.read_text())
        vault = home / ".config/sakura-inventory/vault.key"
        preserved = {p: p.read_bytes() for p in (old_report, old_job, settings, vault,
                                                  work / "inventory.ini", work / "ansible.cfg")}
        snapshot = root / "before"
        shutil.copytree(work, snapshot, symlinks=True)

        # Installed launchers and unit paths point to the checkout, as on a controller.
        run("git", "-C", str(repo), "checkout", "--detach", head)
        # RC-02 adds only the delivery outcome to the existing text format.
        # All other lines must remain identical, including their order.
        expected = old_text.splitlines(keepends=True)
        finished = next(i for i, line in enumerate(expected) if line.startswith("Finished: "))
        assert old_data["delivery"]["status"] == "Nie wysłano"
        expected.insert(finished + 1, "Mail: Not sent\n")
        assert sakura("report", "--latest") == "".join(expected)
        assert old_report.read_bytes() == preserved[old_report]
        assert "vault" in sakura("housekeeping", "status")
        sakura("reports", "create", "custom-upgrade", "--title", "Upgrade check",
               "--checks", "oom-audyt.yml", "journal-audyt.yml")
        sakura("reports", "run", "custom-upgrade", "--target", "lab-node")
        sakura("createtask", "--name", "New composite", "--profile", "custom-upgrade",
               "--target", "lab-node", "--frequency", "daily", "--time", "08:00")
        reports = list((state / "reports").glob("*.json"))
        assert len(reports) == 2
        new_report = next(p for p in reports if p != old_report)
        new_data = json.loads(new_report.read_text())
        assert new_data["schema_version"] == 2 and new_data["profile"]["id"] == "custom-upgrade"
        assert len(new_data["runs"]) == 2
        assert new_data["assessment"]["rules_version"] == 3
        assert all(p.read_bytes() == value for p, value in preserved.items())
        assert not (home / ".config/systemd/user").exists()
        print("PASS: actual pre-RF installation and upgrade; legacy reports, jobs, Vault and settings unchanged")

        # Old code cannot execute new profile jobs. Keep the new state separately
        # and restore the complete pre-upgrade working directory before rollback.
        upgraded = root / "upgraded"
        work.rename(upgraded)
        shutil.copytree(snapshot, work, symlinks=True)
        run("git", "-C", str(repo), "checkout", "--detach", BASE)
        assert sakura("report", "--latest") == old_text
        assert "vault" in sakura("housekeeping", "status")
        assert all(p.read_bytes() == value for p, value in preserved.items())
        assert len(list((work / ".sakura-automation/jobs").glob("*.json"))) == 1
        assert (upgraded / ".sakura-automation/profiles/custom-upgrade.json").exists()
        assert (upgraded / ".sakura-automation/reports" / new_report.name).exists()
        sakura("run", "oom-audyt.yml", "--target", "lab-node")
        assert len(list((work / ".sakura-automation/reports").glob("*.json"))) == 2
        print("PASS: rollback to previous revision with pre-upgrade state; new profile data archived; old runner works")


if __name__ == "__main__":
    main()
