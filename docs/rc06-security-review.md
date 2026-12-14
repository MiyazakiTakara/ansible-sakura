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
| SEC-02 | P1 | Custom unit ownership was checked by a marker alone; activation did not verify active/enabled state or restore the original unit pair on failure. | Addressed in RC-06b: canonical unit pair and effective systemd metadata checks, activation verification and rollback; Merged via #39 at 7d5c574; both CI workflows passed. |
| SEC-03 | P1 | Custom activation revalidated job and host aliases but not effective host variables, Ansible config and automation key after testing. | Addressed in RC-06b: compare configuration and digests before and after the unattended test, require exact successful coverage; Merged via #39 at 7d5c574; both CI workflows passed. |
| SEC-04 | P1 | Guarded update did not check effective systemd fragment paths/drop-ins or verify all restored timer states. | Addressed in RC-06c: validate canonical pairs and effective unit metadata before pausing; compare file fingerprints and active/enabled state after restoration; attempt each timer independently. Merged via #40 at d6e4299; both CI workflows passed. |
| SEC-05 | P2 | Backup activation did not restore prior state if enable or final state verification failed. | Addressed in RC-06c: verify configuration/activation/disable, restore previous timer state or prior configuration, fail explicitly if rollback cannot be verified. Merged via #40 at d6e4299; both CI workflows passed. |
| SEC-06 | P2 | Private state and runner locks did not uniformly reject hard links or enforce ownership/type/mode. | Addressed in RC-06d: descriptor-based checks for JSON and runner lock, strict automation/Vault key validation and ciphertext validation before decrypting. CI pending. |
| SEC-07 | P2 | Scheduled jobs can contend for the nonblocking runner lock. | RC-06b–d: 90-second bounded waits for scheduled daily/custom/backup runners and housekeeping; revalidate saved single-playbook job after acquiring the lock. CI pending. Residual long-collision limit requires operator acceptance; no durable queue or blind replay. |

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


## Guarded update and backup restoration limits

RC-06c acquires the runner lock before pausing timers. A running service
blocks the update rather than being interrupted. Scheduled runners can wait
for up to 90 seconds to acquire the execution lock, including after a
persistent timer starts. A longer collision still produces an explicit
failure; this does not implement a durable queue or retry policy.

If a timer cannot be verified after a fast-forward, the command exits with
an error naming the affected units. It does not claim that code was rolled
back or overwrite foreign systemd changes. Other originally active timers
are still restarted when their identities are verified. Disabled timers
remain disabled. Failed or unsupported pre-existing timer states require
manual review. Backups and the original revision remain available for
recovery. A verified pre-update backup is not an automatic code rollback.

The unit checks cover managed unit files discovered in the controller user's
systemd directory, under the trusted single-controller model; manual external
unit edits and systemd commands are not serialized by Sakura.


## Final security acceptance

RC-06d does not protect against a malicious controller owner or root, a
compromised repository or arbitrary external changes to inventory/systemd.
The private file checks fail closed rather than repairing unsafe files
or deleting locks. Existing unsafe or hardlinked files require operator
inspection. Saved scheduled jobs recheck their definition after waiting
for the execution lock; a changed job must not run with the stale target.

The bounded wait deliberately does not implement a persistent scheduler
queue. A collision longer than 90 seconds can cause a scheduled invocation
or post-run housekeeping to fail. The saved report remains if housekeeping
fails; do not rerun diagnostics merely to repeat housekeeping. Use spaced
schedules, inspect unit logs, and retry only the intended safe operation.
The operator must explicitly accept this residual limitation before release.

See [administrator guide](administrator-guide.md) for the final production
acceptance procedure, security boundaries and incident handling. The code
review and isolated tests do not establish production runtime acceptance.
