# Sakura Reports 1.1: production runbook for the Semaphore server

The concrete procedure for installing Sakura Reports 1.1 on the existing
server where Semaphore runs and where Sakura Ansible runs under its controller
account. It follows [SAKURA-REPORTS-DEPLOYMENT.md](SAKURA-REPORTS-DEPLOYMENT.md)
and adds what is specific to this server: coexistence with Semaphore and its
web proxy, the emergency local account, the LIVE tests and the checks of the
existing schedules and SMTP.

**Status: prepared, not run.** Nothing in this runbook has been run on the
production server. Start only with the owner's written approval (phase 0).

Rules for the whole window:

- Stop at the first check that fails. Use phase 11 (withdrawal) if needed.
- Semaphore is not changed: not its configuration, its database, its
  containers or its proxy site. Sakura Reports gets its own host name and its
  own Nginx site.
- No real report content, secret or password goes into the change record, a
  ticket or a chat. The change record holds IDs, results and times.
- Passwords are typed at the terminal only. The Keycloak client secret goes
  into a file, never on a command line.

## Values used below

Fill these in from the owner's decisions (phase 0) before the window, and set
them in the shell that runs the commands. No value is built into the
software.

| Variable | Meaning | Example only |
|---|---|---|
| `REPORTS_DOMAIN` | the viewer's host name | `reports.example.org` |
| `CONTROLLER_USER` | the account that runs Sakura Ansible | `sakura` |
| `CONTROLLER_ROOT` | that account's working directory (given to `install.sh`) | `/home/sakura/ansible-lab` |
| `REPO` | that account's repository | `/home/sakura/ansible-sakura` |
| `OIDC_ISSUER` | Keycloak realm issuer, exactly as published | `https://sso.example.org/realms/example` |
| `BREAKGLASS_USER` | the emergency local account | `reports-breakglass` |

```bash
export REPORTS_DOMAIN=reports.example.org
export CONTROLLER_USER=sakura
export CONTROLLER_ROOT=/home/sakura/ansible-lab
export REPO=/home/sakura/ansible-sakura
export OIDC_ISSUER=https://sso.example.org/realms/example
export BREAKGLASS_USER=reports-breakglass
```

## Change record

Keep one record for the window, with these lines filled in as you go:

| Item | Value |
|---|---|
| Approved revision (`main`) | |
| Window start and end | |
| Server snapshot or backup ID (phase 2) | |
| Controller backup ID (phase 2) | |
| Timers before (phase 1) and after (phase 3 and 9) | |
| Semaphore reachable before and after (phase 1 and 9) | |
| `sakura-reports check` result (phase 5) | |
| Accounts created (names only) | |
| Rebuild result (phase 7) | |
| LIVE test results (phase 8) | |
| E-mail link turned on (time) | |
| Viewer backup ID and where the key copy is kept (phase 10) | |

## Phase 0. Decisions and approval (before the window)

