# Sakura Reports: installation and operations (issue #41, stage 11)

Sakura Reports is the read-only web viewer for reports that Sakura Ansible
saves. This guide installs it on the same server as Sakura Ansible, keeps it
apart from the controller, and covers daily operation, backup and restore,
retention, updates, disabling and removal.

Nothing here changes Sakura Ansible's playbooks, schedules or e-mail. The
viewer is optional: with it stopped, disabled or removed, reports are still
saved and e-mail is still sent, without the "View full report" link when the
link is off or a report is not published. `stop` only stops the service;
`disable` and `uninstall` also turn publication and the e-mail link off.

## What runs where

| Part | Runs as | Can read | Can write |
|---|---|---|---|
| Sakura Ansible (controller) | its own account, for example `ops` | its working directory, Vault, SSH keys, SMTP settings | reports, the publication directory |
| Viewer service `sakura-reports.service` | system account `sakura-reports` (no login shell, no other groups) | its release, `/etc/sakura-reports/config.toml`, the publication directory (group `sakura-reports`, mode 2750) | `/var/lib/sakura-reports` (accounts database) only |
| `sudo sakura-reports ...` | root | everything it manages | `/etc/sakura-reports`, `/opt/sakura-reports`, `/var/lib/sakura-reports`, `/var/backups/sakura-reports`, the unit and the command |

The controller writes published copies (`sakura_report_publish`); the viewer
only reads them. The unit hides the controller's home, working directory,
repository, the viewer's backups and the backup key from the service
(`InaccessiblePaths=`), and `sakura-reports check` proves that the service
account cannot read them. The service has no SSH, Vault or SMTP material and
needs none.

The service listens on `127.0.0.1` only (default port 8470). With local
sign-in only, the unit also blocks every outbound connection
(`IPAddressDeny=any`, `IPAddressAllow=localhost`); with Keycloak sign-in it
may reach the identity provider. Other hardening: `NoNewPrivileges`, an empty
capability set, `ProtectSystem=strict`, `ProtectHome`, private `/tmp` and
devices, kernel, clock, hostname and control-group protection,
`ProtectProc=invisible`, `RestrictNamespaces`, `RestrictSUIDSGID`, a
`@system-service` system-call filter without `@privileged` and `@resources`,
`MemoryDenyWriteExecute`, `MemoryMax=768M` and `TasksMax=128`. `systemd-analyze security
sakura-reports.service` rates the unit 1.1 in the lab ("OK").

The unit has no dependency on any Sakura Ansible unit, in either direction. A
viewer crash restarts the viewer (after 5 s), never anything else; a refusal
to start (exit status 2: configuration or storage) is not retried in a loop.

## Requirements

- Linux with systemd, Python 3.12 or newer, `python3-venv`, `git`, `ss`
  (iproute2) and `runuser` (util-linux).
- Sakura Ansible installed with `install.sh`; its repository is the source of
  every viewer release.
- Access to PyPI while installing or updating (the hash-pinned
  `sakura_reports_web/requirements.lock`). The release itself is a copy of
  the reviewed repository revision, made with `git archive`.
- An HTTPS reverse proxy on this or another host, and a DNS name for the
  viewer. No address is built in: install asks for `--domain`.

## Install

Review the repository revision first: the first install runs its code as root.

```bash
cd ~/ansible-sakura                                   # the controller's repository
git log -1 --oneline                                  # the reviewed revision
sudo sakura_reports_web/sakura-reports install \
    --controller-user "$USER" \
    --controller-root "$HOME/ansible-lab" \
    --domain reports.example.org \
    --email-link                                      # optional: adds the link to e-mail
sudo sakura-reports check
sudo sakura-reports user add alice
```

Options: `--port` (default 8470), `--publication-dir` (default
`/var/lib/sakura-reports-publication`, outside the controller's home and
repository), `--auth local|oidc|local,oidc` with `--oidc-issuer`,
`--oidc-client-id`, `--oidc-role` and `--oidc-secret-file` (copied to
`/etc/sakura-reports/oidc-client-secret`, owned by the service account, mode
0400, never echoed). Keycloak configuration is unchanged by install; create
the client and role as described in `sakura_reports_web/README.md`.

Install:

1. creates the system group and account `sakura-reports`;
2. creates the publication directory (controller:sakura-reports 2750; parents
   owned by root);
