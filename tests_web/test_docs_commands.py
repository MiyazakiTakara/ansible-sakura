"""Stage 12: every command the Sakura Reports documentation shows is one the real parsers accept.

Commands are taken from fenced shell blocks and from inline code spans that start with
``sakura-reports`` or ``sakura``, with or without ``sudo``. Each one is parsed by the parser
that would run it: the operations command (``admin.py``), the accounts CLI (``cli.py``) or the
controller CLI (``sakura_cli.py``, which also owns ``sakura publication``). Nothing is run.
"""

import argparse
import contextlib
import io
import re
import shlex
import unittest
from pathlib import Path

import sakura_cli
from sakura_reports_web import admin, cli

REPO = Path(__file__).resolve().parents[1]
DOCUMENTS = [
    "docs/SAKURA-REPORTS-OPERATIONS.md",
    "docs/SAKURA-REPORTS-DEPLOYMENT.md",
    "docs/SAKURA-REPORTS-PRODUCTION-RUNBOOK.md",
    "docs/SAKURA-REPORTS-ROLLBACK.md",
    "docs/SAKURA-REPORTS-1.1-RELEASE-NOTES.md",
    "docs/SAKURA-REPORTS-MANUAL-ACCEPTANCE.md",
    "docs/SAKURA-REPORTS-1.1-ACCEPTANCE.md",
    "docs/SAKURA-REPORTS-1.1-READINESS.md",
    "docs/keycloak-setup.md",
    "sakura_reports_web/README.md",
]
COMMAND = re.compile(r"^(?:sudo\s+)?(?:\S*/)?(sakura-reports|sakura)\s+(.*)$")
INLINE = re.compile(r"`((?:sudo )?(?:sakura-reports|sakura) [^`]+)`")
FENCE = re.compile(r"^```(\w*)\s*$")


def commands(text):
    """(line number, command) for every documented command, continuation lines joined."""
    found, block, pending = [], None, None
    for number, line in enumerate(text.splitlines(), 1):
        fence = FENCE.match(line.strip())
        if fence:
            block = None if block is not None else fence.group(1)
            continue
        if block in ("bash", "sh", "shell", "console", ""):
            stripped = line.strip()
            if pending is not None:
                pending[1] += " " + stripped.rstrip("\\").strip()
                if not stripped.endswith("\\"):
                    found.append((*pending, False))
                    pending = None
                continue
            stripped = re.sub(r"^(\$|#)\s+", "", stripped)
            if COMMAND.match(stripped):
                entry = [number, stripped.rstrip("\\").strip()]
                if stripped.endswith("\\"):
                    pending = entry
                else:
                    found.append((*entry, False))
        elif block is None:
            for span in INLINE.findall(line):
                if not re.search(r"[|\[\]…]|\.\.\.|<", span):  # a usage summary, not a command
                    found.append((number, span, True))
    return found


def argv_of(command):
    words = shlex.split(command, comments=True)
    if words and words[0] == "sudo":
        words = words[1:]
    return Path(words[0]).name, words[1:]


def accepted(program, argv):
    """None when the parser that would run it accepts it, else what it said."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            if program == "sakura-reports" and argv[:1] == ["user"]:
                cli._parser().parse_args(argv)
            elif program == "sakura-reports" and argv[:1] == ["publication"]:
                sakura_cli.parser().parse_args(argv)
            elif program == "sakura-reports":
                admin.parser().parse_args(argv)
            else:
                sakura_cli.parser().parse_args(argv)
    except cli.Usage as error:
        return str(error)
    except SystemExit as exit_:
        if exit_.code:
            return err.getvalue().strip().splitlines()[-1] if err.getvalue().strip() else f"exit {exit_.code}"
    return None


def problem(program, argv, inline):
    """What is wrong with a documented command. Prose may name a command without its arguments
    (`sakura-reports user add`), so an inline span may leave required arguments out; nothing else."""
    said = accepted(program, argv)
    if said and inline and ("required" in said or names_a_command(program, argv)):
        return None
    return said


def parser_for(program, argv):
    if program == "sakura-reports" and argv[:1] == ["user"]:
        return cli._parser()  # noqa: SLF001
    return admin.parser() if program == "sakura-reports" and argv[:1] != ["publication"] else sakura_cli.parser()


def names_a_command(program, argv):
    """True when every word is a sub-command of the one before: prose naming a command or a group."""
    parser = parser_for(program, argv)
    for word in argv:
        choices = [a.choices for a in parser._actions  # noqa: SLF001
                   if isinstance(a, argparse._SubParsersAction)]  # noqa: SLF001
        if not choices or word not in choices[0]:
            return False
        parser = choices[0][word]
    return True


def top_level(program):
    """The first words each program accepts, to tell a command from a name such as a Keycloak mapper."""
    parser = admin.parser() if program == "sakura-reports" else sakura_cli.parser()
    words = set()
    for action in parser._actions:  # noqa: SLF001 - argparse has no public way to list sub-commands
        if action.choices and not action.option_strings:
            words |= set(action.choices)
    return words


class DocumentedCommandsTests(unittest.TestCase):
    def test_every_documented_command_parses(self):
        seen = 0
        for name in DOCUMENTS:
            path = REPO / name
            if not path.exists():
                continue
            for number, command, inline in commands(path.read_text(encoding="utf-8")):
                program, argv = argv_of(command)
                if inline and argv[:1] and argv[0] not in top_level(program):
                    continue  # a name in prose, such as the "sakura-reports roles in ID token" mapper
                with self.subTest(f"{name}:{number}: {command}"):
                    self.assertIsNone(problem(program, argv, inline))
                seen += 1
        self.assertGreater(seen, 30, "the extractor found too few commands; is it still reading the documents?")

    def test_the_extractor(self):
        text = "\n".join([
            "Run `sudo sakura-reports status` or `sakura publication status|retry`.",
            "```bash",
            "sudo sakura_reports_web/sakura-reports install \\",
            "    --controller-user \"$USER\" \\",
            "    --domain reports.example.org   # a comment",
            "sakura-reports logs --lines 50",
            "echo not a command",
            "```",
        ])
        self.assertEqual(commands(text), [
            (1, "sudo sakura-reports status", True),
            (3, 'sudo sakura_reports_web/sakura-reports install --controller-user "$USER" '
                "--domain reports.example.org   # a comment", False),
            (6, "sakura-reports logs --lines 50", False),
        ])
        self.assertIsNotNone(accepted("sakura-reports", ["no-such-command"]))
        self.assertIsNotNone(accepted("sakura-reports", ["user", "add"]))
        self.assertIsNone(problem("sakura-reports", ["user", "add"], inline=True))
        self.assertIsNotNone(problem("sakura-reports", ["user", "add"], inline=False))
        self.assertIsNotNone(problem("sakura-reports", ["user", "frobnicate", "x"], inline=True))
        self.assertIsNotNone(accepted("sakura", ["publication", "frobnicate"]))
        self.assertIsNone(accepted("sakura-reports", ["restore", "ID", "--confirm", "RESTORE"]))


if __name__ == "__main__":
    unittest.main()
