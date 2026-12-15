# Sakura Reports web viewer (issue #41)

A read-only, server-rendered viewer for published reports. **Stages 3 and 4:
the skeleton and local accounts.** It is not installed by `install.sh`, not
started by anything, and it **cannot start yet**: accounts exist from stage 4,
but signing in arrives in stage 5, and the viewer refuses to run without a
working sign-in method.

## Fail-closed rules

The viewer refuses to start, with exit status 2 and a one-line reason, when any
of these holds:

- the configuration file is missing, not TOML, a link, writable by group or
  others, or has an unknown key, or any value has the wrong type (every TOML
  type is tested for every setting; none crashes the start);
- `auth.methods` is missing or empty, or names a method that is not implemented.
  There is no anonymous mode;
- `listen.host` is not a loopback address. Only the HTTPS proxy (stage 11)
  publishes the viewer;
- `allowed_hosts` is empty, holds a wildcard anywhere, or holds anything but
  lower-case DNS names and IPv4 addresses (no ports, IPv6, trailing dots or
  duplicates);
- `publication_owner` or `publication_group` does not exist or is `root`;
- `data_dir` is not a normalised absolute path, or it and `publication_dir`
  are the same directory or one is inside the other;
- the viewer runs as root, as the publishing account, or outside the
  publication group;
- the publication directory or one of its parents fails the checks below.

Any other failure during start is a refusal too; only the exception type is
printed.

Configuration example:

```toml
publication_dir = "/var/lib/sakura/published"
publication_owner = "sakura"            # the account that publishes (controller)
publication_group = "sakura-reports"    # the group the viewer reads through
data_dir = "/var/lib/sakura-reports"     # the viewer's own data (accounts), mode 0700
allowed_hosts = ["reports.example.edu"]

[listen]
host = "127.0.0.1"
port = 8470

[auth]
methods = ["local"]

[security]
hsts = true
```

`create_app` also refuses to build an application without an authenticator.
An authenticator that fails is treated as a signed-out visitor.

## What it serves

| Path | Response |
|---|---|
| `/reports/<id>` | Signed out: 303 to `/login?next=...`. Signed in: the report summary. Malformed or unknown ID: 404. Removed by retention: 410. File failed validation: 500 "Report cannot be shown". Publication directory failed its checks: 503 "Reports unavailable". |
| `/reports` | Signed out: 303 to sign-in. Signed in: placeholder until the list (stage 7). |
| `/login` | Sign-in page (placeholder until stages 4 to 6). `next` keeps only `/reports` or `/reports/<valid id>`. |
| `/static/...` | Local CSS, IBM Plex fonts and the reviewed ECharts bundle, with their licences. No CDN. |
| `/healthz` | `ok`, for the service manager. |

No route returns report JSON: the OpenAPI schema and the docs pages are off.
Every response the application produces, including errors, routing errors
(404, 405, redirects), host rejections (400) and static files, carries a strict CSP
(`default-src 'none'`, same-origin `script-src` and `style-src`, no inline code,
`frame-ancestors 'none'`), `nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy: no-referrer`, a closed `Permissions-Policy` and the
cross-origin isolation headers. Pages are `Cache-Control: no-store`. HSTS is
sent only with `security.hsts = true`. The `Server` header is removed. Templates
are autoescaped, with `StrictUndefined`. Chart data (stage 8) is embedded as
`<script type="application/json">` by `json_script`, which escapes `<`, `>`,
`&`, U+2028 and U+2029.

Errors and logs: an exception that escapes a route becomes a fixed 500 page
with the same headers, produced by the outermost middleware. Only the
exception's type is logged, never its message or traceback, because either
could quote report data. Store entries name the report ID and a fixed reason.
Configuration errors quote no values, and the TOML decoder's message is
replaced by the line number. Uvicorn runs with `log_level = "warning"` and no
access log. Responses Uvicorn itself produces for malformed HTTP never reach
the application; the HTTPS proxy (stage 11) adds the headers there.

## Reading published reports

The ID is validated (`YYYYMMDDTHHMMSS-<12 hex>`) before any path is built.

The directory is checked at start and again on every request:

- reached through a path without links, and the same directory (device and
  inode) as at start, so a replaced directory is noticed;
- owned by `publication_owner`, group `publication_group`, readable and
  searchable by the group, with no group write and no access for others
  (`0750` or `2750`, as publication creates it);
- every parent owned by root or the publishing account and not writable by
  group or others, unless sticky;