3. writes `/etc/sakura-reports/config.toml` once (later installs keep your
   edits) and a backup key `backup.key` (root, 0600);
4. copies the viewer and its six reporting modules from the repository's
   `HEAD` into `/opt/sakura-reports/releases/`, builds a virtual environment
   from the lock in `/opt/sakura-reports/venvs/<lock hash>/` and checks that
   the viewer would start with this configuration;
5. writes the unit, `/usr/local/bin/sakura-reports` and an Nginx example,
   enables and starts the service and waits for `/healthz` on loopback;
6. only then turns publication on for the controller with
   `sakura publication enable`, run as the controller account (and
   `sakura publication link on https://DOMAIN` with `--email-link`), and
   records the settings in `install.json`.

If any step fails, install undoes what this run changed: files are put back
as they were, a new release, virtual environment, directory, account or
group is removed, the service runs as before (or not at all on a first
install), and publication and the link stay as they were.

Install is idempotent. Run again with the same options, it keeps the
configuration, release and running process, and repairs owners, modes, the
unit and the command. With different options it stops and says which
setting differs; change settings by editing `config.toml` and running
`sudo sakura-reports restart`, or by uninstalling and installing again.

## HTTPS reverse proxy

Install writes `/etc/sakura-reports/nginx-sakura-reports.conf.example` for
the chosen domain. It is not enabled. To use it on this host:

