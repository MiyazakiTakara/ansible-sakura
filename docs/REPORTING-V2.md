# Reporting framework for 1.0

## RF-01: additive versioned envelope and measurement identity

Keep the existing JSON report and callback events as the canonical storage.
New reports receive schema_version=2, report_id (the existing filename stem),
and unique run_id values within that report. Executed runs include playbook,
start/end timestamps, and expected_hosts when explicit scope was validated.
The stable identity of an operation measurement is (report_id, run_id, host,
event type); duplicate operation events are ambiguous, not last-write-wins.
Before/After application checks remain separate phase-tagged records.
Older reports have no schema version and remain readable without rewrite.
Legacy report IDs are filename stems; run IDs are derived from array order.
Missing historical scope or timestamps are unknown, not invented.

Both HTML email and terminal/TUI still use the existing renderers. Single-check
and existing daily emails retain their format; multi-operation views list each
execution separately. An explicit per-run scope permits checks for different
hosts without classifying unrelated hosts as missing measurements. Preserve
existing private file storage, delivery metadata and retention/retry policy.

## Scope of 1.0
- RF-01: versioned envelope, scoped measurements, backward compatibility.
- RF-02: explicit per-check registry, typed metric contracts and safe adapters.
- RF-03: deterministic assessment and findings (status separate from severity).
- RF-04: read-only multi-check profiles and one report per execution, with
  coverage checks, partial results and existing locking.
- RF-05: profiles in CLI/TUI and schedules; retain current email summaries.
- RF-06: migration/rollback, integration acceptance, documentation.

Do not schedule mutations, change existing timers or send additional mail by
default. Never persist raw Ansible output, secrets, or decrypted inventory.
A missing measurement is not success. No new DB or web service for 1.0.
Detailed authenticated web report views and links in email belong to 1.1.
Historical comparison/trends and advanced exports follow 1.2+.
Actual Apply/reboot acceptance at the Academy is deferred by owner decision.
