#!/bin/sh
# Local review server for the design prototype. Static files only, bound to
# loopback: WSL2 forwards it to http://localhost:<port>/ in the Windows browser.
# Usage: design/sakura-reports/tools/serve.sh [port]   (default 8041)
set -eu
port="${1:-8041}"
root="$(cd "$(dirname "$0")/.." && pwd)"
echo "Prototype: http://localhost:${port}/prototype/index.html"
echo "Screenshots: http://localhost:${port}/screenshots/"
exec python3 -m http.server "$port" --bind 127.0.0.1 --directory "$root"
