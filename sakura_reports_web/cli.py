"""``sakura-reports``: manage the viewer's local accounts (issue #41, stage 4).

    sakura-reports [--config PATH] user add NAME
    sakura-reports [--config PATH] user list
    sakura-reports [--config PATH] user passwd NAME
    sakura-reports [--config PATH] user disable NAME
    sakura-reports [--config PATH] user enable NAME
    sakura-reports [--config PATH] user delete NAME [--yes]

Run it as the viewer's service account (for example ``sudo -u sakura-reports
sakura-reports user list``); it refuses to run as root. Passwords are asked
for twice on the terminal, without echo. They are never accepted as
arguments, from standard input or from the environment, and an argument
that looks like one is refused without being repeated.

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
    return parser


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


def new_password(read_password, username):
    first = read_password(f"New password for {username}: ")
    problem = acc.password_problem(username, first)
    if problem:
        raise Refused(problem + "; nothing changed")
    if read_password("Type it again: ") != first:
        raise Refused("the passwords differ; nothing changed")
    return first


def run(args, read_password, read_line, out):
    config = load(args.config)
    who = actor()
    command = args.command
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
            store.add(who, name, new_password(read_password, name))
            print(f"Added {name}. It can read published reports once sign-in is available.", file=out)
        elif command == "passwd":
            if store.account(name) is None:
                store._refuse(who, "passwd", name, "no such account")
            store.passwd(who, name, new_password(read_password, name))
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
            if not args.yes and read_line(f"Type the account name to delete it ({name}): ") != name:
                raise Refused("the name did not match; nothing changed")
            store.delete(who, name)
            print(f"Deleted {name}. Its sessions have ended.", file=out)


def main(argv=None, read_password=terminal_password, read_line=terminal_line, out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if any(PASSWORD_OPTION.fullmatch(a) for a in argv):
            raise Usage("passwords are never accepted as arguments; you will be asked for one on the terminal")
        args = _parser().parse_args(argv)
        run(args, read_password, read_line, out)
        return 0
    except SystemExit as exit_:  # --help
        return exit_.code if isinstance(exit_.code, int) else 2
    except (Refused, acc.AccountError) as error:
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
