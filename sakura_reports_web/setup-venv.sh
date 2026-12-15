#!/usr/bin/env bash
# Create the viewer's own virtual environment from the hash-pinned lock.
# Usage: sakura_reports_web/setup-venv.sh [VENV_DIR] [--with-tests]
# Default VENV_DIR: /opt/sakura-reports/venv. Never touches the controller's
# Python, Ansible or the existing Sakura installation. Stage 11 adds the
# service account, systemd unit and proxy; this script only builds the venv.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
venv="${1:-/opt/sakura-reports/venv}"
python="${PYTHON:-python3}"
"$python" - <<'PY'
import sys
if sys.version_info < (3, 12):
    sys.exit("sakura-reports-web needs Python 3.12 or newer")
PY
if [ -e "$venv" ] && [ ! -x "$venv/bin/python" ]; then
  echo "refusing: $venv exists and is not a virtual environment" >&2
  exit 2
fi
"$python" -m venv "$venv"
"$venv/bin/python" -m pip install --quiet --upgrade --require-hashes --no-deps -r "$here/requirements.lock"
if [ "${2:-}" = "--with-tests" ]; then
  "$venv/bin/python" -m pip install --quiet --require-hashes --no-deps -r "$here/requirements-test.lock"
fi
"$venv/bin/python" -m pip check
echo "Viewer environment ready: $venv"
