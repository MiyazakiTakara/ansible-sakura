# Sakura Reports: installation and operations (issue #41, stage 11)

Sakura Reports is the read-only web viewer for reports that Sakura Ansible
saves. This guide installs it on the same server as Sakura Ansible, keeps it
apart from the controller, and covers daily operation, backup and restore,
retention, updates, disabling and removal.

Nothing here changes Sakura Ansible's playbooks, schedules or e-mail. The
viewer is optional: with it stopped, disabled or removed, reports are still
saved and e-mail is still sent, without the "View full report" link when the
link is off or a report is not published.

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
   owned by root) and turns publication on for the controller with
   `sakura publication enable` run as the controller account (and
   `sakura publication link on https://DOMAIN` with `--email-link`);
3. writes `/etc/sakura-reports/config.toml` once (later installs keep your
   edits), `install.json` and a backup key `backup.key` (root, 0600);
4. copies the viewer and its six reporting modules from the repository's
   `HEAD` into `/opt/sakura-reports/releases/`, builds a virtual environment
   from the lock in `/opt/sakura-reports/venvs/<lock hash>/` and checks that
   the viewer would start with this configuration;
5. writes the unit, `/usr/local/bin/sakura-reports` and an Nginx example,
   enables and starts the service and waits for `/healthz` on loopback.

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
| `start`, `stop`, `restart` | The service. `start` also enables it at boot. |
| `logs [--lines N] [--since TIME]` | The service journal. |
| `update [--revision REV] [--force]` | Guarded update (below). |
| `rollback` | Switch to the previous release; run it again to switch back. |
| `backup [create]`, `backup list`, `backup verify [ID]` | Viewer backups (below). |
| `restore ID --confirm RESTORE` | Restore a viewer backup. |
| `disable` | Stop the service and disable it at boot. Nothing is deleted. |
| `uninstall --confirm UNINSTALL [--purge] [--no-backup]` | Remove the viewer (below). |

Run by root as another account (`runuser`), so each touches only what that
account owns:

| Command | Runs as | What it does |
|---|---|---|
| `user add NAME`, `user list`, `user passwd NAME`, `user disable/enable/delete NAME`, `user audit` | `sakura-reports` | Local sign-in accounts (stage 4, unchanged). Passwords are read from the terminal, at least 8 characters. |
| `publication status` | controller | Stored and published reports compared: current, older rules, missing, invalid, withheld by retention, orphans, removal markers. |
| `publication retry` | controller | Publishes queued reports and finishes queued removals. Never runs a playbook and never sends e-mail. |
| `publication rebuild [--apply --confirm REBUILD] [--replace]` | controller | Publishes every stored report again (preview without `--apply`). `--replace` also replaces invalid or older publications. Never brings back a report removed by retention. |

The controller account can run the same publication commands itself as
`sakura publication status|retry|rebuild|enable DIR|disable|link status|on ORIGIN|off`.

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
5. if the new release is not healthy, switches back to the old one, restarts
   it, and exits with an error. The failed release stays on disk for
   inspection; the newest three releases are kept.

`sudo sakura-reports rollback` switches to the previous release by hand.
Neither command changes the controller, its schedules or its e-mail.

## Backup and restore

There are two backups, each for its own owner:

**The controller's** (`sakura backup`, unchanged otherwise) now also keeps
`publish.json`, `report-link.json` and `publication-removed.json` (the
retention ledger) from `.sakura-automation/`. Recovery checks their shape.
Published copies are not backed up: they are rebuilt from the stored
reports with `sakura publication rebuild --apply --confirm REBUILD`, and the
ledger keeps removed reports removed.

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

Restore verifies the backup, makes a backup of the current state first,
stops the service, replaces the accounts database, configuration and
secret, deletes any session left in the restored database, starts the
service and checks health. Everyone signs in again: no session or token is
ever restored. If the installation is gone, install first with the same
options, then restore.

A full recovery of the host: recover the controller (`sakura backup`
procedure in the main README), install the viewer, put back `backup.key` and
the viewer backup directory, restore, then rebuild the publication with
`sudo sakura-reports publication rebuild --apply --confirm REBUILD`.

## Retention and removed reports

Published reports follow the controller's report retention
(`sakura housekeeping`, `sakura_report_lifecycle`). When a pruning run
removes stored reports, the controller also:

1. records their IDs in `.sakura-automation/publication-removed.json`;
2. writes a `<ID>.removed` marker in the publication directory and removes
   the published copy, so the viewer answers **HTTP 410 Gone** for the
   report.

Markers and ledger entries are kept 365 days and at most 5000 IDs (the
newest); after that a removed ID answers 404. A removal that could not
finish (for example the directory was unavailable) is retried by
`sakura publication retry` and by the next rebuild. Rebuild never publishes
an ID from the ledger, so restoring publication cannot bring back reports
removed under the retention policy.

## Disable and uninstall

```bash
sudo sakura-reports disable                                 # stop; keep everything
sudo sakura-reports uninstall --confirm UNINSTALL           # remove the program, keep data
sudo sakura-reports uninstall --confirm UNINSTALL --purge   # also configuration, accounts, service account
```

Uninstall makes a backup first (unless `--no-backup`), stops and removes the
unit, the command and `/opt/sakura-reports`. Without `--purge` it keeps
`/etc/sakura-reports`, the accounts database and the publication directory,
so a later install continues where it stopped. `--purge` also removes the
configuration (except `backup.key`), the accounts database and the
`sakura-reports` account and group. Backups and the key are always kept.

Neither disable nor uninstall touches the controller: its repository,
working directory, settings, stored reports, schedules and e-mail stay as
they are, and the controller keeps publishing into the publication
directory. To stop that too, as the controller account:

```bash
sakura publication link off
sakura publication disable
```

## Testing

`tests/reports_ops_lab/run.sh` runs the whole life cycle as root on a
disposable host (the `reports-operations` job of the Isolated controller lab
workflow, on a GitHub-hosted runner, or a throw-away container with systemd
and `SAKURA_OPS_LAB_CONTAINER=1`). It never runs elsewhere. Steps:

1. installs Sakura Ansible at `origin/main` for a new controller account and
   updates it to the tested revision with its own guarded `sakura update`;
2. installs the viewer, then installs again and proves nothing changed;
3. checks the sandbox: `systemd-analyze security` exposure at most 2.0, no
   controller file readable inside the service's mount namespace, loopback
   only;
4. serves through the Nginx example over HTTPS (`nginx -t`, redirect to
   sign-in, strict headers, HSTS);
5. adds an account as the service account, publishes on save, follows the
   e-mail link through sign-in back to the report;
6. kills and stops the viewer and shows the controller still saves,
   publishes and links reports;
7. prunes with retention: 410 for removed reports, a rebuild that restores
   the rest and never the removed ones;
8. updates, updates again (nothing to do), installs a release that fails
   to serve and sees the automatic rollback, then rolls back and forward on
   request;
9. backs up, checks the files hold no hash, name or token in clear text,
   restores: accounts back, every old session refused;
10. disables and shows the controller still publishes;
11. uninstalls (data and controller files unchanged), reinstalls, purges,
    installs fresh and restores the last backup in full.

`tests_web/test_admin.py` covers the rendered unit, configuration and Nginx
example, settings validation, the release's module closure, and backup
encryption, cleaning and tamper detection without root.
