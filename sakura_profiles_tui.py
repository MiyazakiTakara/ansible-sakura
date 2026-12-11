"""Report profiles in the existing keyboard-driven console."""
import sakura_custom_profiles as custom
import sakura_report_profiles as profiles
import sakura_jobs as jobs


def choose_checks(ui, initial):
    selected = list(initial)
    library = sorted(profiles.ALLOWED)
    index = 0
    while True:
        labels = ["Save selection", "Cancel"] + [
            ("[x] " if name in selected else "[ ] ") + name for name in library]
        index = ui.menu("Report checks", labels, start=index,
                        hint=f"{len(selected)} selected. Enter toggles a check.")
        if index == 1:
            return None
        if index == 0:
            if selected:
                return selected
            ui.message("Report checks", "Select at least one check.")
            continue
        name = library[index - 2]
        if name in selected:
            selected.remove(name)
        else:
            selected.append(name)


def edit(ui, store, previous=None):
    ident = previous["id"] if previous else ui.input("Create profile", "ID (custom-name)", "custom-")
    title = ui.input("Report profile", "Title", previous["title"] if previous else "")
    checks = choose_checks(ui, previous["checks"] if previous else [])
    if checks is None:
        return
    with store.lock():
        custom.save(store, ident, title, checks, previous=previous)
    ui.message("Profile saved", ident + "\nNo job or timer was created.")


def plan_text(plan):
    lines = ["Target: " + plan["target"]]
    if plan["refreshes_apt_metadata"]:
        lines.append("Refreshes APT metadata; no package installation.")
    lines.extend(e["check"] + " | " + e["target"] + " | " + ", ".join(e["expected_hosts"])
                 for e in plan["entries"])
    lines.extend("Skipped: " + e["host"] + " | " + e["check"] + " | " + e["reason"]
                 for e in plan["skipped"])
    if plan["uncovered_hosts"]:
        lines.append("No applicable checks: " + ", ".join(plan["uncovered_hosts"]))
    return "\n".join(lines)


def profiles_ui(ui, store, show_report):
    while True:
        definitions = profiles.definitions(store)
        names = list(definitions)
        index = ui.menu("Report profiles", ["Create custom profile"] + names + ["Back"])
        if index == 0:
            edit(ui, store)
            continue
        if index == len(names) + 1:
            return
        name = names[index - 1]
        title, checks = definitions[name]
        actions = ["View checks", "Plan report", "Run report"]
        if set(checks) <= profiles.SCHEDULE_ALLOWED:
            actions.append("Create disabled schedule")
        previous = custom.load(store, name) if name not in profiles.PROFILES else None
        if previous:
            actions.extend(["Edit profile", "Delete profile"])
        actions.append("Back")
        action = actions[ui.menu(name, actions)]
        if action == "View checks":
            ui.message(title, "\n".join(checks) + "\n\n" +
                       ("Eligible for scheduling; scope and access must pass." if set(checks) <= profiles.SCHEDULE_ALLOWED
                        else "Manual only: includes checks not approved for unattended execution."))
        elif action in ("Plan report", "Run report"):
            groups, hosts = jobs.inventory_targets(store)
            targets = groups + hosts
            target = targets[ui.menu("Target", targets)]
            with store.lock():
                plan = profiles.plan(store, name, target)
            if action == "Plan report":
                ui.message("Report plan", plan_text(plan))
            elif ui.message("Review report plan", plan_text(plan), confirm="run"):
                notify = ui.menu("Delivery", ["Save locally", "Save and send email"]) == 1
                ui.busy("Running profile. Results will be saved locally.")
                show_report(ui, profiles.execute(store, name, target, notify=notify, confirmed_plan=plan))
        elif action == "Create disabled schedule":
            jobs.edit_job(ui, store, profile=name)
        elif action == "Edit profile":
            edit(ui, store, previous)
        elif action == "Delete profile" and ui.yes("Delete profile", name):
            with store.lock():
                custom.delete(store, name, previous)
            ui.message("Profile deleted", "Saved reports remain in history.")
        elif action == "Back":
            continue
