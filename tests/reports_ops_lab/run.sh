#!/usr/bin/env bash
# Stage 11 (issue #41): install, update, rollback, backup, restore, retention, disable and
# uninstall of Sakura Reports beside Sakura Ansible, on a disposable Linux host with systemd.
#
# It creates accounts, a systemd service, /etc, /opt and /var entries and edits /etc/hosts.
# Never run it on a host you keep. Supported: a GitHub-hosted runner, or a throw-away
# container started with systemd as PID 1 and SAKURA_OPS_LAB_CONTAINER=1 (see the README).
#
#   bash tests/reports_ops_lab/run.sh [BASE_REVISION]
#
# BASE_REVISION (default origin/main) is the Sakura Ansible revision installed first; the
# lab then updates that installation to HEAD with 'sakura update', as an operator would.
set -euo pipefail
if ! { [[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]] ||
       [[ "${SAKURA_OPS_LAB_CONTAINER:-}" == 1 && -f /.dockerenv ]]; }; then
    echo 'Only a disposable GitHub-hosted runner or lab container is supported.' >&2
    exit 1
fi
# A server's usual umask, whatever the caller's.
umask 022
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
base=${1:-origin/main}
sudo=""
[[ $EUID -eq 0 ]] || sudo="sudo"
ctl=sakura_ops_ctl
lab=$(mktemp -d /tmp/sakura-ops-lab.XXXXXX)
chmod 755 "$lab"
for cmd in git python3 systemctl runuser ss; do
    command -v "$cmd" >/dev/null || { echo "Missing: $cmd" >&2; exit 1; }
done
$sudo python3 - <<'PY'
import sys
sys.exit(0 if sys.version_info >= (3, 12) else "Python 3.12 or newer is required")
PY
# Ansible for the controller, in its own environment (install.sh needs the commands on PATH).
if [[ ! -x /opt/sakura-lab-ansible/bin/ansible ]]; then
    $sudo python3 -m venv /opt/sakura-lab-ansible
    $sudo /opt/sakura-lab-ansible/bin/pip install --quiet ansible-core==2.20.1
fi
id "$ctl" >/dev/null 2>&1 || $sudo useradd --create-home --shell /bin/bash "$ctl"
$sudo chmod 750 "/home/$ctl"
# GitHub runners give /home a default ACL that makes new directories group-writable whatever the
# umask; the controller (rightly) refuses such a working directory. A server has no such ACL.
if command -v getfacl >/dev/null && $sudo getfacl -cp "/home/$ctl" | grep -q '^default:'; then
    echo "Removing the inherited default ACL of /home/$ctl:"; $sudo getfacl -cp "/home/$ctl" | grep '^default:'
    $sudo setfacl -bk "/home/$ctl"
fi
# The repository as the controller would have it: a clone of a local 'origin' at BASE.
rgit() { git -c safe.directory="$repo" -C "$repo" "$@"; }
head=$(rgit rev-parse HEAD)
base_rev=$(rgit rev-parse "$base")
# On main itself (push to main) there is nothing newer than origin/main: start one commit back.
[[ "$base_rev" != "$head" ]] || base_rev=$(rgit rev-parse "$head~1")
rgit merge-base --is-ancestor "$base_rev" "$head" || { echo "BASE is not an ancestor of HEAD" >&2; exit 1; }
$sudo rm -rf "/home/$ctl/origin.git" "/home/$ctl/ansible-sakura" "/home/$ctl/ansible-lab"
git init --quiet --bare "$lab/origin.git"
rgit push --quiet "$lab/origin.git" "$base_rev:refs/heads/main" "$head:refs/heads/lab-head"
$sudo cp -a "$lab/origin.git" "/home/$ctl/origin.git"
$sudo chown -R "$ctl:$ctl" "/home/$ctl/origin.git"
# runuser's PAM session may set its own umask (pam_umask): set it again inside.
as_ctl() { $sudo runuser -u "$ctl" -- /usr/bin/env -i HOME="/home/$ctl" LANG=C.UTF-8 \
    PATH="/opt/sakura-lab-ansible/bin:/home/$ctl/.local/bin:/usr/bin:/bin" /bin/sh -c 'umask 022 && exec "$@"' sh "$@"; }
as_ctl git clone --quiet --branch main "/home/$ctl/origin.git" "/home/$ctl/ansible-sakura"
as_ctl git -C "/home/$ctl/ansible-sakura" config user.name "Sakura lab"
as_ctl git -C "/home/$ctl/ansible-sakura" config user.email "lab@example.invalid"
as_ctl bash -c "cd /home/$ctl/ansible-sakura && bash install.sh /home/$ctl/ansible-lab" >/dev/null
$sudo stat -c '%A %U:%G %n' "/home/$ctl/ansible-lab"
echo "PASS: Sakura Ansible $(rgit rev-parse --short "$base_rev") installed for $ctl"
$sudo bash -c 'umask 022 && exec "$@"' umask env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 python3 -s "$repo/tests/reports_ops_lab/exercise.py" \
    --controller "$ctl" --head "$head" --lab "$lab"
