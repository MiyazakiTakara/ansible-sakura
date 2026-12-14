"""Exercise the installed curses application in an isolated real Linux PTY.

Run only as the unprivileged GitHub Actions runner. All fixtures, keys and
controller data live in a temporary directory. No SSH or SMTP requests, live
systemd changes or package updates are needed for these keyboard tests.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import pexpect
import pyte

REPO = Path(__file__).resolve().parents[1]
INVENTORY = "[ubuntu]\nlab-node ansible_connection=local ansible_become=false\n[oracle_linux]\n[test]\nlab-node\n[production]\n[linux:children]\nubuntu\noracle_linux\n"
RIGHT, LEFT = "\x1bOC", "\x1bOD"
DOWN, UP = "\x1bOB", "\x1bOA"
END, HOME = "\x1bOF", "\x1bOH"
ESC, ENTER = "\x1b", "\r"


class Terminal:
    def __init__(self, launcher, env, root, size):
        rows, cols = size
        self.screen = pyte.Screen(cols, rows)
        self.stream = pyte.Stream(self.screen)
        self.child = pexpect.spawn(str(launcher), cwd=str(root), env=env,
                                   dimensions=size, encoding="utf-8", timeout=10)
        self.child.delaybeforesend = 0.05

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.child.close(force=True)

    def visible(self):
        return "\n".join(line.rstrip() for line in self.screen.display)

    def wait(self, *expected, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self.stream.feed(self.child.read_nonblocking(65536, timeout=0.15))
                continue  # drain the entire redraw before checking its contents
            except pexpect.TIMEOUT:
                if all(value in self.visible() for value in expected):
                    return
            except pexpect.EOF:
                break
        raise AssertionError(f"Expected {expected!r}; terminal:\n{self.visible()}")

    def send(self, key, *expected):
        self.child.send(key)
        self.wait(*expected)

    def resize(self, rows, cols, *expected):
        self.screen.resize(lines=rows, columns=cols)
        self.child.setwinsize(rows, cols)
        self.wait(*expected)

    def exit(self):
        self.child.send(ESC)
        self.child.expect(pexpect.EOF)
        self.child.close()
        assert self.child.exitstatus == 0, self.child.exitstatus


def private_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


def main():
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() == 0:
        raise SystemExit("Run only on the unprivileged disposable GitHub runner.")
    with tempfile.TemporaryDirectory(prefix="sakura-pty-") as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir(mode=0o700)
        work = home / "working directory"
        env = dict(os.environ, HOME=str(home), TERM="xterm-256color",
                   LC_ALL="C.UTF-8", XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_DATA_HOME=str(home / ".local/share"),
                   XDG_CACHE_HOME=str(home / ".cache"))
        for key in ("ANSIBLE_CONFIG", "ANSIBLE_VAULT_PASSWORD_FILE",
                    "ANSIBLE_VAULT_IDENTITY_LIST", "SSH_AUTH_SOCK",
                    "SSH_AGENT_PID", "PYTHONPATH", "XDG_RUNTIME_DIR",
                    "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(key, None)

        def run(*args, expected=0):
            p = subprocess.run(args, cwd=root, env=env, text=True,
                               capture_output=True, timeout=120)
            assert p.returncode == expected, (args, p.returncode, p.stdout, p.stderr)
            return p.stdout

        run("bash", str(REPO / "install.sh"), str(work))
        launcher = home / ".local/bin/sakura"
        vault = home / ".config/sakura-inventory/vault.key"
        inventory = work / "inventory.ini"
        config = work / "ansible.cfg"
        assert vault.is_file() and vault.stat().st_mode & 0o777 == 0o600
        assert launcher.stat().st_mode & 0o777 == 0o700
        assert "No saved reports." in run(str(launcher), "history")
        with Terminal(launcher, env, root, (24, 80)) as t:
            t.wait("Sakura Ansible", "Inventory: 0 hosts")
            t.send(ENTER, "Inventory is empty.")
            t.send(ESC, "Inventory: 0 hosts")
            t.exit()
        print("PASS: clean install and actual empty-inventory console", flush=True)

        inventory.write_text(INVENTORY, encoding="utf-8")
        original = {p: p.read_bytes() for p in (inventory, config, vault)}
        run("bash", str(REPO / "install.sh"), str(work))
        assert all(p.read_bytes() == value for p, value in original.items())
        assert "lab-node" in run(str(launcher), "servers")
        print("PASS: reinstall preserves inventory, configuration and Vault key", flush=True)

        for rows, cols in ((30, 120), (24, 80), (12, 40)):
            with Terminal(launcher, env, root, (rows, cols)) as t:
                t.wait("Inventory: 1 hosts")
                t.send(DOWN, "> Add server")
                t.send("\t", "> Edit server")
                t.send(UP, "> Add server")
                t.send(HOME, "> Servers")
                t.send(RIGHT, "Select a playbook")
                t.send(RIGHT, "> Run daily report now")
                t.send(RIGHT, "> Report profiles")
                t.send(RIGHT, "Local configuration")
                t.send(LEFT, "> Report profiles")
                t.exit()
            print(f"PASS: actual tab and keyboard navigation at {cols}x{rows}", flush=True)

        with Terminal(launcher, env, root, (24, 80)) as t:
            t.wait("Inventory: 1 hosts")
            t.resize(8, 28, "Enlarge the terminal.")
            t.send(ENTER, "Enlarge the terminal.")
            t.resize(24, 80, "Inventory: 1 hosts")
            t.send(DOWN, "> Add server")
            t.send(DOWN, "> Edit server")
            t.send(DOWN, "> Remove from inventory")
            t.send(ENTER, "Select server to remove", "lab-node")
            t.send(ENTER, "Remove lab-node from inventory?", "Cancel", "Confirm")
            t.send(ENTER, "> Remove from inventory")
            t.send(ENTER, "Select server to remove")
            t.send(ENTER, "Remove lab-node from inventory?")
            t.send(RIGHT, "Confirm")
            t.resize(8, 28, "Enlarge the terminal.")
            t.send(ENTER, "Enlarge the terminal.")
            t.resize(24, 80, "Remove lab-node from inventory?", "Cancel")
            t.send(ESC, "> Remove from inventory")
            t.exit()
        assert inventory.read_bytes() == original[inventory]
        print("PASS: undersized terminal, resize, default Cancel and Escape preserve inventory", flush=True)

        with Terminal(launcher, env, root, (24, 80)) as t:
            t.wait("Inventory: 1 hosts")
            t.send(RIGHT, "Select a playbook")
            t.send(RIGHT, "> Run daily report now")
            t.send(ENTER, "Review report execution", "APT metadata", "Cancel")
            t.send(ESC, "> Run daily report now")
            t.exit()
        history = work / ".sakura-automation/reports"
        assert not list(history.glob("*.json"))
        print("PASS: manual daily report review cancels without executing", flush=True)

        good = history / "20261214T060000-000000000001.json"
        broken = history / "20261214T070000-000000000002.json"
        private_json(good, {"title": "Acceptance report", "status": "OK",
                            "started": "2026-12-14T06:00:00+00:00",
                            "finished": "2026-12-14T06:00:01+00:00",
                            "runs": [], "delivery": {"status": "Nie wysłano"}})
        broken.write_text("{broken", encoding="utf-8")
        broken.chmod(0o600)
        before = {p: p.read_bytes() for p in (good, broken)}
        with Terminal(launcher, env, root, (24, 80)) as t:
            t.wait("Inventory: 1 hosts")
            t.send(RIGHT, "Select a playbook")
            t.send(RIGHT, "> Run daily report now")
            t.send(RIGHT, "Unreadable: 1", "Acceptance report")
            t.send(DOWN, "> Unreadable report:")
            t.send(ENTER, "Report unavailable", "The file has not been changed.")
            t.send(ESC, "> Unreadable report:")
            t.send(DOWN, "> 14.12.2026", "Acceptance report")
            t.send(ENTER, "Acceptance report", "Technical details")
            t.send(END, "> Back")
            t.send(ESC, "Saved reports: 2")
            t.exit()
        assert all(p.read_bytes() == value for p, value in before.items())
        print("PASS: damaged report isolated and valid history remains selectable", flush=True)

        # A broken local settings file must not trap the user in a tab.
        settings = work / ".sakura-automation/settings.json"
        settings.write_text("{broken", encoding="utf-8")
        settings.chmod(0o600)
        with Terminal(launcher, env, root, (24, 80)) as t:
            t.wait("Inventory: 1 hosts")
            t.send(RIGHT, "Select a playbook")
            t.send(RIGHT, "Configuration unavailable")
            t.send(ENTER, "Check local settings and Vault access")
            t.send(ESC, "> Configuration unavailable")
            t.send(RIGHT, "Acceptance report")
            t.send(RIGHT, "Configuration unavailable")
            t.send(LEFT, "Acceptance report")
            t.exit()
        assert settings.read_text() == "{broken"
        assert all(p.read_bytes() == value for p, value in original.items())
        assert not (home / ".config/systemd/user").exists()
        assert not (home / ".ssh").exists()
        print("PASS: configuration failure recovery; no systemd or SSH changes", flush=True)


if __name__ == "__main__":
    main()
