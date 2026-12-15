"""``sakura-reports``: manage the viewer's local accounts (issue #41, stage 4).

    sakura-reports [--config PATH] user add NAME
    sakura-reports [--config PATH] user list
    sakura-reports [--config PATH] user passwd NAME
    sakura-reports [--config PATH] user disable NAME
    sakura-reports [--config PATH] user enable NAME
    sakura-reports [--config PATH] user delete NAME [--yes]
    sakura-reports [--config PATH] user audit [--limit 50]

Run it as the viewer's service account (for example ``sudo -u sakura-reports
sakura-reports user list``); it refuses to run as root. Passwords are asked
for twice on the terminal, without echo. They are never accepted as
arguments, from standard input or from the environment, and an argument
that looks like one is refused without being repeated.

Refused and cancelled attempts are written to the audit log too, with a
fixed reason and never a password. ``user audit`` only reads the log: it
opens the database read-only.

Exit status: 0 done, 1 refused (no such account, account exists, passwords
differ, password rejected, cancelled), 2 usage, configuration or storage
problem.
"""
import argparse
import getpass
import os
import pwd
import re
import sqlite3
import sys
import warnings

from . import accounts as acc
from .config import ConfigError, load

PROG = "sakura-reports"
ACCOUNT_NAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
# Anything that could be a password given as an option. Checked before parsing,
# so argparse never echoes it back in an error message.
PASSWORD_OPTION = re.compile(r"-{1,2}(p|pw|pass|passwd|password|secret|credential)s?(=.*)?", re.IGNORECASE)


class Refused(Exception):
    """Exit 1 with this message."""


