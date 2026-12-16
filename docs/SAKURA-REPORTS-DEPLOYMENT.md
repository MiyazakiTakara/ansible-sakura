# Sakura Reports 1.1: production deployment

This is the procedure for the first production deployment of Sakura Reports
on the server that runs Sakura Ansible. It is written to be followed in order
during one maintenance window. Every step says what to check before going on;
stop at the first check that fails and use
[SAKURA-REPORTS-ROLLBACK.md](SAKURA-REPORTS-ROLLBACK.md).

Nothing in this document has been run on the production controller. It was
followed end to end in the systemd lab (`tests/reports_ops_lab/`, 22 steps)
and is checked by `tests_web/test_docs_commands.py`, which parses every
command shown here.

For the existing Semaphore server, follow the concrete
[SAKURA-REPORTS-PRODUCTION-RUNBOOK.md](SAKURA-REPORTS-PRODUCTION-RUNBOOK.md),
which builds on this guide.

Reference: [SAKURA-REPORTS-OPERATIONS.md](SAKURA-REPORTS-OPERATIONS.md) for
every command, [keycloak-setup.md](keycloak-setup.md) for Keycloak, and the
release notes [SAKURA-REPORTS-1.1-RELEASE-NOTES.md](SAKURA-REPORTS-1.1-RELEASE-NOTES.md).

## 0. Decisions and approvals before the window

| # | Decision | Who | Recorded as |
|---|---|---|---|
| 1 | The release revision on `main` to deploy (all stage PRs merged, CI green on it) | owner | the commit ID, written in the change record |
| 2 | Deployment approved, with a maintenance window | owner | change record |
| 3 | Host name of the viewer, for example `reports.example.org` (no address is built in) | owner | DNS record |
| 4 | TLS certificate for that name, and where Nginx finds it | owner / infrastructure | file paths |
| 5 | Sign-in: local accounts only, Keycloak only, or both | owner | `--auth` value |
| 6 | With Keycloak: realm, client `sakura-reports`, role `sakura-reports-viewer`, the group that gets it, and the role recheck interval (default 5 minutes, 1 to 60) | owner / Keycloak administrator | [keycloak-setup.md](keycloak-setup.md) |
| 7 | Whether e-mail gets the "View full report" link, and when (recommended: after the smoke test, step 9) | owner | step 9 |
| 8 | The first local accounts (names only; each person sets their own password at the terminal) | owner | step 6 |
| 9 | Report retention: unchanged unless the owner decides otherwise (`sakura housekeeping` is not enabled by this deployment) | owner | change record |

Do not start without decisions 1 to 5. Keycloak, DNS and the reverse proxy are
configured by their owners; this procedure only uses them.

## 1. Pre-flight on the controller (read only)

As the controller account (the account that runs Sakura Ansible):

```bash
cd ~/ansible-sakura
git status --short                 # must print nothing
git log -1 --oneline               # the revision now installed
sakura version
sakura status
sakura backup list
sakura publication status          # before 1.1: the command does not exist yet, which is expected
```

Check:

- the working tree is clean, and no Sakura Ansible job is running or about to
  start in the window (`sakura status`, the schedule);
- a recent verified controller backup exists.