- not writable by the viewer account, which must not own it or run as root.

Files are opened relative to the directory, without following links, and
must be:

- regular files with one link, owned by the publishing account and the
  publication group, with publication's mode `0640`, at most 16 MiB;
- unchanged while read (inode, size, times, links), with the name still
  pointing to the same file afterwards. A file that changes is read again, up
  to three times;
- UTF-8 JSON with no duplicate keys and no NaN or Infinity;
- `withheld` with exactly the seven keys of publication format 1 (`events`,
  `metrics`, `notes`, `findings_metric`, `titles`, `recommendations`,
  `policies`), each an integer from 0 to 10^9.

Then the file is projected again with
`sakura_report_publish.project(..., published=True)` and must come out
unchanged. Published mode accepts the markers publication writes for withheld
metrics (`suspected_secret`, `invalid`, `contract` and `unregistered`
operations events, and `invalid` or `unregistered` Before/After records), so
correctly censored reports stay readable. A marker must have publication's
exact shape and a reason consistent with the registry. The withheld counts
found again may not exceed those in the file. Publication itself never passes
`published=True`, so a producer cannot pass a marker off as withheld data.
Anything publication would refuse or withhold, such as an extra key, an
unregistered metric or a secret-like text, makes the file invalid.

Publication links a complete temporary file to the final name and then
removes the temporary name, so the file briefly has two links. The viewer
waits up to one second for that window to close. A second link that stays is
refused.

Trust boundary: a value that publication itself allows, written by the
publishing (controller) account, cannot be told apart from a genuine one. Only
that account can write to the directory, and the viewer refuses to run if it
can write there itself.

Retention (stage 11) will replace a removed report by an empty
`<id>.removed` marker; the viewer answers 410 for it.

## Local accounts (stage 4)

Accounts live in `<data_dir>/accounts.sqlite3` and are managed only with the
`sakura-reports` command, run as the viewer's service account:

```
sudo -u sakura-reports sakura_reports_web/sakura-reports user add NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user list
sudo -u sakura-reports sakura_reports_web/sakura-reports user passwd NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user disable NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user enable NAME
sudo -u sakura-reports sakura_reports_web/sakura-reports user delete NAME [--yes]
sudo -u sakura-reports sakura_reports_web/sakura-reports user audit [--limit 50]
```

`--config PATH` selects another configuration. The wrapper runs
`python -m sakura_reports_web.cli` from the viewer environment
(`SAKURA_REPORTS_VENV`, default `/opt/sakura-reports/venv`). Stage 11 installs
it as `sakura-reports`. Exit status: 0 done, 1 refused, 2 usage,
configuration or storage problem.

- **No default accounts.** There is no self-registration and no
  administration page. Every account has one right: reading published
  reports. The schema has no role column.
- **Account names:** 1 to 64 lower-case letters, digits, `.`, `_` or `-`,
  starting with a letter.
- **Passwords** are asked for twice on the terminal, without echo. They are
  never accepted as arguments, from a pipe or from the environment. An
  argument that looks like a password option is refused without being
  repeated, and usage errors never echo the command line. Without a terminal
  that can hide input, the command refuses.
- **Password policy** (NIST SP 800-63B; minimum length set by the owner):
  - 8 to 1024 printable characters after NFC normalisation; spaces and any
    script are allowed, so pass phrases and Unicode work;
  - not the account name and not the same few characters repeated;
  - not built only from entries of the local list
    `sakura_reports_web/common-passwords.txt`, parts of the account name and
    runs of digits, compared after NFKC normalisation, case folding and
    removal of spaces and punctuation. So `Password2024!`,
    `qwerty qwerty`, `Sakura-Reports-2026` and digits-only passwords are
    refused. The list is written for this project (no third-party list is
    copied) and needs no network;
  - no composition rules (character classes) and no periodic change.
- **Argon2id** (argon2-cffi): 64 MiB, 3 passes, parallelism 4, 16-byte salt,
  32-byte hash (RFC 9106, second recommended setting). Only the PHC string is
  stored.
- **Storage.** `data_dir` must be a real directory owned by the service
  account with mode `0700`, reached through a path without links. Every
  directory above it, up to `/`, must be owned by root or the service account
  and not writable by group or others (a sticky directory such as `/tmp` only
  when root owns it).
  The database and SQLite's `-wal`, `-shm` and `-journal` files must be
  regular files owned by the service account, mode `0600`, with one link.
  This is checked when the database opens and after every change, with umask
  `0077` while files are created. The command refuses to run as root.
  SQLite runs in WAL mode with `synchronous = FULL`, `secure_delete`,
  `trusted_schema = OFF` and STRICT tables. The database path is %-encoded in
  the SQLite URI, so `?`, `#` and `%` in it stay part of the path.
