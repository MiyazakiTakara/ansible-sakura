# Sakura Reports web viewer (issue #41)

A read-only, server-rendered viewer for published reports. **Stage 3: the
skeleton.** It is not installed by `install.sh`, not started by anything, and
it **cannot start yet**: no sign-in method exists until stages 4 to 6, and the
viewer refuses to run without one.

## Fail-closed rules

The viewer refuses to start, with exit status 2 and a one-line reason, when any
of these holds:

- the configuration file is missing, not TOML, a link, writable by group or
  others, or has an unknown key;
- `auth.methods` is missing or empty, or names a method that is not implemented.
  There is no anonymous mode;
- `listen.host` is not a loopback address. Only the HTTPS proxy (stage 11)
  publishes the viewer;
- `allowed_hosts` is empty or holds a wildcard;
- the publication directory is not a real absolute directory, is writable by
  others, or is writable by the viewer account itself.

`create_app` also refuses to build an application without an authenticator.
An authenticator that fails is treated as a signed-out visitor.

## What it serves

| Path | Response |
|---|---|
| `/reports/<id>` | Signed out: 303 to `/login?next=...`. Signed in: the report summary. Malformed or unknown ID: 404. Removed by retention: 410. File failed validation: 500 "Report cannot be shown". |
| `/reports` | Signed out: 303 to sign-in. Signed in: placeholder until the list (stage 7). |
| `/login` | Sign-in page (placeholder until stages 4 to 6). `next` keeps only `/reports` or `/reports/<valid id>`. |
| `/static/...` | Local CSS, IBM Plex fonts and the reviewed ECharts bundle, with their licences. No CDN. |
| `/healthz` | `ok`, for the service manager. |

No route returns report JSON: the OpenAPI schema and the docs pages are off.
Every response, errors and static files included, carries a strict CSP
(`default-src 'none'`, same-origin `script-src` and `style-src`, no inline code,
`frame-ancestors 'none'`), `nosniff`, `X-Frame-Options: DENY`,
`Referrer-Policy: no-referrer`, a closed `Permissions-Policy` and the
cross-origin isolation headers. Pages are `Cache-Control: no-store`. HSTS is
sent only with `security.hsts = true`. The `Server` header is removed. Templates
are autoescaped, with `StrictUndefined`. Chart data (stage 8) is embedded as
`<script type="application/json">` by `json_script`, which escapes `<`, `>`,
`&`, U+2028 and U+2029.

## Reading published reports

The ID is validated (`YYYYMMDDTHHMMSS-<12 hex>`) before any path is built.
Files are opened relative to the directory, without following links, and must
be regular files with one link, at most 16 MiB, and not writable by group or
others. The JSON must be UTF-8, with no duplicate keys and no NaN or Infinity.
Then the file is projected again with `sakura_report_publish.project`, which is
idempotent, and must come out unchanged. Anything publication would refuse or
withhold, such as an extra key, an unregistered metric or a secret-like text,
makes the file invalid.

Trust boundary: a value that publication itself allows, written by the
publishing (controller) account, cannot be told apart from a genuine one. Only
that account can write to the directory, and the viewer refuses to run if it
can write there itself.

Retention (stage 11) will replace a removed report by an empty
`<id>.removed` marker; the viewer answers 410 for it.

## Environment and dependencies

```
sakura_reports_web/setup-venv.sh /opt/sakura-reports/venv          # production set
sakura_reports_web/setup-venv.sh /tmp/sakura-web --with-tests      # plus httpx for TestClient
/tmp/sakura-web/bin/python -m unittest discover -s tests_web -t .
```

The viewer has its own virtual environment (Python 3.12 or newer), installed
only from `requirements.lock` with `--require-hashes --no-deps`. Nothing is
added to the controller's Python. The direct dependencies are FastAPI 0.168.1,
Uvicorn 0.57.0 and Jinja2 3.1.6. The full lock, with its reviewed licences:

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