All decisions are listed in [section "Decisions"](#decisions-the-owner-takes-before-installation)
at the end. Do not start without approval and decisions 1 to 8.

## Phase 1. Pre-flight on the server (read only)

As the controller account:

```bash
cd "$REPO"
git status --short                 # must print nothing
git log -1 --oneline               # the revision now installed
sakura version
sakura status
sakura check --local
sakura backup list
systemctl --user list-timers --all 'sakura-ansible-*'
```

Write down in the change record: the revision, the timers (names, next run,
enabled or not), the `sakura check --local` summary line, the latest report
in `sakura history --limit 5`. These are the baseline for phase 3 and
phase 9.

Check that no Sakura Ansible job runs during the window: the next timer runs
after the window, or the owner agrees to pause.

As root, the server and the existing web setup:

```bash
python3 --version                  # 3.12 or newer
python3 -m venv --help >/dev/null && echo venv ok
systemctl --version | head -1
ss -ltnp                           # what listens on 80, 443, 8470 and Semaphore's port
nginx -v
nginx -T 2>/dev/null | grep -E 'server_name|listen' | sort -u
df -h / /var /opt /etc
```

Decide from the output (stop and ask the owner if any point is unclear):

- **Who owns ports 80 and 443.** If it is this host's Nginx (for example in
  front of Semaphore), Sakura Reports gets one more Nginx site with its own
  `server_name`; Semaphore's site is not touched. If it is another proxy
  (Apache, Caddy, Traefik, a Semaphore container publishing 443), or an
  external proxy in front of the host, use decision 5 for how traffic reaches
  this host's Nginx, as in
  [SAKURA-REPORTS-OPERATIONS.md#https-reverse-proxy](SAKURA-REPORTS-OPERATIONS.md#https-reverse-proxy).
- **Port 8470** is free on loopback, or decision 6 gives another port.
- **Free space**: about 300 MB in `/opt` for a release and its virtual
  environment, and room in `/var` for the published reports (about the size
  of the controller's report history).
- **Outbound HTTPS** to PyPI works from this host (install builds the
  virtual environment from the hash-pinned lock).

Record that Semaphore answers before any change, from a workstation (its
usual address).

## Phase 2. Back up the present installation

1. A server snapshot or full backup by the infrastructure owner, if decision
   9 asks for one. Record its ID.
2. The controller's own backup, as the controller account:

   ```bash
   sakura backup create
   sakura backup verify
   ```

3. The web proxy configuration, as root:

   ```bash
   tar -C / -czf /root/nginx-before-sakura-reports.tar.gz etc/nginx
   ```

Record the backup IDs. Do not go on without a verified controller backup.

## Phase 3. Update Sakura Ansible

As the controller account:

```bash
cd "$REPO"
git fetch origin
git log --oneline -1 origin/main   # must be the approved revision (decision 1)
sakura update
sakura version
sakura status
systemctl --user list-timers --all 'sakura-ansible-*'
sakura publication status
```

Check:

- `git log -1` is the approved revision;
- the same timers exist, enabled and with the same next run as in phase 1;
- `sakura publication status` answers and says publication is off. Until
  phase 5 the controller behaves as before: nothing is published, no message
  changes.

If the guarded update reports an error, stop and follow the administrator
guide's "Guarded update and failure handling". Nothing of Sakura Reports is
installed yet.

## Phase 4. Keycloak, DNS, certificate and proxy

These are done by their owners; this runbook only checks them.

**Keycloak** (decision 3), by the Keycloak administrator, following
[keycloak-setup.md](keycloak-setup.md) with the production values:

- client `sakura-reports`, confidential, Standard flow only, PKCE `S256`;
- Root URL `https://$REPORTS_DOMAIN`, Home URL
  `https://$REPORTS_DOMAIN/reports`, one valid redirect URI
  `https://$REPORTS_DOMAIN/auth/oidc/callback`, no wildcard;
- client role `sakura-reports-viewer`, put in the ID token
  (`resource_access.sakura-reports.roles`), granted to the group of
  decision 3;
- the client secret handed over for the file below, not by e-mail or chat.

From the server, the issuer must answer and match exactly:

```bash
curl -s "$OIDC_ISSUER/.well-known/openid-configuration" | python3 -c 'import json,sys; print(json.load(sys.stdin)["issuer"])'
```

The printed issuer must equal `OIDC_ISSUER`. Write the client secret into a
root-only file (paste, Enter, Ctrl-D):

```bash
sudo sh -c 'umask 077; cat > /root/sakura-reports-client-secret'
```

**DNS** (decision 2): `REPORTS_DOMAIN` resolves, from the users' network, to
the address that reaches this host's Nginx (this host or the external
proxy).

```bash
getent hosts "$REPORTS_DOMAIN"
```

**Certificate** (decision 4): the certificate and key for `REPORTS_DOMAIN`
are on this host, readable by Nginx. Note their paths for phase 6.

## Phase 5. Install Sakura Reports

Review the revision first: the first install runs its code as root. With
both sign-in methods (recommended, decision 3), without `--email-link`:

```bash
cd "$REPO"
git log -1 --oneline
sudo sakura_reports_web/sakura-reports install --controller-user "$CONTROLLER_USER" --controller-root "$CONTROLLER_ROOT" --domain "$REPORTS_DOMAIN" --auth local,oidc --oidc-issuer "$OIDC_ISSUER" --oidc-secret-file /root/sakura-reports-client-secret
sudo shred -u /root/sakura-reports-client-secret
```

Add `--port N` if decision 6 chose another loopback port. Install stops and
undoes everything it changed if any step fails; publication is turned on only
after the viewer is healthy.

Check:

```bash
sudo sakura-reports status
sudo sakura-reports check          # every line PASS, "All checks passed."
sudo systemd-analyze security sakura-reports.service | tail -1
sudo sakura-reports email-link status
```

`email-link status` must say the link is off.

## Phase 6. Reverse proxy and accounts

**Nginx site** for the viewer, next to Semaphore's site and without changing
it:

```bash
sudo cp /etc/sakura-reports/nginx-sakura-reports.conf.example /etc/nginx/sites-available/sakura-reports.conf
sudoedit /etc/nginx/sites-available/sakura-reports.conf
sudo ln -s ../sites-available/sakura-reports.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

In the editor, set only `ssl_certificate` and `ssl_certificate_key` (phase 4)
and, with an external proxy, the `set_real_ip_from` lines. If Nginx on this
host is laid out differently (for example `conf.d/` instead of
`sites-enabled/`), put the file where the existing sites are. Check from a
workstation that Semaphore still answers at its usual address.

**Emergency local account** (decision 7). It keeps access to the reports when
Keycloak is down. Sakura Reports has no web administration: every account,
including this one, can only read reports. Administration is the root
command `sakura-reports` on the server, which needs no web account.

```bash
sudo sakura-reports user add "$BREAKGLASS_USER"
```

Type a long generated password at the prompt (at least 8 characters; use 20
or more) and store it as decision 7 says, for example in the team's password
manager. Then the other local accounts of decision 8, if any:

```bash
sudo sakura-reports user list
```

## Phase 7. Publish the existing reports

As the controller account:

```bash
sakura publication rebuild
sakura publication rebuild --apply --confirm REBUILD
sakura publication status
```

The first command is a preview: compare its count with the report history. A
report removed by retention is never published again. Record the result.

## Phase 8. LIVE tests

From a workstation on the users' network, in a private browser window.
Record every result in the change record and in the "LIVE test in
production" rows of
[SAKURA-REPORTS-MANUAL-ACCEPTANCE.md](SAKURA-REPORTS-MANUAL-ACCEPTANCE.md).

| # | Test | Expected |
|---|---|---|
| L1 | `https://$REPORTS_DOMAIN/healthz` | `ok`; valid certificate for the name; HTTP redirects to HTTPS |
| L2 | `https://$REPORTS_DOMAIN/reports` without signing in | redirect to sign-in; no report data |
| L3 | Response headers on a report page | `Strict-Transport-Security`, `Content-Security-Policy`, `Cache-Control: no-store` (G5) |
| L4 | Keycloak sign-in with an account in the group of decision 3 | the list opens; the newest report opens (G1) |
| L5 | Keycloak sign-in with an account without the role | "Your SSO account has no access to Sakura Reports"; no report (G2) |
| L6 | Remove the role from a signed-in test account | access ends within the recheck interval (G3) |
| L7 | Disable a signed-in test account in Keycloak | the session ends within the recheck interval (G4) |
| L8 | The emergency local account signs in | the list opens |
| L9 | From workstation A, 20 failed sign-ins with made-up names; then sign in from workstation B (another address) | A is paused for 15 minutes; B signs in normally, so the viewer sees real client addresses, not the proxy's (G6) |
| L10 | A report ID that does not exist | "Report not found" |
| L11 | Sign out, then the back button | the report is not shown again |
| L12 | Browser zoom 200% and "reduce motion" on a desktop | no horizontal page scrolling; no animation (D4, D5) |
| L13 | On the server: `sudo sakura-reports check` and `sudo sakura-reports logs --lines 50` | all PASS; no error |

The test accounts of L5 to L7 are created and removed by the Keycloak
administrator, or local test accounts are deleted afterwards with
`sudo sakura-reports user delete NAME`.

## Phase 9. Existing schedules and SMTP

As the controller account, compare with phase 1:

```bash
sakura status
systemctl --user list-timers --all 'sakura-ansible-*'
sakura check --local
```

Same timers, same next runs, and no new warning or failure in `check`
compared with phase 1.

Then one real report with mail, as decision 10 chooses:

- **wait for the next scheduled run** (no extra message): it saves its
  report, sends its message as before, and the report appears in the viewer
  within a minute; or
- **one reviewed read-only report by hand**, which sends one extra message to
  the configured recipients, for example:

  ```bash
  sakura run diagnostyka.yml --target "$TARGET" --mail
  ```

  with `TARGET` an inventory host or group agreed with the owner.

Check:

- `sakura history --limit 3` shows the report with delivery "Wysłano";
- the message arrived and looks as before 1.1, **without** the link (F5: the
  link is still off);
- the report opens in the viewer after sign-in;
- `sakura publication status` shows nothing waiting.

Check from a workstation that Semaphore still answers.

## Phase 10. Turn on the e-mail link

Only after phases 8 and 9 passed, and with the owner's go:

```bash
sudo sakura-reports email-link on
sudo sakura-reports email-link status
```

On the next message of a published report (the next scheduled run, or one
more manual run as in phase 9):

- the link "View full report" is in the HTML and the plain-text part, and is
  the only difference from the earlier message (F4);
- it opens exactly that report after sign-in.

Then:

```bash
sudo sakura-reports backup
sudo sakura-reports backup list
```

Copy `/etc/sakura-reports/backup.key` off the host, kept apart from the
backups (decision 11). Close the change record.

## Phase 11. Emergency withdrawal

Pick the smallest level that removes the problem. Each is in
[SAKURA-REPORTS-ROLLBACK.md](SAKURA-REPORTS-ROLLBACK.md) with its way back.

| Problem | Do | Effect |
|---|---|---|
| Messages with the link must stop | `sudo sakura-reports email-link off` | messages as before 1.1; viewer stays |
| The viewer misbehaves after an update | `sudo sakura-reports rollback` | previous viewer release |
| The viewer must go offline now | `sudo sakura-reports disable`, then remove the Nginx site and reload | no viewer, no publication, no link; controller unchanged otherwise |
| Remove the viewer | `sudo sakura-reports uninstall --confirm UNINSTALL` | program removed; data and backups kept |
| Keycloak fails | nothing to withdraw: the emergency local account works; fix Keycloak | |
| Nginx change broke Semaphore | `sudo rm /etc/nginx/sites-enabled/sakura-reports.conf`, `sudo nginx -t`, reload; if needed restore `/root/nginx-before-sakura-reports.tar.gz` | Semaphore as before |
| The controller update broke runs, timers or mail | follow the administrator guide's guarded update recovery with the phase 2 backup | controller as before the window |

After any level:

```bash
sakura status
sakura publication status
sudo sakura-reports email-link status
```

and check that Semaphore and the next scheduled Sakura Ansible run work. The
controller stays at 1.1 with publication off; going below 1.1 is not
supported (release notes, known limits).

## Decisions the owner takes before installation

| # | Decision | Options and recommendation |
|---|---|---|
| 1 | Revision and window | `main` after PR #59, with green CI; a window outside the schedules' run times |
| 2 | Host name | a separate name for the viewer (not Semaphore's name, not a path under it); who creates the DNS record; internal only or also reachable from outside |
| 3 | Sign-in | recommended `local,oidc` (Keycloak for people, a local emergency account); Keycloak realm and issuer, the group that gets `sakura-reports-viewer`, recheck interval (default 5 minutes, 1 to 60) |
| 4 | Certificate | existing (for example wildcard), ACME (for example certbot, by whom and with which challenge), or internal CA; where the files are |
| 5 | Proxy | this host's Nginx directly, or an external proxy in front (then its addresses for `set_real_ip_from` and the firewall rule) |
| 6 | Loopback port | 8470 unless phase 1 shows it taken |
| 7 | Emergency local account | its name; where the password is kept and who can get it; how often it is tested (recommended: at every Keycloak change, and quarterly) |
| 8 | Other local accounts | none recommended when Keycloak is used; names if needed |
| 9 | Server snapshot | whether the infrastructure owner takes a snapshot before phase 2, in addition to the controller's backup |
| 10 | Real mail test | wait for the next scheduled run, or one manual run with `--mail` (which host or group; recipients get one extra message) |
| 11 | Viewer backups | where the copy of `backup.key` is kept; whether viewer backups (`/var/backups/sakura-reports`) are included in the server's backup |
| 12 | E-mail link | turned on in phase 10 right after the tests, or later |
| 13 | Report retention | unchanged (recommended); `sakura housekeeping` stays as it is now |
| 14 | Who does what | who runs the window, who is the Keycloak, DNS and certificate contact, who decides on withdrawal |