- **Schema check.** An existing database is used only when its tables,
  indexes, triggers and views are exactly those this version creates: the
  stored SQL is compared, not only `schema_version`. The schema is created
  inside one write transaction, so concurrent first opens create it once.
- **Transactions and audit.** Each change and its audit entry are written in
  one `BEGIN IMMEDIATE` transaction, so neither is ever stored without the
  other. Refused and cancelled attempts are audited too: unknown account,
  existing account, invalid name, password rejected, passwords differ,
  cancelled at a prompt, delete confirmation not matching, no terminal, and a
  password given as an argument. An entry holds the UTC time, the account
  that ran the command (plus the `sudo` caller), the action, the account
  name, the outcome and a fixed reason. It never holds a password or hash.
  `user audit [--limit N]` (1 to 1000, default 50) shows the newest entries.
  It opens the database read-only (`mode=ro`, `query_only`) and changes
  nothing.
- **Ending sessions (prepared for stage 5).** Each account has a
  `session_epoch`. A password change or a disable moves it forward, and a
  delete removes the account; IDs are never reused. A session will record
  `(user_id, session_epoch)` at sign-in, and `AccountStore.session_valid`
  rejects it after any of these changes. Re-enabling an account does not
  revive old sessions. `AccountStore.verify` does the same Argon2 work for
  every failure (unknown account, disabled account, wrong password), so
  timing does not reveal which accounts exist. It reads the account row
  again after Argon2id and succeeds only when the ID, name, hash and epoch
  are unchanged and the account is still enabled. It returns exactly that ID
  and epoch, so a password change, disable, delete or re-creation made during
  verification fails the sign-in.

## Environment and dependencies

```
sakura_reports_web/setup-venv.sh /opt/sakura-reports/venv          # production set
sakura_reports_web/setup-venv.sh /tmp/sakura-web --with-tests      # plus httpx for TestClient
/tmp/sakura-web/bin/python -m unittest discover -s tests_web -t .
```

The viewer has its own virtual environment (Python 3.12 or newer), installed
only from `requirements.lock` with `--require-hashes --no-deps`. Nothing is
added to the controller's Python. The direct dependencies are FastAPI 0.168.1,
Uvicorn 0.57.0, Jinja2 3.1.6 and argon2-cffi 25.1.0. The full lock, with its
reviewed licences:

| Package | Version | Licence |
|---|---|---|
| fastapi | 0.168.1 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| pydantic / pydantic-core | 2.14.4 / 2.50.5 | MIT |
| annotated-types, annotated-doc, typing-inspection | 0.8.0, 0.0.7, 0.4.5 | MIT |
| anyio | 4.16.0 | MIT |
| idna | 3.22 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| opentelemetry-api (required by FastAPI) | 1.46.1 | Apache-2.0 |
| uvicorn, click, h11 | 0.57.0, 8.5.1, 0.16.0 | BSD-3-Clause, BSD-3-Clause, MIT |
| jinja2, markupsafe | 3.1.6, 3.0.4 | BSD-3-Clause |
| argon2-cffi, argon2-cffi-bindings (stage 4) | 25.1.0, 26.2.0 | MIT |
| cffi, pycparser (via argon2-cffi-bindings) | 2.1.1, 3.12 | MIT-0, BSD-3-Clause |
| Test only: httpx, httpcore, certifi | 0.29.0, 1.0.9, 2026.11.20 | BSD-3-Clause, BSD-3-Clause, MPL-2.0 |

`tests_web` checks that every lock entry is pinned with hashes, that the
installed versions and licences match this list, and that the vendored ECharts
6.1.0 bundle and the IBM Plex fonts are byte-identical to the reviewed copies,
with their licences. CI (`.github/workflows/reports-web.yml`) builds the venv
from the lock, runs these tests, and runs `pip-audit` 2.10.1 in strict mode on
both locks. No known vulnerability was reported on 15 December 2026.

To update a dependency, edit `requirements.in`, run the `uv pip compile`
command in its header, review the licence table and the audit, and update
`AssetAndDependencyTests.LICENCES`.
