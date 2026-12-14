# Writing playbooks for Sakura reporting

This guide is for anyone adding a playbook whose results should appear in
e-mail reports and the report viewer (issue #41).

A typical playbook needs three changes and no web code:

1. the playbook file in `playbooks/`;
2. one `operation(...)` entry in `sakura_report_registry.py`;
3. synthetic fixtures for its tests.

The registry is the single source of field definitions, presentation and
contract versions. Thresholds live in `sakura_report_rules.py` as named
policies.

## 1. The operation event

The playbook ends with one task named `Sakura operations result` per host. Its
`msg` is exactly:

```yaml
- name: Sakura operations result
  ansible.builtin.debug:
    msg:
      status: "{{ result_status }}"      # OK, NA, UNKNOWN, WARNING or ERROR
      metrics:
        Queue depth: "{{ queue_depth | int }}"
        Heap used percent: "{{ heap_percent | float }}"
        Role: "{{ role }}"
```

| Status | Meaning |
|---|---|
| `OK` | Measured, and the required fields are present. Not a judgement that all is well. |
| `NA` | The check does not apply to this host. Not an error. |
| `UNKNOWN` | Could not measure (missing setting, unavailable data). Never a guess. |
| `WARNING` | The producer saw something to review. |
| `ERROR` | The check itself failed. |

The callback keeps only this structure. Every event is validated against the
registry when it is collected, and again when it is published. An event with
an unknown key, a wrong type or an invalid value is rejected as a whole: it is
never partly kept, and its values are never logged.

## 2. Registering fields

```python
operation("redis-diagnostyka", "application",
          counts=("Connected clients", "Used memory bytes"),
          percents=("Memory used percent",),
          texts=("Role",),
          decimals=("Fragmentation ratio",),
          enums={"Persistence": ("rdb", "aof", "none")},
          patterns=((r"Keyspace db[0-9]{1,2} keys", "count"),),
          required=("Connected clients", "Memory used percent", "Role"),
          scheduled=())
```

| Kind (argument) | Accepts |
|---|---|
| `count` (`counts`) | Integer 0 to 10^18 |
| `integer` (`signed`) | Integer, may be negative |
| `percent` (`percents`) | Number 0 to 100 |
| `decimal` (`decimals`) | Finite number, no NaN or infinity |
| `bool` (`flags`) | `true` or `false` |
| `text` (`texts`) | At most 350 characters from `[A-Za-z0-9_./ @:+,%()[]*?~-]` |
| `texts` (`lists`) | Up to 250 such texts |
| `ports` (`ports`) | Up to 250 port numbers |
| `ip` (`ips`) | IPv4 or IPv6 address, without a zone ID |
| `version` (`versions`) | A version string such as `1:2.3.4-1ubuntu0.1` |
| `timestamp` (`timestamps`) | ISO 8601 with a time-zone offset, not in the future |
| `enum` (`enums`) | One of the values declared for the field |

- **Keys.** Use plain English keys and put the unit in the key when it helps
  (`Archive bytes`, `Uptime seconds`), so the kind-based defaults pick the
  right unit even without a display block.
- **Dynamic keys.** Paths, endpoints and unit names go through `patterns`:
  one regular expression per family of keys. Keep each pattern tight.
- **Required fields.** `required` lists the fields an `OK` result must
  contain. Return `UNKNOWN` instead of `OK` when one cannot be measured.

### Never emit

- Secrets, tokens, keys, passwords, connection strings or anything read from
  Ansible Vault.
- Raw command output, log lines, stack traces, configuration file content,
  or anything a `no_log` task saw.
- Personal data beyond account names the check is about.

Publication also screens text values for credential-shaped content and
withholds the whole event when it finds some. That screening is a safety net,
not permission to emit such data.

## 3. Versioning the contract

The `operation(...)` entry is contract version 1 and is never edited once
reports exist. Every run, and every Before/After application check, stores the
`metric_contract_version` it was validated against. Publication, the rules and
the viewer resolve each measurement with the contract of its own version, and
refuse versions this code does not know.

A later version is a `Revision` that lists what changes relative to the
previous version:

```python
operation("redis-diagnostyka", "application", ...,
          revisions={2: Revision(
              add=(("Evicted keys", "count"), ("Role", "enum")),
              retire=("Blocked clients",),
              add_patterns=((r"Keys in db[0-9]{1,2} percent", "percent"),),
              retire_patterns=(r"Keys in db[0-9]{1,2}",),
              required=("Used memory bytes", "Evicted keys"),
              choices=(("Role", ("master", "replica")),))})
```

- **Raise `VERSION`** in the registry when any check gains a revision. A
  revision for a version above `VERSION` fails the self-check.
- **Adding a field or pattern:** `add` or `add_patterns`.
- **Removing one:** `retire` or `retire_patterns`. Older reports still
  validate and display, because the `display` block covers every version.
- **Changing a dynamic pattern:** retire the old pattern and add the new one
  in the same revision.
- **Required fields:** `required` replaces the whole required set. Retiring a
  required field without a new `required` set fails the self-check.
- **Enum values:** `choices` replaces the allowed values of an enum field.
- **Changing a kind** is not allowed, for fields or patterns. Use a new key.

`tests/data/metric-contract-v1.json` is the snapshot of contract version 1, and
a test fails if version 1 changes. Add a snapshot for each new version.
`tests/test_reporting_contracts.py` simulates a full transition from version 1
to versions 2 and 3; use it as the model for a real one.

## 4. Presentation: the `display` block

Without a `display` block the viewer still shows the playbook. Every field gets
a label equal to its key and a unit from its kind or key suffix, and charts
are neutral (no bands, no warning colours). Add a block to choose labels,
units, statistics and charts:

```python
operation("redis-diagnostyka", "application", ...,
          display=display("Redis", {
              "Connected clients": Field("Connected clients", "count", noun="clients"),
              "Used memory bytes": Field("Used memory", "bytes"),
              "Memory used percent": Field("Memory used", "percent", policy="memory"),
              "Role": Field("Role", "text"),
              "Persistence": Field("Persistence", "status",
                                   labels=(("rdb", "Snapshots"), ("aof", "Append-only file"))),
              r"Keyspace db[0-9]{1,2} keys": Field("Keys in db{match}", "count"),
          },
          stats=(("Memory used percent", "max"), ("Memory used percent", "above"),
                 ("Connected clients", "sum")),
          charts=(Chart("bullet", "Memory used percent", "Is Redis memory within the thresholds?"),
                  Chart("bar", "Connected clients", "How many clients does each host have?"))))
```

All declarations use closed vocabularies:

- **Units** (`sakura_report_registry.UNITS`): `percent`, `bytes`, `KiB`,
  `MiB`, `GiB`, `ms`, `s`, `min`, `h`, `d`, `days_remaining`, `celsius`,
  `B/s`, `bit/s`, `Hz`, `count`, `per_s`, `per_min`, `iops`, `load`,
  `points`, `version`, `timestamp`, `text`, `list`, `bool`, `status`, `ip`,
  `port`, `endpoint`.
  - Each unit lists the kinds it accepts, the statistics that make sense
    (`min`, `max`, `mean`, `sum`, `above`, `earliest`, `latest`, `count`,
    `count_true`, `count_false`, `count_by_value`, `distinct`) and the
    charts it allows.
  - Capacity, duration, throughput and frequency scale automatically, with
    one unit per column and axis.
- **Formats:** `auto` (the unit's default), `exact` (no scaling) and `mono`
  (monospace, only for text-like units).
- **Charts:** `bar`, `stacked`, `bullet`, `histogram`, `heatmap`, `scatter`,
  `state`, as allowed by the unit. At most 6 charts per check. Each chart
  asks a question, which becomes its title and must end with `?`.
- **Labels:** at most 80 characters from `[A-Za-z0-9 _./%()+,:-]`. A pattern
  label may use `{match}` (the variable part of the key) or `{key}`.

A display block can add presentation only. It cannot widen validation, add
fields, change schedules or grant execution rights.

## 5. Thresholds, findings and recommendations

A unit never implies a threshold, a direction or a colour. Thresholds come
only from a policy declared in `sakura_report_rules.py`:

```python
Policy("redis_memory", "percent", "higher_is_worse", 80, 95, None, "redis.memory",
       "Redis memory above threshold",
       "Review Redis maxmemory, eviction policy and key growth before changing limits.")
```

- **Direction:** `higher_is_worse` (levels rise strictly), `lower_is_worse`
  (levels fall strictly, such as days until expiry) or `outside_range` (levels
  are `(low, high)` ranges of acceptable values; warning must lie inside high,
  and high inside critical).
- **Validity.** `warning` and `high` are required. Percent levels stay within
  0 to 100. The self-check rejects any other policy, and at run time an
  invalid policy is ignored (logged without data), so its fields stay neutral.
- **Severity:** `warning` gives a medium finding, `high` a high one, and the
  optional `critical` level a critical one.
- **Recommendations** are fixed, deterministic text. They never contain
  commands and never suggest automatic remediation.
- **Use.** A field uses a policy with `Field(..., policy="redis_memory")`. The
  policy's unit must equal the field's unit.
- **Rules version.** Adding or changing a policy changes assessments, so
  raise `VERSION` in the rules module. Each saved assessment records the
  policies it applied with their levels and the fields they applied to, and
  saved assessments are never recalculated. `policy_for()` reads levels for a
  saved report only from what it stored, so later changes never alter it.

Every registered check also gets the generic findings with no extra code:

- `check.error` and `check.warning` from the producer status;
- `measurement.incomplete` for `UNKNOWN`;
- `measurement.missing_or_ambiguous`, and `execution.*` for unreachable hosts
  and failed runs.

## 6. Checklist

- [ ] The playbook is read-only, or goes through the controlled-operation
      review. The registry grants no execution rights.
- [ ] The `operation(...)` entry declares every key the playbook can emit,
      and `required` matches the `OK` case.
- [ ] `python -m unittest tests.test_reporting_registry tests.test_reporting_presentation`
      passes. The self-check (`sakura_report_rules.self_check()`) returns no
      errors.
- [ ] Tests with synthetic events cover `OK`, `NA`, `UNKNOWN`, an
      unreachable host and, for each policy, a value on each side of every
      level.
- [ ] No route, template or JavaScript file was changed.
- [ ] A screenshot of the check in the viewer in both themes, from stage 9
      onwards.

## 7. Synthetic fixtures

The review fixtures in `design/sakura-reports/fixtures/` are historical
reports saved with rules v3, and the compatibility tests depend on that.
Do not regenerate them with newer rules. Add new synthetic reports for new
playbooks instead.
