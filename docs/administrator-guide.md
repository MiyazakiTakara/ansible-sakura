# Sakura Ansible — Administrator guide (1.0 release candidate)

Status: candidate documentation. Final CI and operator acceptance must pass
before tagging a release. This guide takes precedence over historical README
implementation notes.

## Scope and trust boundary

Sakura is a Linux CLI and curses console, without a web panel, database or
agent. Install on one dedicated non-root Ansible account, one controller
working directory per Unix user. The supported production scope of this
release is Ubuntu. Other inventory entries and legacy Oracle Linux code
remain for compatibility; Oracle Linux acceptance is outside the 1.0 gate.
Use only trusted repository code, inventory, playbooks and configuration.
This is not a sandbox for Ansible or a multi-tenant privilege boundary.

Controller prerequisites: Python 3.12 (CI baseline; ansible-core 2.20 requires
Python 3.12+ on the controller), curses, Git, OpenSSH client, Ansible Vault,
ansible-core 2.20.1 (CI baseline), and a working user systemd instance for
schedules. Target Ubuntu hosts need SSH, a compatible Python interpreter
and authorized sudo access for privileged checks. Review the Ansible version
against the target interpreter before enrollment.

## Installation and access

As the dedicated non-root controller user:

```bash
git clone https://github.com/MiyazakiTakara/ansible-sakura.git ~/ansible-sakura
bash ~/ansible-sakura/install.sh ~/ansible-lab
export PATH="$HOME/.local/bin:$PATH"
sakura version
sakura help
sakura
```

Use a trusted, reviewed revision. The installer preserves existing inventory,
local playbook copies and Vault keys; it refuses foreign launchers. It does
not enable timers. Use a separate controller account for an isolated install;
do not install a second live controller into the same user systemd namespace.

Register hosts from **Servers**, or use `sakura server add --help` for a host
with provisioned key access. Compare the SSH host key fingerprint using a
trusted server console. Never accept an unexpected fingerprint just to make
a connection succeed. Use a separate automation SSH key, not an unencrypted
copy of an existing administrative private key. The dedicated key must be
owned by the controller user, a regular file with one hard link and mode 600.
Configure it in Settings > Automation and authorize only on intended hosts.
An administrator may enable linger for that dedicated account:

```bash
sudo loginctl enable-linger YOUR_CONTROLLER_USER
```

Enrollment can leave an authorized public key on the remote account if later
inventory saving fails. Review and remove obsolete authorization entries
manually on the appropriate hosts. Removing an inventory entry does not
revoke SSH access or delete Vault/host_vars. Never enable blanket NOPASSWD
merely to satisfy a test.

## Daily operation

Launch `sakura`. Left/right switches tabs, up/down or Tab selects a row,
Enter opens it and Escape cancels or exits. The top-level console requires
at least 32 columns and 10 rows; use a larger terminal for review screens.
Confirmations default to Cancel; review all lines before selecting Confirm.

```bash
sakura servers
sakura playbooks
sakura tasks
sakura status
sakura settings
sakura history --limit 10
sakura report --latest
sakura check --local
```

The check command reports PASS/WARN/FAIL/SKIP. For check, 0 means no warnings
or failures (skips are possible), 2 means warning and 1 means failure. Do not
treat every command's exit code as this same classification; inspect output.
A report WARNING is not automatically an execution failure. Old stored status
tokens remain compatible; the console displays English labels.

Run a reviewed report or inspect an explicit profile plan:

```bash
sakura run diagnostyka.yml --target example-host
sakura reports list
sakura reports plan health --target example-host
sakura reports run health --target example-host
```

CLI manual report commands do not send mail unless --mail is provided.
Scheduled and saved-task runs use configured SMTP. The update audit may
refresh APT metadata; no packages are installed by the reviewed reporting
schedules. Apply is never scheduled. Preview is not an Ansible sandbox;
inspect actual scope and effective variables. Use verified target backups
and a maintenance window, and review preflight diagnostics before protected
manual maintenance. There is no automatic rollback of target package changes.

## Schedules and collisions

Daily reporting defaults to 06:30 Europe/Warsaw; the configured time is
authoritative. The backup policy defaults to 02:30, not automatically enabled.
Custom schedules are initially disabled. For example, on a lab host:

```bash
sakura createtask --name "Lab OOM" --playbook oom-audyt.yml --target example-host --frequency daily --time 07:00
sakura enabletask "Lab OOM"
sakura status
sakura disabletask "Lab OOM"
```

Enabling reporting schedules runs real unattended diagnostics and may send
email. Activation revalidates the tested scope, settings and unit identity.
Disable before editing/deleting a custom job. A group target follows current
inventory membership. Disabling a timer does not cancel a service that has
already started, including one waiting for the execution lock.

Use the same controller's CLI/TUI for changes, rather than manual unit edits.
Sakura serializes lifecycle operations and uses a separate execution lock.
Scheduled daily, custom, backup and post-report housekeeping paths wait up
to 90 seconds to acquire the execution lock. Manual commands normally fail
immediately on contention. A wait timeout is a failed invocation, not a queued
job. No automatic replay of playbooks, durable queue or guarantee of each
scheduled report is provided. Space schedules apart according to actual run
duration, including SMTP and APT work. Do not remove lock files to force a run.

