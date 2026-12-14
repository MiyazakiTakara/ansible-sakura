#!/usr/bin/env bash
# Regenerate the review screenshot set (both themes) into ../screenshots.
# Needs Node with playwright; set CHROMIUM to a Chromium binary if Playwright's
# own download is not available. Quantizes PNGs to 256 colours with Pillow.
set -euo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"; P="$R/prototype"; O="$R/screenshots"
C=20261214T054005-550c618a9261   # comprehensive
FOCUS='document.getElementById("summary").scrollIntoView(); const el = document.querySelector("figure.viz:nth-of-type(1) .viz-plot"); el.focus(); el.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true })); el.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));'
EXPAND='document.querySelector("#summary [data-expand][data-open=\"1\"]").click()'
GROUPS='document.getElementById("summary").scrollIntoView()'
SCALE_C=20261214T041831-d8bf9711699c; SCALE_S=20261213T210450-acabd8b6fdbe
for t in light dark; do
node "$R/tools/shot.js" "$P" "$O" \
 "01-login-$t|/login|$t|1440|view" "02-login-no-role-$t|/login?error=no_role|$t|1440|view" \
 "03-list-$t|/reports|$t|1440|full" "04-list-empty-$t|/reports?state=empty|$t|1440|view" \
 "05-report-comprehensive-$t|/reports/$C|$t|1440|full" \
 "06-report-security-$t|/reports/20261213T190900-fe1b3b106980|$t|1440|full" \
 "07-report-updates-$t|/reports/20261212T060755-e6e92a8161e5|$t|1440|full" \
 "08-report-maintenance-before-after-$t|/reports/20261210T210650-e57b93f3cfc7|$t|1440|full" \
 "09-report-timed-out-$t|/reports/20261209T054615-c7fd02635545|$t|1440|full" \
 "10-report-clean-$t|/reports/20261208T053128-bd669946d722|$t|1440|full" \
 "11-report-legacy-$t|/reports/20261102T053210-a95d3fc31a98|$t|1440|full" \
 "12-report-expired-$t|/reports/20261001T053012-3c0ffee00001|$t|1440|view" \
 "13-mobile-list-$t|/reports|$t|390|view" "14-mobile-report-$t|/reports/$C|$t|390|view" \
 "15-report-tls-$t|/reports/20261211T054540-62b8e9f0fcf8|$t|1440|full" \
 "16-report-backup-$t|/reports/20261208T232020-d6dcff72b36b|$t|1440|full" \
 "17-report-maintenance-measured-$t|/reports/20261211T210840-68fdf42a2a15|$t|1440|full" \
 "18-mobile-visual-summary-$t|/reports/$C|$t|390|view|$GROUPS" \
 "19-chart-keyboard-readout-$t|/reports/$C|$t|1440|view|$FOCUS" \
 "20-mobile-report-full-$t|/reports/$C|$t|390|full" \
 "21-report-comprehensive-groups-expanded-$t|/reports/$C|$t|1440|full|$EXPAND" \
 "22-scale-comprehensive-40-hosts-$t|scale:/reports/$SCALE_C|$t|1440|full" \
 "23-scale-security-40-hosts-$t|scale:/reports/$SCALE_S|$t|1440|full" \
 "24-mobile-scale-report-$t|scale:/reports/$SCALE_C|$t|390|full"
done
cd "$O" && python3 - <<'PY'
from PIL import Image; import glob, os
tot = 0
for f in sorted(glob.glob('*.png')):
    im = Image.open(f).convert('RGB')
    im.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(f, optimize=True)
    tot += os.path.getsize(f)
print(len(glob.glob('*.png')), 'files', round(tot / 1e6, 1), 'MB')
PY
