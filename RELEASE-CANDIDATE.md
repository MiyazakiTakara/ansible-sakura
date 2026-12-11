# Sakura Ansible — release candidate checklist

## Release status

The controller is a Linux-only, local TUI/CLI for trusted administrators and a trusted repository. The candidate must pass the complete GitHub CI suite, including the installed-controller test. Do not label it stable 1.0 until the real-controller acceptance items below are complete. No production rollout or mutating playbook is part of the CI suite.

## Focused security review

| Finding | Mitigation in this candidate |
|---|---|
| A hostname colliding with an inventory group could broaden an ad-hoc access test | Reject host/group collisions (including child group names), validate the exact one-host scope before ping and sudo |
| Inventory edits and scheduled execution could interleave | TUI and CLI inventory mutations/access tests share the existing job lock; local settings writes and custom job edits use the same lock |
| TUI removal could discard Vault or leave a host-specific job referencing a removed alias | Align TUI with CLI removal: preserve host_vars and reject direct saved schedule references for removal or rename |
| Vault/backup paths could be redirected or have unsafe permissions | Refuse symlink backup directories, unsafe directory ownership/write permissions and insecure Vault ciphertext files |
| A schedule could change while its unattended test was running | Recheck the stored definition and exact selected host set before installing its units |
| Two operation status strings were rejected by the deliberately restrictive report callback | Use supported punctuation; keep the callback's existing filtering |

This is a focused code review and regression-test effort, not an independent penetration test or a claim that every possible attack path is covered.

## Trust boundaries and remaining limitations

- The controller account, repository, inventory, Ansible configuration and installed plugins are trusted. A compromised controller can access the Vault key and SSH credentials and execute arbitrary trusted playbook code.
- Ansible Vault protects secrets at rest; the local key is needed by unattended runs. Back up the key separately from encrypted data, protect both and review older backups for legacy plaintext secrets.
- SSH host identity must be verified out of band. Unknown fingerprints are not trusted automatically. CLI registration requires an already authorized SSH public key; the TUI can bootstrap key access.
- The lock coordinates Sakura processes, not external editors, external Ansible processes or filesystem modifications by the same OS account. A long edit session can block a scheduled run. There is no distributed lock or transactional remote rollback.
- Group schedules follow inventory membership. Recheck scope when regrouping hosts. Direct host references prevent renaming/removal, but external playbooks and inventory variables can still reference old names.
- The preflight gate covers only explicitly configured diagnostics. A passing check cannot establish complete application functionality or discover every critical service. Apply uses a single host; direct Ansible invocation and arbitrary custom playbooks are outside the guard. No automatic rollback.
- SMTP retry is best effort, limited to failures before message submission and configured policy. Delivery after submission may be uncertain. Retention and retries are opt-in. Failed deliveries are retained.
- Python/Ansible dependencies and GitHub Actions remain part of the supply chain. Review their versions and security updates separately. A syntax check does not prove a playbook is safe to apply.

## Automated acceptance

CI includes unit and regression tests, actual Ansible inventory parsing and read-only localhost execution, actual Vault encryption/decryption, and syntax validation of all repository playbooks. The installed-controller integration exercises the installer in a disposable home, launcher from a directory containing spaces, local inventory, Bash completion, parameter storage, blocked preflight, read-only diagnostics and report storage, and migration of a synthetic SMTP credential. Real SSH registration, production SMTP, systemd user timer execution, and package mutation are not simulated as successful production acceptance.

## Install / upgrade

For a fresh Linux controller, follow the README prerequisites and run the installer as the non-root Ansible user. For an existing installation, review changes and use the existing `sakura-update` launcher. Preserve the working inventory, host_vars, reports, settings, and separately protected Vault key; never put these or private keys in the repository. No existing timer is enabled merely by updating code. Review retained host_vars before reusing a removed alias.

## Real-controller acceptance (deferred)

- [ ] Verify the repository revision and local controller checks, including permissions and actual SSH/sudo access.
- [ ] Exercise discovery and the newly added application diagnostics, verify intended endpoints, TLS and services, and independently establish LibreNMS poller freshness.
- [ ] Test one new diagnostic schedule (disabled creation, manual execution, unattended test, actual timer delivery and disable/remove). Review existing timers and overlapping runs.
- [ ] Migrate the real SMTP credential, verify delivery to the intended recipients and test bounded retry in a controlled environment. Opt in to retention only after reviewing preview and backups.
- [ ] Add/edit/test/remove a disposable SSH host through CLI and TUI; verify fingerprint, Vault and inventory backup/restore. Do not use a production host for destructive tests.
- [ ] Test blocked preflight, successful update/reboot and failure after maintenance on a disposable VM with a recovery path. Do not run Apply on production to establish initial acceptance.
- [ ] Confirm upgrade and rollback procedure in the lab; document the final acceptance results and publish a stable release only after approval.

No production tests are required to develop or review this candidate. They are required before calling the release stable.


## Reporting framework acceptance

RF-01 through RF-05 were merged; the RF-06 audit adds an installed
pre-framework upgrade/rollback test and tighter completeness checks for
scheduled base diagnostics. See docs/REPORTING-V2.md for the upgrade and
rollback procedure, including the requirement to archive new profile jobs
before restoring pre-framework state.

Prior real-controller evidence (11 December 2026, revision 8a399ef):
the SMTP Vault migration was completed, the OOM report was received by mail,
and a new OOM job passed an unattended activation test and actual manual
systemd service execution (exit 0, OK/Sent). The previous daily timer ran
before the migration; a subsequent actual timer-triggered composite run
has not been verified. Five Linux hosts passed SSH/sudo; application
readiness was incomplete for LibreNMS, and Semaphore HTTP was not configured.
These results do not validate the new framework on the real controller.

Remaining before 1.0: controller upgrade and actual profile/report review,
interactive TUI acceptance, configuration backup/restore mechanism and final
release review. The owner deferred real package installation and restart
testing at the Academy. Those operations must not be reported as tested or
automatically executed. The final release decision must explicitly disclose
that limitation. No detailed web panel or report links before 1.0.


## Unattended registration regression

Real-controller RF-06 acceptance on eight Linux hosts found that three
recent registrations had interactive access only. The scheduled OOM audit
failed SSH on those hosts despite a successful manual profile. Authorizing
the existing dedicated public key fixed the actual systemd service (exit 0,
all eight hosts measured). The new registration gate uses the same
unattended SSH options as scheduled reports; public key enrollment is
explicitly covered by the registration confirmation. No timer changes,
key rotation or changes to sshd/sudoers are performed.


## Controller snapshot and recovery

The controller backup feature uses a private, allowlisted snapshot and
verified manifest. It deliberately restores into a new working directory:
activation, key recovery, systemd review and launcher switching are separate
administrator actions. Existing timers are paused only for the guarded
code update; a running report blocks the update. A local snapshot is not
a substitute for an off-host backup. Real-controller recovery and TUI
interaction remain acceptance checks before the stable release.