As root, check the requirements of
[SAKURA-REPORTS-OPERATIONS.md#requirements](SAKURA-REPORTS-OPERATIONS.md#requirements):
systemd, Python 3.12 or newer with `venv`, `git`, `ss`, `runuser`, Nginx (or
another HTTPS proxy that reaches this host's Nginx), outbound HTTPS to PyPI,
and a free loopback port (default 8470):

```bash
python3 --version
ss -ltn 'sport = :8470'            # must list nothing
nginx -v
```

## 2. Back up the controller

As the controller account:

```bash
sakura backup create
sakura backup verify
```

Write the verified backup ID in the change record.

## 3. Update Sakura Ansible to the release revision

The controller updates itself with its guarded update. It pauses managed
timers, verifies a pre-update snapshot, fast-forwards and restores the timers.

```bash
cd ~/ansible-sakura
git fetch origin
git log --oneline -1 origin/main   # must be the approved revision (decision 1)
sakura update
sakura version
sakura status
```

Check:

- `git log -1` shows the approved revision;
- the same timers are active and enabled as before (`sakura status`);
- `sakura publication status` now answers and says publication is off. Until
  step 5 the controller behaves exactly as before: no file is published and
  no message changes (stage 10 and 11 regression tests).

If the guarded update reports an error, stop here: follow the
administrator guide's "Guarded update and failure handling" before anything
else.

## 4. DNS and TLS (owners of DNS and certificates)

- The name from decision 3 resolves to the address users reach (this host or
  the external proxy).
- The certificate for that name is installed where Nginx can read it.

This procedure does not change DNS or certificates.

## 5. Install the viewer

Review the revision first: the first install runs the repository's code as
root.

```bash
cd ~/ansible-sakura
git log -1 --oneline
sudo sakura_reports_web/sakura-reports install --controller-user "$USER" --controller-root "$HOME/ansible-lab" --domain reports.example.org
```

Replace `$HOME/ansible-lab` with the controller's working directory and the
domain with decision 3. With Keycloak (decision 5), add, for example:

```bash
sudo sakura_reports_web/sakura-reports install --controller-user "$USER" --controller-root "$HOME/ansible-lab" --domain reports.example.org --auth local,oidc --oidc-issuer https://sso.example.org/realms/example --oidc-secret-file /root/sakura-reports-client-secret
```

Do not add `--email-link` yet; the link is turned on in step 9.

Install creates the `sakura-reports` account, the publication directory,
`/etc/sakura-reports`, the release and its virtual environment, the unit and
`/usr/local/bin/sakura-reports`; starts the service; and, only once the
service is healthy, turns publication on for the controller. If anything
fails, install undoes what it changed and says so; nothing is left half
installed.

Delete the client secret file given to `--oidc-secret-file` once install has
copied it (`/etc/sakura-reports/oidc-client-secret`, mode 0400).

Check:

```bash
sudo sakura-reports status
sudo sakura-reports check          # every line PASS, "All checks passed."
sudo systemd-analyze security sakura-reports.service | tail -1
```

`check` proves, among others, that the service account cannot read the
controller's files and that the viewer listens on loopback only.

## 6. Reverse proxy and the first accounts

Enable the Nginx example written by install (certificate paths from
decision 4):

```bash
sudo cp /etc/sakura-reports/nginx-sakura-reports.conf.example /etc/nginx/sites-available/sakura-reports.conf
sudoedit /etc/nginx/sites-available/sakura-reports.conf
sudo ln -s ../sites-available/sakura-reports.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

With an external proxy in front, follow
[SAKURA-REPORTS-OPERATIONS.md#https-reverse-proxy](SAKURA-REPORTS-OPERATIONS.md#https-reverse-proxy)
(`set_real_ip_from`, firewall).

Local accounts (decision 8). Each password is typed at the terminal, never on
the command line, at least 8 characters:

```bash
sudo sakura-reports user add alice
sudo sakura-reports user list
```

## 7. Publish the existing reports

Publication starts with reports saved from now on. To publish the stored
history once:

```bash
sakura publication rebuild                                   # preview: what would be published
sakura publication rebuild --apply --confirm REBUILD
sakura publication status
```

Run these as the controller account. Rebuild never publishes a report removed
by retention.

## 8. Smoke test (after owner approval only)

The implementation plan allows a production smoke test only after the
owner approves it. Run it from a workstation, not on the server:

1. `https://<domain>/healthz` answers `ok`.
2. `https://<domain>/reports` redirects to sign-in.
3. A local account signs in and sees the list; the newest report opens.
4. With Keycloak: an account with the role signs in; an account without the
   role is refused with "Your SSO account has no access to Sakura Reports"
   and sees no report.
5. A report ID that does not exist answers "Report not found".
6. Sign out; the back button does not show the report again.
7. On the server: `sudo sakura-reports check` still passes and
   `sudo sakura-reports logs --lines 50` shows no error.
8. A Sakura Ansible job that normally runs (the next scheduled one, or a
   read-only check run by hand) saves its report, and the report appears in the
   viewer within a minute (`sakura publication status`: nothing waiting).

Record each result in the change record; if any fails, stop and decide with
the owner (rollback guide, section 2 or 3).

## 9. Turn on the e-mail link (decision 7)

Only after the smoke test passed:

```bash
sudo sakura-reports email-link on
sudo sakura-reports email-link status
```

The next message of a published report carries the link in its HTML and
plain-text parts, and nothing else in the message changes. The link alone
gives nothing: it leads to sign-in.

Check the first message received after this step: the link opens exactly
that report after sign-in.

## 10. After the window

- Make a viewer backup and keep a copy of `/etc/sakura-reports/backup.key`
  off the host, apart from the backups:

  ```bash
  sudo sakura-reports backup
  sudo sakura-reports backup list
  ```

- Keep the change record: revision, controller backup ID, viewer backup ID,
  smoke-test results.
- Record the LIVE results in the rows marked "LIVE test in production" of
  [SAKURA-REPORTS-MANUAL-ACCEPTANCE.md](SAKURA-REPORTS-MANUAL-ACCEPTANCE.md);
  the other rows were waived by the owner.

## Later updates

```bash
cd ~/ansible-sakura && sakura update
sudo sakura-reports update
```

`sakura-reports update` makes a verified backup, checks the new release
before switching, and rolls back by itself on any failure, with the database
of that backup when the schema changed.
