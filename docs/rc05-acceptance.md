# RC-05: Release acceptance

This gate covers the installed Linux CLI and curses console before tagging 1.0.
Use disposable controller data. Do not run destructive playbooks or simulate
systemd failure against an existing controller.

## Automated gates

| Gate | Evidence |
| --- | --- |
| Python and playbook syntax | Check workflow |
| Unit and regression tests | Check workflow: unittest discovery |
| Fresh non-root installation, empty inventory, idempotent reinstall | Check workflow: Installed console acceptance (real PTY) |
| Keyboard navigation at 120x30, 80x24 and 40x12 | Real PTY acceptance |
| Terminal below minimum, resize, confirmation cancellation | Real PTY acceptance |
| Manual report cancellation and preserved inventory | Real PTY acceptance |
| Damaged report and configuration error recovery | Real PTY acceptance |
| Local Ansible execution, encrypted SMTP settings, profiles, saved schedules, backup and isolated restore | InstalledControllerTests / Isolated controller lab |
| Upgrade from pre-report-framework installation and rollback | Reporting upgrade and rollback |
| Scope and activation failure handling | Daily schedule and release integration tests |

Run the real PTY gate only as a non-root disposable GitHub runner. It uses
pexpect 4.9.0 and pyte 0.8.2 for terminal input and screen assertions. A
failed assertion reports the rendered terminal, not the environment or keys.

## Production acceptance already observed

- RC-01: cancellation and confirmation behavior accepted by operator.
- RC-02: legacy history, diagnostics and explicit SMTP result accepted.
- RC-03: daily schedule reapplied successfully at 06:30 Europe/Warsaw.
- RC-04: CLI help, local history time, live task progress and successful
  reactivation accepted at revision 23ee9ba.
- Guarded updates restored existing active timers and verified snapshots.

## Remaining limits

The PTY test does not run SSH onboarding, real SMTP delivery, live systemd
activation failures or destructive maintenance. Its controller has no
production hosts or credentials. Existing integration and operator evidence
are separate from the new PTY gate. Review actual workflow results rather
than treating this checklist as proof of passing tests.

RC-06 must address remaining security findings, including custom timer
activation and guarded update coordination, and publish operator documentation
before the release candidate is tagged.
