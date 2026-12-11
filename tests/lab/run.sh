#!/usr/bin/env bash
# This lab creates a temporary OS user and sshd. Never run on a persistent host.
set -euo pipefail
umask 077
[[ "$GITHUB_ACTIONS" == true && "$RUNNER_ENVIRONMENT" == github-hosted && "$EUID" != 0 ]] || {
    echo 'Only a disposable GitHub-hosted runner is supported.' >&2
    exit 1
}
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd -P)
lab=$(mktemp -d "$RUNNER_TEMP/sakura-lab.XXXXXX")
user=sakura_ci_lab
address=192.0.2.10
port=22317
key="$HOME/.ssh/id_ed25519"
known="$HOME/.ssh/known_hosts"
rule=/etc/sudoers.d/99-sakura-ci-lab
created_user=0
created_addr=0
created_key=0
created_rule=0
known_touched=0
vault="$HOME/.config/sakura-inventory/vault.key"
vault_allowed=0
agent_started=0
cleanup() {
    set +e
    if [[ -f "$lab/sshd.pid" ]]; then
        sudo kill "$(sudo cat "$lab/sshd.pid")" 2>/dev/null
    fi
    if (( agent_started )); then ssh-agent -k >/dev/null 2>&1; fi
    if (( created_rule )); then sudo rm -f "$rule"; fi
    if (( created_user )); then sudo userdel -r "$user" >/dev/null 2>&1; fi
    if (( created_addr )); then sudo ip addr del "$address/32" dev lo; fi
    if (( known_touched )); then
        if [[ -f "$lab/known.original" ]]; then
            cp "$lab/known.original" "$known"
        else
            rm -f "$known"
        fi
    fi
    if (( created_key )); then rm -f "$key" "$key.pub"; fi
    if (( vault_allowed )); then rm -f "$vault"; fi
    rm -rf "$lab"
}
trap cleanup EXIT
[[ ! -e "$key" && ! -L "$key" && ! -e "$key.pub" && ! -L "$key.pub" ]]
[[ ! -e "$rule" && ! -L "$rule" ]]
[[ ! -e "$vault" && ! -L "$vault" && ! -L "$(dirname "$vault")" ]]
vault_allowed=1
! id "$user" >/dev/null 2>&1
[[ ! -L "$HOME/.ssh" && ! -L "$known" ]]
mkdir -p "$HOME/.ssh"
ssh-keygen -q -t ed25519 -N '' -f "$key"
created_key=1
if [[ -f "$known" ]]; then cp "$known" "$lab/known.original"; fi
known_touched=1
# Local-only TEST-NET address, not a connection to any external host.
sudo ip addr add "$address/32" dev lo
created_addr=1
sudo useradd --create-home --shell /bin/bash "$user"
created_user=1
openssl rand -hex 24 > "$lab/password"
{ printf '%s:' "$user"; cat "$lab/password"; } | sudo chpasswd
sudo install -d -m 700 -o "$user" -g "$user" "/home/$user/.ssh"
sudo install -m 600 -o "$user" -g "$user" "$key.pub" "/home/$user/.ssh/authorized_keys"
# Require a real sudo password (never grant NOPASSWD to the lab user).
printf '%s ALL=(root) PASSWD: ALL\n' "$user" | sudo tee "$rule" >/dev/null
created_rule=1
sudo chmod 440 "$rule"
sudo visudo -cf "$rule" >/dev/null
ssh-keygen -q -t ed25519 -N '' -f "$lab/hostkey"
mkdir -p "$lab/work"
cat > "$lab/sshd.conf" <<EOF
Port $port
ListenAddress $address
HostKey $lab/hostkey
PidFile $lab/sshd.pid
AuthorizedKeysFile .ssh/authorized_keys
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers $user
UsePAM yes
StrictModes yes
AllowTcpForwarding no
X11Forwarding no
Subsystem sftp internal-sftp
EOF
sudo install -d -m 755 /run/sshd
sudo /usr/sbin/sshd -t -f "$lab/sshd.conf"
sudo /usr/sbin/sshd -f "$lab/sshd.conf" -E "$lab/sshd.log"
# The host identity is read directly from the generated public key.
fingerprint=$(ssh-keygen -lf "$lab/hostkey.pub" | awk '{print $2}')
export PYTHONPATH="$repo"
export SAKURA_LAB="$lab" SAKURA_LAB_ADDRESS="$address" SAKURA_LAB_PORT="$port"
export SAKURA_LAB_USER="$user" SAKURA_LAB_FINGERPRINT="$fingerprint"
unset SSH_AUTH_SOCK SSH_AGENT_PID ANSIBLE_CONFIG ANSIBLE_VAULT_PASSWORD_FILE ANSIBLE_VAULT_IDENTITY_LIST
eval "$(ssh-agent -s)" >/dev/null
agent_started=1
ssh-add "$key" >/dev/null
python3 "$repo/tests/lab/exercise.py"
