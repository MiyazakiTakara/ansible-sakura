# Sakura Reports 1.1: withdrawing a deployment

How to take Sakura Reports back, partly or fully, without touching what
Sakura Ansible does. Choose the smallest level that solves the problem. Every
level keeps the stored reports, the schedules, SMTP settings and every other
controller setting.

The levels were exercised in the systemd lab (`tests/reports_ops_lab/`:
steps 11, 12, 16, 17 and 22); none has been run on the production
controller.

| Level | When | Users see | E-mail | Reversible with |
|---|---|---|---|---|
| 1. E-mail link off | the link misleads or the viewer is unreliable | the viewer still works | exactly as before 1.1 | `email-link on` |
| 2. Back to the previous viewer release | a viewer update misbehaves | the previous release | unchanged | `rollback` again |
| 3. Viewer off | the viewer must not be reachable | 502 from the proxy | exactly as before 1.1 | `start` |
| 4. Viewer removed | Sakura Reports is withdrawn | nothing | exactly as before 1.1 | `install` (data kept) |
| 5. Viewer removed with its data | Sakura Reports is withdrawn for good | nothing | exactly as before 1.1 | `install`, then `restore` |

"Exactly as before 1.1": with publication and the link off, Sakura Ansible
sends the same messages as before stage 10 (tested byte for byte in
`tests/test_report_link.py`).

## 1. Only the e-mail link off

```bash
sudo sakura-reports email-link off
sudo sakura-reports email-link status
```

The next messages have no link. Reports are still published and the viewer
still works. `start` and `install` keep the link off, because the choice is
recorded in `/etc/sakura-reports/install.json`. Links in messages already
sent still lead to sign-in and the report.

## 2. Back to the previous viewer release

`update` already rolls back by itself when the new release fails. To go back
by hand:

```bash
sudo sakura-reports status          # current and previous release
sudo sakura-reports rollback
```

If the accounts database now has a newer schema than the previous release
supports, rollback refuses and names the backup made before the update:

```bash
sudo sakura-reports rollback --with-backup 20261216T115210-3601c97d
```

That backup's accounts come back (a backup of the current state is made
first); account changes since the update are lost and everyone signs in
again. Run `rollback` again to return to the newer release.

## 3. Viewer off, everything kept

```bash
sudo sakura-reports disable
```

Stops the service, disables it at boot, and turns publication and the e-mail
link off for the controller. Published files, accounts, configuration and
backups stay. The proxy answers 502 for the domain; take the Nginx site out as
well if users should get nothing:

```bash
sudo rm /etc/nginx/sites-enabled/sakura-reports.conf
sudo nginx -t && sudo systemctl reload nginx
```

Back: `sudo sakura-reports start` (publication, and the link if it was on, come
back after the health check), and put the Nginx link back.

`sudo sakura-reports stop` only stops the service until the next boot or
`start`; publication and the link stay on, so messages keep links that lead
to an unavailable page. Use `disable` for anything longer than a restart.

## 4. Viewer removed, data kept

```bash
sudo sakura-reports uninstall --confirm UNINSTALL
```

Makes a final backup, turns publication and the link off, removes the unit,
`/usr/local/bin/sakura-reports` and `/opt/sakura-reports`. Keeps
`/etc/sakura-reports`, the accounts database, the publication directory,
backups and the backup key. Remove the Nginx site as in level 3.

Back: install again with the same options (deployment guide, step 5); it picks
up the kept configuration and accounts.

If the accounts database is damaged, the final backup is refused; uninstall
with `--no-backup` after keeping a copy of the damaged file if it matters.

## 5. Viewer removed with its data

```bash
sudo sakura-reports backup
sudo sakura-reports uninstall --confirm UNINSTALL --purge
```

Also removes the configuration (except `backup.key`), the accounts database
and the `sakura-reports` account. The backups and the key are always kept;
delete them yourself only when they are no longer needed:

```bash
sudo ls /var/backups/sakura-reports
```

The publication directory stays, owned by the controller. Its published
copies are derived data and can be removed by the controller account when the
viewer is gone for good.

## The controller after a withdrawal

Levels 1 to 5 leave Sakura Ansible at the 1.1 revision with publication off.
In that state it behaves as before stage 1: `save_report` writes nothing
else, and messages have no link (regression tests of stages 1, 10 and 11).
There is no need to downgrade the controller.

Downgrading the controller's code to a revision before 1.1 has not been
tested for this release. If the owner requires it, treat it as a separate
change: restore the controller backup made in deployment step 2 by the
administrator guide's backup and recovery procedure, after levels 4 or 5.
The 1.1 files in `.sakura-automation/` (`publish.json`, `report-link.json`,
`publication-removed.json` and its queue) are ignored by older revisions.

## Checks after any level

```bash
sakura status
sakura publication status
sudo sakura-reports email-link status
```

and the next scheduled Sakura Ansible job saves its report and sends its
message as expected.
