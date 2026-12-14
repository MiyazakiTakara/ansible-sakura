# RC-06 security review

Baseline: 31f5d2a7b872833e3c24af77de6de6299012f39a (RC-05 merged).
Scope: local Linux controller, trusted repository and inventory, non-root
operator, SSH enrollment, Vault, scheduled reporting, backups and guarded
updates. This is a source review, not a penetration test or certification.

## Reviewed controls

- SSH: unattended execution disables agent selection and multiplexing and
  requires host-key checking. Enrollment pins the reviewed host identity and
  appends a restricted public key without changing sshd or sudo configuration.
  Existing authorization entries are retained.
- Secrets: SMTP Vault encryption is verified by decryption before writing.
  The private Vault key is checked for ownership and mode. Legacy plaintext
  SMTP settings remain readable for migration; migrate before routine use.
- Maintenance: manual execution has explicit APPLY gates and scoped
  application diagnostics before protected operations. Application readiness
  is not inferred solely from systemd status.
- Recovery: snapshots verify file hashes and enforce file ownership and
  permissions; recovery uses a new directory and the matching repository
  revision. Keys are deliberately outside the backup. The backup is not a
  fully encrypted or off-site disaster-recovery solution.
- Daily timer: exact unit contents, scope and configuration are checked;
  previous unit contents and timer state are restored on activation failure.

## Findings and disposition

| ID | Priority | Finding | Disposition |
| --- | --- | --- | --- |
| SEC-01 | P1 | Custom and backup timer activation releases the runner lock before systemctl enable. Guarded update also pauses timers outside that lock. Concurrent Sakura lifecycle operations can interfere. | Addressed in the first RC-06 patch by an independent per-controller lifecycle lock. Merged at 1741301; both CI workflows passed. |
| SEC-02 | P1 | Custom unit ownership was checked by a marker alone; activation did not verify active/enabled state or restore the original unit pair on failure. | Addressed in RC-06b: canonical unit pair and effective systemd metadata checks, activation verification and rollback; CI pending. |
| SEC-03 | P1 | Custom activation revalidated job and host aliases but not effective host variables, Ansible config and automation key after testing. | Addressed in RC-06b: compare configuration and digests before and after the unattended test, require exact successful coverage; CI pending. |
| SEC-04 | P1 | Guarded update validates service inactivity and managed unit markers but does not check effective systemd fragment paths/drop-ins or verify all restored timer states. | Open: validate effective units and post-restore states. |
| SEC-05 | P2 | Backup activation does not restore prior state if enable or final state verification fails. | Open: preserve prior enabled/active state and verify rollback. |
| SEC-06 | P2 | Private state reads check type, owner and permission bits but do not uniformly reject hard links. Controller runner lock also lacks a regular-file/owner check. | Open: align private-file and lock validation, with compatibility tests. |
| SEC-07 | P2 | Scheduled jobs can contend for the nonblocking runner lock. | Partially addressed in RC-06b: custom scheduled runners wait up to 90 seconds, matching daily runners. Backup and broader collision handling remain open. |

## Coordination design

Lifecycle operations take lifecycle.lock before run.lock. The lifecycle lock
is held through timer installation, activation, rollback and update timer
restoration. Ordinary scheduled executions do not acquire it, so they can
start when a persistent timer fires. The existing runner lock still serializes
execution and state mutations. The new lock is private, not followed through
symlinks, and is not part of backup or recovery data.

This lock applies to a single Sakura working directory. It does not prevent
manual systemctl commands, external editors or a second controller using
the same account. Use one controller per dedicated Unix user; do not modify
managed units outside Sakura during operations. Cross-controller isolation
and tampering by the trusted Unix user are outside this first patch.

## Release gate

No 1.0 RC tag until P1 findings are resolved and tested, P2 findings are
resolved or explicitly accepted with documented operational limits, and
operator documentation is reviewed. CI and production acceptance are
separate. No production changes were made by the audit.