```bash
sudo cp /etc/sakura-reports/nginx-sakura-reports.conf.example /etc/nginx/sites-available/sakura-reports.conf
sudoedit /etc/nginx/sites-available/sakura-reports.conf   # certificate and key paths
sudo ln -s ../sites-available/sakura-reports.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

An external reverse proxy (another host, a load balancer) never connects to
the viewer directly: the viewer refuses any listen address but loopback. Run
the Nginx example on this host as well and let the external proxy forward to
it over HTTPS:

- the external proxy terminates HTTPS for the configured domain, sends
  `Host: <domain>`, replaces (never appends to) `X-Forwarded-For` with the
  client address, sets `X-Forwarded-Proto: https`, and does not cache;
- it connects to this host's Nginx on port 443 and verifies its certificate;
- the local Nginx believes the external proxy for the client address, so the
  viewer's sign-in throttling and audit log see real clients. Add to the
  `server` block for port 443, with the proxy's own address:

  ```nginx
  set_real_ip_from 192.0.2.10;          # the external proxy, one line per address
  real_ip_header X-Forwarded-For;
  real_ip_recursive off;
  ```

  `$remote_addr` then is the client, and the example's
  `proxy_set_header X-Forwarded-For $remote_addr;` passes it on;
- allow port 443 from the external proxy only in the firewall.

The viewer itself sends HSTS, a strict Content Security Policy and
`no-store`. `/healthz` answers `ok` without signing in.

## Commands

As root (`sudo`):

| Command | What it does |
|---|---|
| `install ...` | Install or repair (see above). |
| `status` | Domain, service state, release and previous release, controller, publication directory, sign-in methods, number of backups, health. |
| `check` | PASS/FAIL for files, owners and modes, the unit and command, the service account's lack of access to controller files, the configuration, health and loopback-only listening. Exit 1 on any FAIL. |
| `start`, `stop`, `restart` | The service. `stop` does nothing else. `start` also enables it at boot and, once healthy, turns publication (and the link, if installed with `--email-link`) back on. |
| `logs [--lines N] [--since TIME]` | The service journal. |
| `update [--revision REV] [--force]` | Guarded update (below). |
| `rollback [--with-backup ID]` | Switch to the previous release; run it again to switch back. `--with-backup` is needed when the database schema is newer than the previous release supports (below). |
| `backup [create]`, `backup list`, `backup verify [ID]` | Viewer backups (below). |
| `restore ID --confirm RESTORE` | Restore a viewer backup. |
| `disable` | Stop the service, disable it at boot, and turn publication and the e-mail link off for the controller. Nothing is deleted. `start` (or `install`) turns them on again. |
| `email-link status\|on\|off` | The "View full report" link in e-mail alone. `off` removes it and records the choice in `install.json`, so `start` and `install` keep it off; publication and the viewer stay. `on` needs a healthy viewer. `status` exits 1 when the controller disagrees with `install.json`. |
| `uninstall --confirm UNINSTALL [--purge] [--no-backup]` | Remove the viewer (below). |

Run by root as another account (`runuser`), so each touches only what that
account owns:

| Command | Runs as | What it does |
|---|---|---|
| `user add NAME`, `user list`, `user passwd NAME`, `user disable/enable/delete NAME`, `user audit` | `sakura-reports` | Local sign-in accounts (stage 4, unchanged). Passwords are read from the terminal, at least 8 characters. |
| `publication status` | controller | Stored and published reports compared: current, older rules, missing, invalid, withheld by retention, orphans, removal markers. |
| `publication retry` | controller | Publishes queued reports (never a removed one) and finishes queued removals. Never runs a playbook and never sends e-mail. Refuses while the removal register is damaged. |
| `publication rebuild [--apply --confirm REBUILD] [--replace]` | controller | Publishes every stored report again (preview without `--apply`). `--replace` also replaces invalid or older publications. Never brings back a report removed by retention. Refuses while the removal register is damaged. |
| `publication repair-register --confirm REPAIR` | controller | Replaces a damaged removal register with one rebuilt from the 410 markers and the queue; the damaged file is kept beside it. |

`install`, `update`, `rollback`, `backup` (create), `restore`, `disable`,
`start`, `email-link` and `uninstall` take one administrative lock
(`/run/sakura-reports-admin.lock`). A second one started meanwhile stops at
once with "another sakura-reports operation is running"; `status`, `check`,
`logs` and the account and publication commands do not wait for it.

The controller account can run the same publication commands itself as
`sakura publication status|retry|rebuild|repair-register|enable DIR|disable|link status|on ORIGIN|off`.

## Updates

```bash
cd ~/ansible-sakura && sakura update            # the controller first, as usual
sudo sakura-reports update
```

`update` takes the controller repository's `HEAD` (or `--revision`), which
must be a clean tree. If that revision is already installed it does nothing.
Otherwise it:

1. makes and verifies a viewer backup;
2. copies the new release and builds or reuses the virtual environment for
   its lock;
3. checks that the new release would start with the current configuration
   (as the service account), before switching anything;
4. switches `current`, restarts and waits for `/healthz`;
5. if anything in the switch fails (the release is not healthy, a file
   cannot be written, `systemctl` fails, or the command is interrupted), it
   switches back to the old release, restarts it, and exits with an error.
   The failed release stays on disk for inspection; the newest three
   releases are kept.

**Database schema.** The viewer upgrades an older accounts database when it
opens it; the start check of step 3 may already do so. If the database
schema changed and the update fails, the database is restored from the
backup of step 1 (made seconds before) before the old release starts, so
the old code never sees a schema it does not know. Account changes made in
those seconds are lost; sessions end.

`sudo sakura-reports rollback` switches to the previous release by hand. If
the database now has a newer schema than the previous release supports,
rollback refuses and names the backup made before the update; run
`sudo sakura-reports rollback --with-backup ID` to switch back together with
that backup's accounts (a backup of the current state is made first).
Neither command changes the controller, its schedules or its e-mail.

## Backup and restore

There are two backups, each for its own owner:

**The controller's** (`sakura backup`, unchanged otherwise) now also keeps
`publish.json`, `report-link.json`, `publication-removed.json` (the removal
register) and its queue `publication-removed.queue.json` from
`.sakura-automation/`. Recovery checks their shape and merges the live
removal register into the recovered one, so recovering an older backup
never forgets a report removed after it. Published copies are not backed
up: they are rebuilt from the stored reports with
`sakura publication rebuild --apply --confirm REBUILD`, and the register keeps
removed reports removed.

**The viewer's** (`sudo sakura-reports backup`) are directories in
`/var/backups/sakura-reports/` (root, 0700; newest 10 kept), each with:

- `config.toml` and `install.json`;
- `accounts.sqlite3.enc`: a consistent copy of the accounts database (SQLite
  backup API, integrity-checked) with every session, Keycloak session and
  refresh token, pending sign-in and throttle row removed, encrypted with
  Fernet (AES-128-CBC and HMAC-SHA256) under `backup.key`; password hashes
  are therefore encrypted too;
- `oidc-client-secret.enc`, when Keycloak is configured, encrypted the same way;
- `manifest.json` with SHA-256 of every file and the key fingerprint.

`backup.key` (`/etc/sakura-reports/backup.key`, root 0600) is needed to
restore. Keep a copy off the host, separately from the backups. Uninstall,
even with `--purge`, keeps the key and the backups.

```bash
sudo sakura-reports backup list
sudo sakura-reports backup verify 20261216T115210-3601c97d
sudo sakura-reports restore 20261216T115210-3601c97d --confirm RESTORE
```

Before changing anything, restore checks that the backup fits this
installation:

- its `install.json` describes the same installation (controller account
  and directories, domain, port, publication directory, sign-in methods,
  Keycloak settings);
- its `config.toml` is accepted by the viewer and agrees with `install.json`:
  data and publication directories, listen port, allowed host and public
  URL, sign-in methods, Keycloak issuer, client, role and secret file;
- with Keycloak, a client secret is in the backup or installed;
- the installed unit is the one `install.json` describes;
- its database schema is one this release supports;
- the current release starts with the backup's configuration and its
  database, checked in a scratch copy (never with the live database).

A backup that fails any of these is refused and nothing changes. Otherwise
restore makes a backup of the current state, stops the service, replaces the
accounts database, configuration and (if the backup has one) the secret,
deletes any session left in the restored database, starts the service and
checks health. If that fails, the previous database, configuration and
secret are put back and the service starts as before. Everyone signs in
again after a restore: no session or token is ever restored. If the
installation is gone, install first with the same options, then restore.

**A damaged accounts database.** The viewer refuses to start on a database it
cannot verify (exit status 2, not retried), so the proxy answers 502 and no
report is shown; Sakura Ansible goes on saving, publishing and linking.
`backup` then refuses with "the accounts database cannot be backed up" and
names the way out. Restore the newest good backup:

```bash
sudo sakura-reports backup list
sudo sakura-reports restore 20261216T115210-3601c97d --confirm RESTORE
```

The damaged file cannot be backed up, so restore keeps it as
`/var/lib/sakura-reports/accounts.sqlite3.damaged-<time>` (root, 0600) and
backs up the rest first. Remove that file once it is no longer needed.
Accounts changed after the backup was made must be changed again.

A full recovery of the host: recover the controller (`sakura backup`
procedure in the main README), install the viewer, put back `backup.key` and
the viewer backup directory, restore, then rebuild the publication with
`sudo sakura-reports publication rebuild --apply --confirm REBUILD`.

## Retention and removed reports

Published reports follow the controller's report retention
(`sakura housekeeping`, `sakura_report_lifecycle`). When a pruning run
removes stored reports, the controller also:

1. records their IDs in the removal register,
   `.sakura-automation/publication-removed.json`;
2. removes them from the publication retry queue;
3. writes a `<ID>.removed` marker in the publication directory and removes
   the published copy, so the viewer answers **HTTP 410 Gone** for the
   report.

The two records are separate:

| | Removal register | 410 markers |
|---|---|---|
| Where | `.sakura-automation/publication-removed.json` (controller, 0600, in controller backups) | `<ID>.removed` in the publication directory |
| Kept | every removed ID, up to 100 000 (the oldest leave first) | 365 days, at most the newest 5000 |
| Purpose | never publish a removed report again: rebuild, retry and recovery of an older backup | the viewer answers 410 instead of 404 |

After its marker expires a removed ID answers 404, but it stays in the
register. A marker also blocks publication of its ID by itself. Rebuild
records a marker the register does not know (for example after the register
came from an older backup) instead of removing it.

**A damaged register** (unreadable, wrong owner or mode, not the exact
format, or larger than its capacity) is never read as empty. Pruning still
removes reports and writes their markers, and queues the IDs in
`publication-removed.queue.json`; `rebuild` and `retry` refuse, and
`publication status` says so and exits 1. Saving reports, publishing new
ones and sending e-mail go on unchanged. Repair it by restoring the file
from a controller backup, or with
`sakura publication repair-register --confirm REPAIR`, which rebuilds it from
the markers and the queue (IDs whose markers already expired are recovered
only from a backup; reports that old are normally due for removal again).

## Disable and uninstall

```bash
sudo sakura-reports disable                                 # stop, publication and link off; keep everything
sudo sakura-reports uninstall --confirm UNINSTALL           # remove the program, keep data
sudo sakura-reports uninstall --confirm UNINSTALL --purge   # also configuration, accounts, service account
```

Uninstall makes a backup first (unless `--no-backup`), turns publication and
the e-mail link off for the controller, stops and removes the unit, the
command and `/opt/sakura-reports`. Without `--purge` it keeps
`/etc/sakura-reports`, the accounts database and the publication directory,
so a later install continues where it stopped. `--purge` also removes the
configuration (except `backup.key`), the accounts database and the
`sakura-reports` account and group. Backups and the key are always kept.

Both `disable` and `uninstall` change only two controller settings: they
run `sakura publication link off` and `sakura publication disable` as the
controller account, so `publish.json` and `report-link.json` are removed. The
repository, working directory, other settings, stored reports, the removal
register, schedules and e-mail stay as they are, and published files are
kept. Messages are then sent exactly as before stage 10, without the link.
`start` (after `disable`) or `install` turns publication and the link on again.

## Testing

`tests/reports_ops_lab/run.sh` runs the whole life cycle as root on a
disposable host (the `reports-operations` job of the Isolated controller lab
workflow, on a GitHub-hosted runner, or a throw-away container with systemd
and `SAKURA_OPS_LAB_CONTAINER=1`). It never runs elsewhere. Steps:

1. installs Sakura Ansible at `origin/main` for a new controller account and
   updates it to the tested revision with its own guarded `sakura update`;
2. lets an install fail (its port is taken) and proves every change was
   undone and publication never turned on;
3. installs the viewer, then installs again and proves nothing changed;
4. checks the sandbox: `systemd-analyze security` exposure at most 2.0, no
   controller file readable inside the service's mount namespace, loopback
   only;
5. serves through the Nginx example over HTTPS (`nginx -t`, redirect to
   sign-in, strict headers, HSTS);
6. adds an account as the service account, publishes on save, follows the
   e-mail link through sign-in back to the report;
7. kills and stops the viewer and shows the controller still saves,
   publishes and links reports, and that `stop` changed nothing else;
8. prunes with retention: 410 for removed reports, a rebuild that restores
   the rest and never the removed ones;
9. recovers a controller backup made before that retention run and finds
   the later removals in its register;
10. damages the register: rebuild and retry refuse, while saving, publishing
    and links go on; repairs it from the markers;
11. updates, updates again (nothing to do), installs a release that fails to
    serve and sees the automatic rollback, then rolls back and forward on
    request;
12. installs a release that upgrades the database schema and then fails,
    and sees the rollback put the pre-update database back;
13. holds the administrative lock and sees update, backup, rollback and
    disable refused;
14. backs up, checks the files hold no hash, name or token in clear text,
    restores: accounts back, every old session refused;
15. refuses backups whose configuration does not fit (other port, other
    domain) without changing anything, and undoes a restore the viewer
    rejects;
16. disables: publication and link off, reports still saved; `start` turns
    them back on;
17. uninstalls (publication off; data, reports and other controller files
    unchanged), reinstalls, purges, installs fresh and restores the last
    backup in full;
18. kills the viewer (SIGKILL): systemd starts it again, and a report saved
    meanwhile is published and linked;
19. locks the accounts database (503, then normal again), then damages it:
    the viewer refuses to start without a restart loop, backup refuses with a
    way out, the controller keeps working, and restore recovers it;
20. points Keycloak sign-in at an unreachable provider: Keycloak sign-in
    returns to the sign-in page, local accounts and reports still work;
21. sends a report's e-mail to an unreachable SMTP server: the failure is
    recorded, the report stays published, and the retry keeps the ID and
    carries the link (the second attempt is captured, not sent);
22. withdraws the e-mail link alone: publication and the viewer stay, and
    `disable` and `start` keep the link off.

`tests_web/test_admin.py` covers the rendered unit, configuration and Nginx
example, settings validation, the release's module closure, backup
encryption, cleaning and tamper detection, the administrative lock, undo,
rollback on exceptions and schema changes, restore consistency, and what
`stop`, `disable` and `start` do to publication, without root.
`tests/test_publication_ops.py` covers the register at full capacity, every
kind of damage, the queue, repair and older registers.