class Usage(Exception):
    """Exit 2 with this message."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # never repeat the arguments: one of them may be a password
        raise Usage(f"invalid command line; see '{PROG} --help'. Passwords are never given as arguments")


def _parser():
    parser = _Parser(prog=PROG, description="Manage Sakura Reports local accounts. Every account can read "
                                            "published reports and nothing else.")
    parser.add_argument("--config", help="viewer configuration (default /etc/sakura-reports/config.toml)")
    groups = parser.add_subparsers(dest="group", required=True, parser_class=_Parser)
    user = groups.add_parser("user", help="local accounts")
    commands = user.add_subparsers(dest="command", required=True, parser_class=_Parser)
    for name, text in (("add", "add an account; asks for its password"),
                       ("passwd", "set a new password; ends the account's sessions"),
                       ("disable", "block sign-in and end the account's sessions"),
                       ("enable", "allow sign-in again"),
                       ("delete", "delete the account and end its sessions")):
        command = commands.add_parser(name, help=text)
        command.add_argument("name", help="account name: lower-case letters, digits, '.', '_' or '-'")
        if name == "delete":
            command.add_argument("--yes", action="store_true", help="do not ask to type the name again")
    commands.add_parser("list", help="list accounts and their state")
    audit = commands.add_parser("audit", help="show the newest audit entries (read-only)")
    audit.add_argument("--limit", type=_limit, default=50, help="how many entries, 1 to 1000 (default 50)")
    return parser


def _limit(text):
    if not re.fullmatch(r"[0-9]{1,4}", text) or not 1 <= int(text) <= 1000:
        raise argparse.ArgumentTypeError("1 to 1000")
    return int(text)


def actor():
    """Who ran the command, for the audit log: the account, and the sudo caller when there is one."""
    name = pwd.getpwuid(os.geteuid()).pw_name
    caller = os.environ.get("SUDO_USER", "")
    if caller and ACCOUNT_NAME.fullmatch(caller) and caller != name:
        return f"{name} (sudo by {caller})"
    return name


def terminal_password(prompt):
    """Read one line from the terminal without echo. Refuses when there is no terminal."""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        raise Usage("a terminal is required to type the password; it is never read from a pipe or file") from None
    os.close(fd)
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)  # never fall back to an echoing read
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise Usage("the terminal cannot hide the password; nothing changed") from None


def terminal_line(prompt):
    try:
        with open("/dev/tty", "r+", encoding="utf-8") as tty:
            tty.write(prompt)
            tty.flush()
            return tty.readline().rstrip("\n")
    except OSError:
        raise Usage("a terminal is required to confirm; use --yes to skip the question") from None


class Cancelled(Exception):
    """Exit 1: the operator stopped at a prompt. ``reason`` is the fixed audit reason."""

    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


class Rejected(Refused):
    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def prompted(store, who, command, name, ask):
    """Run ``ask``; audit a refusal or cancellation at the prompt before passing it on."""
    try:
        return ask()
    except (KeyboardInterrupt, EOFError):
        store.record(who, command, name, "cancelled", "cancelled at the prompt")
        raise Cancelled("cancelled; nothing changed", "cancelled") from None
    except Rejected as error:
        store.record(who, command, name, "refused", error.reason)
        raise
    except Usage:
        store.record(who, command, name, "refused", "no terminal")
        raise


def new_password(read_password, username):
    first = read_password(f"New password for {username}: ")
    problem = acc.password_problem(username, first)
    if problem:
        raise Rejected(problem + "; nothing changed", "password rejected")
    if read_password("Type it again: ") != first:
        raise Rejected("the passwords differ; nothing changed", "passwords differ")
    return first


def show_audit(store, limit, out):
    rows = store.audit_entries(limit)
    if not rows:
        print("No audit entries.", file=out)
        return
    header = ("Time (UTC)", "Run by", "Action", "Account", "Outcome", "Reason")
    widths = [max(len(header[i]), *(len(str(r[i])) for r in rows)) for i in range(5)]
    print("  ".join(h.ljust(w) for h, w in zip(header, widths)) + "  " + header[5], file=out)
    for row in rows:
        print("  ".join(str(v).ljust(w) for v, w in zip(row, widths)) + "  " + row[5], file=out)


def run(args, read_password, read_line, out):
    config = load(args.config)
    who = actor()
    command = args.command
    if command == "audit":
        with acc.AccountStore.open(config.data_dir, read_only=True) as store:
            show_audit(store, args.limit, out)
        return
    with acc.AccountStore.open(config.data_dir, create=command == "add") as store:
        if command == "list":
            rows = store.accounts()
            if not rows:
                print(f"No accounts. Add one with: {PROG} user add NAME", file=out)
                return
            width = max(len("Account"), *(len(a.username) for a in rows))
            print(f"{'Account':<{width}}  {'State':<8}  {'Created (UTC)':<25}  Password changed (UTC)", file=out)
            for a in rows:
                state = "disabled" if a.disabled else "enabled"
                print(f"{a.username:<{width}}  {state:<8}  {a.created_at:<25}  {a.password_changed_at}", file=out)
            return
        name = args.name
        if not acc.valid_username(name):
            store._refuse(who, command, name, "invalid account name",
                          "invalid account name: use 1 to 64 lower-case letters, digits, '.', '_' or '-', "
                          "starting with a letter")
        if command == "add":
            if store.account(name) is not None:
                store._refuse(who, "add", name, "account exists")
            store.add(who, name, prompted(store, who, "add", name, lambda: new_password(read_password, name)))
            print(f"Added {name}. It can read published reports once sign-in is available.", file=out)
        elif command == "passwd":
            if store.account(name) is None:
                store._refuse(who, "passwd", name, "no such account")
            store.passwd(who, name, prompted(store, who, "passwd", name,
                                             lambda: new_password(read_password, name)))
            print(f"Password changed for {name}. Its sessions have ended.", file=out)
        elif command == "disable":
            store.disable(who, name)
            print(f"Disabled {name}. Its sessions have ended.", file=out)
        elif command == "enable":
            store.enable(who, name)
            print(f"Enabled {name}.", file=out)
        elif command == "delete":
            if store.account(name) is None:
                store._refuse(who, "delete", name, "no such account")
            if not args.yes:
                typed = prompted(store, who, "delete", name,
                                 lambda: read_line(f"Type the account name to delete it ({name}): "))
                if typed != name:
                    store.record(who, "delete", name, "cancelled", "confirmation did not match")
                    raise Refused("the name did not match; nothing changed")
            store.delete(who, name)
            print(f"Deleted {name}. Its sessions have ended.", file=out)


def _audit_refusal(argv, reason):
    """Best effort: record a command refused before parsing, when the store can be opened."""
    config = None
    for i, arg in enumerate(argv):
        if arg == "--config" and i + 1 < len(argv):
            config = argv[i + 1]
        elif arg.startswith("--config="):
            config = arg.split("=", 1)[1]
    try:
        with acc.AccountStore.open(load(config).data_dir) as store:
            store.record(actor(), "command", None, "refused", reason)
    except Exception:  # noqa: BLE001 - the refusal stands either way
        pass


def main(argv=None, read_password=terminal_password, read_line=terminal_line, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if any(PASSWORD_OPTION.fullmatch(a) for a in argv):
            _audit_refusal(argv, "password given as an argument")
            raise Usage("passwords are never accepted as arguments; you will be asked for one on the terminal")
        args = _parser().parse_args(argv)
        run(args, read_password, read_line, out)
        return 0
    except SystemExit as exit_:  # --help
        return exit_.code if isinstance(exit_.code, int) else 2
    except (Refused, Cancelled, acc.AccountError) as error:
        print(f"{PROG}: {error}", file=err)
        return 1
    except (KeyboardInterrupt, EOFError):
        print(f"{PROG}: cancelled; nothing changed", file=err)
        return 1
    except (Usage, ConfigError, acc.UnsafeStorage) as error:
        print(f"{PROG}: {error}", file=err)
        return 2
    except sqlite3.Error as error:
        print(f"{PROG}: the account database cannot be used ({type(error).__name__}); nothing changed", file=err)
        return 2
    except Exception as error:  # noqa: BLE001 - its text could hold input; only the type is shown
        print(f"{PROG}: unexpected {type(error).__name__}; nothing changed", file=err)
        return 2


if __name__ == "__main__":
    sys.exit(main())