```bash
systemctl --user list-timers --all 'sakura-ansible-*'
systemctl --user status sakura-ansible-daily.timer --no-pager
journalctl --user -u sakura-ansible-daily.service -n 50 --no-pager
journalctl --user -u sakura-ansible-backup.service -n 50 --no-pager
```

Use the custom job ID from sakura tasks/status for its unit names. If a
service reports a lock timeout, check the other running services and report
history. After the lock is free, run the missed report explicitly if needed;
never blindly retry an uncertain maintenance or mail operation.

## Secrets, state and housekeeping

Keep the controller account and its home directory protected. Vault key:
`~/.config/sakura-inventory/vault.key` (600, containing directory 700).
Host Vault files: `host_vars/<host>/sakura-vault.yml` (600). JSON state under
`.sakura-automation/` is private (directory 700, files 600); run.lock and
lifecycle.lock are private regular files. Unsafe permissions, special files
and hard links are rejected. Do not fix a security rejection with recursive
chmod or deletion: first identify the exact path, owner, link count and
whether a process is using it. Preserve legitimate encrypted data.

```bash
sakura housekeeping status
sakura housekeeping migrate-smtp
sakura housekeeping status
```

Migration encrypts a legacy SMTP password without sending mail. TLS
certificate verification is required. Restrict SMTP recipients: reports can
include internal host names, service names, package versions and paths.
The controller owner/root can read keys and decrypt credentials. Do not
publish inventory, keys, decrypted Ansible variables, logs containing secrets,
or state directories in Git. Do not log ansible-inventory --list.

Report retention and safe pre-submission SMTP retry are opt-in. The retry
mechanism does not replay playbooks or automatically retry uncertain
submissions. Check status and preview pruning before applying it.

## Backups and recovery

```bash
sakura backup
sakura backup list
sakura backup verify
sakura backup status
sakura restore
```

A snapshot includes managed controller data and unit files, not private SSH
keys or the Vault key. The snapshot is local, with hashes and private
permissions, not fully encrypted and not an off-site disaster recovery
solution. Keep separate secured copies of controller keys, the relevant
repository revision and target system backups. A controller backup does not
back up target systems. Configure external machine/storage backup separately.

Enable or change backup scheduling only when explicitly intended. The
following is an example for a disabled schedule, not an upgrade requirement:

```bash
sakura backup schedule set --time 02:30
sakura backup schedule enable --confirm ENABLE
sakura backup status
```

Default retention is 30 days, keep at least seven, automatic pruning off.
`sakura backup prune` previews; applying requires `--confirm PRUNE`.
A corrupt snapshot blocks pruning. Never assume a manifest listing is a
successful verification; use backup verify.

To recover, choose an unused directory, confirm the verified snapshot ID,
and use the matching code revision and separately protected keys:

```bash
sakura restore BACKUP_ID
sakura restore BACKUP_ID --destination "$HOME/sakura-recovery-test" --confirm RESTORE
```

This creates isolated data, not a live replacement. It does not activate
recovered timers or overwrite the current controller. Review ownership,
configuration, key availability and code revision before a controlled
migration. Do not automatically start a recovered controller under the same
systemd account. Delete a recovery test directory only after independently
confirming its path and that it is no longer needed.

## Guarded update and failure handling

```bash
sakura-update
sakura version
sakura status
sakura backup status
sakura backup verify
```

Do not replace guarded update with git pull on an active controller.
The command requires clean main and a fast-forward, pauses managed timers,
verifies a pre-update snapshot, advances code and verifies restoration of
prior active/enabled states. The stricter update guard is used once installed;
an upgrade from an older revision necessarily runs that older updater.
No new timer is created by a code update. A running job or foreign/modified
systemd unit blocks the guarded operation. If restoration fails after Git
advanced, the command returns an error identifying affected units; it does
not automatically roll back the code. Review revision, verified backup and
timer states before retrying. Do not overwrite or enable unknown units.

## Final operator acceptance (existing controller)

After the final PR merges and CI passes, record the old revision, current
schedule IDs/times and enabled/active states. Check for running jobs; choose
a maintenance interval for the update. Run:

```bash
sakura version
sakura status
sakura backup status
sakura backup verify
sakura-update
sakura version
sakura help
sakura status
sakura backup status
sakura backup verify
sakura history --limit 5
systemctl --user list-timers --all 'sakura-ansible-*'
```

Compare timer states and times with the pre-update baseline. In the console,
review all five tabs and history; use Escape to cancel a confirmation.
Run one diagnostic against an approved lab host and inspect its saved report.
Use a deliberately approved lab schedule for activation/disable verification;
do not disable production timers or induce systemd failures just to test
rollback. Verify a backup and isolated restore with matching revision.
Observe the next real scheduled report and backup service results. Record
operator evidence, including any warnings or failed/omitted checks. CI
success and a successful update alone do not constitute release acceptance.

See [RC-05 acceptance](rc05-acceptance.md) and
[RC-06 security review](rc06-security-review.md) for gates and remaining limits.
