"""Backup actions in the existing keyboard-driven Settings menu."""
import sakura_backup as backup


def backup_ui(ui, store):
    action = ui.menu("Controller backups", ["Create backup", "Verify backup", "Recover into new directory", "Back"])
    if action == 3:
        return
    if action == 0:
        ui.busy("Creating and verifying controller backup...")
        ui.message("Backup created", backup.summary(backup.create(store)))
        return
    names = backup.ids(store)
    if not names:
        ui.message("Controller backups", "No backups yet. Choose Create backup first.")
        return
    ident = names[ui.menu("Choose backup", names)]
    ui.busy("Verifying backup...")
    m = backup.verify(store, ident)
    if action == 1:
        ui.message("Backup verified", backup.summary(m))
        return
    ui.message("Recovery preview", backup.summary(m) +
               "\nRecovery creates a new directory. Live data and timers stay unchanged.")
    dest = ui.input("Recovery destination", "New absolute directory")
    if not ui.yes("Recover", "Recover into " + dest + "?"):
        return
    ui.busy("Recovering and validating data...")
    path = backup.restore(store, ident, dest)
    ui.message("Recovered data", str(path) + "\nNo timer started. Review before switching controllers.")
