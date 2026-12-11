"""Read-only Bash completion from the CLI parser and local inventory."""
import argparse
import re

BASH = r'''
_sakura_complete() {
    local line
    COMPREPLY=()
    while IFS= read -r line; do
        COMPREPLY+=("$line")
    done < <(sakura __complete "$COMP_CWORD" "${COMP_WORDS[@]}" 2>/dev/null)
}
complete -F _sakura_complete sakura
'''.strip()


def subparsers(parser):
    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


def options(parser):
    return {flag: action for action in parser._actions for flag in action.option_strings}


def candidates(root, api, parser, words, index):
    import sakura_jobs as jobs
    import sakura_parameters as params

    if index < 1 or index > len(words) or len(words) > 128:
        return []
    prefix = words[index] if index < len(words) else ""
    tokens = words[1:index]
    path = []
    remaining = list(tokens)
    while remaining and remaining[0] in subparsers(parser):
        token = remaining.pop(0)
        path.append(token)
        parser = subparsers(parser)[token]

    def inventory():
        if api is None:
            return [], []
        _, sections, hosts = api.load()
        groupnames = {s.split(":")[0] for s in sections}
        groupnames.update({"all", "ungrouped"})
        return sorted(set(hosts) - groupnames), sorted(groupnames - set(hosts))

    def playbooks(scheduled=False):
        return [name for name, kind in jobs.playbook_choices() if not scheduled or kind]

    def task_ids():
        from pathlib import Path
        directory = Path(root) / ".sakura-automation" / "jobs"
        if directory.is_symlink() or not directory.is_dir():
            return []
        return [p.stem for p in directory.glob("*.json")
                if p.is_file() and not p.is_symlink() and re.fullmatch(jobs.IDENT, p.stem)]

    flags = options(parser)
    if remaining and remaining[-1] in flags:
        action = flags[remaining[-1]]
        if action.choices:
            return list(action.choices)
        last = remaining[-1]
        if last in ("--target", "--limit") and action.dest == "target":
            hosts, groups = inventory()
            return hosts + groups
        if last == "--profile":
            from sakura_report_profiles import PROFILES
            from sakura_custom_profiles import local_ids
            return list(PROFILES) + local_ids(root)
        if last == "--playbook":
            return playbooks(path[:1] in (["createtask"], ["edittask"]))
        if action.nargs != 0:
            return []
    if prefix.startswith("-"):
        return [flag for flag in flags if flag not in remaining]
    if subparsers(parser) and not remaining:
        return list(subparsers(parser))
    positionals = []
    i = 0
    while i < len(remaining):
        token = remaining[i]
        if token in flags:
            action = flags[token]
            if action.nargs == 0:
                i += 1
            elif action.nargs in ("+", "*"):
                i += 1
                while i < len(remaining) and not remaining[i].startswith("-"):
                    i += 1
            else:
                i += 2
        else:
            positionals.append(token)
            i += 1
    count = len(positionals)
    if path == ["completion"] and count == 0:
        return ["bash"]
    if path == ["run"] and count == 0:
        return playbooks()
    if len(path) == 2 and path[0] == "reports" and path[1] in ("plan", "run", "show", "edit", "delete") and count == 0:
        from sakura_report_profiles import PROFILES
        from sakura_custom_profiles import local_ids
        return ([] if path[1] in ("edit", "delete") else list(PROFILES)) + local_ids(root)
    if path[:1] in (["runtask"], ["edittask"], ["enabletask"], ["disabletask"], ["deletetask"]) and count == 0:
        return task_ids()
    if path[:1] == ["server"] and len(path) == 2 and path[1] != "add" and count == 0:
        return inventory()[0]
    if path[:1] == ["config"] and len(path) == 2:
        if path[1] in ("show", "set", "set-many", "reset") and count == 0:
            return inventory()[0]
        if path[1] in ("set", "reset") and count == 1:
            return list(params.FIELDS)
    return []


def complete(root, api, parser, argv):
    try:
        index = int(argv[0])
        words = argv[1:]
        values = candidates(root, api, parser, words, index)
        prefix = words[index] if index < len(words) else ""
        for value in sorted(set(values)):
            if (isinstance(value, str) and len(value) <= 128 and
                    re.fullmatch(r"[A-Za-z0-9_.-]+", value) and value.startswith(prefix)):
                print(value)
    except (ValueError, TypeError, IndexError, KeyError, OSError):
        return 0
    return 0
