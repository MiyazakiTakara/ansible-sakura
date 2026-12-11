#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $EUID -eq 0 ]]; then
    echo "Run as a regular Ansible user, without sudo." >&2
    exit 1
fi
src=$(cd -- "$(dirname -- "$0")" && pwd -P)
target=$(realpath -m -- "${1:-$HOME/ansible-lab}")
refresh=${2:-}
if [[ -n "$refresh" && "$refresh" != --refresh-playbooks ]]; then
    echo "Usage: bash install.sh [directory] [--refresh-playbooks]" >&2
    exit 1
fi
if [[ "$src" == "$target" ]]; then
    echo "The working directory must be different from the repository." >&2
    exit 1
fi
for cmd in python3 ansible ansible-inventory ansible-vault ssh ssh-keygen ssh-keyscan git; do
    command -v "$cmd" >/dev/null || { echo "Missing dependency: $cmd" >&2; exit 1; }
done
bin="$HOME/.local/bin"
marker='# managed by ansible-sakura installer'
mkdir -p "$bin"
for name in sakura sakura-update; do
    path="$bin/$name"
    if [[ -e "$path" || -L "$path" ]]; then
        if [[ -L "$path" || ! -f "$path" ]] || ! grep -Fxq -- "$marker" "$path"; then
            echo "A different command already exists: $path. Refusing to overwrite it." >&2
            exit 1
        fi
    fi
done
mkdir -p "$target" "$target/backups"
stamp=$(date +%Y%m%d-%H%M%S-%N)
for name in inventory.ini ansible.cfg; do
    [[ ! -L "$target/$name" ]] || { echo "Unsupported symbolic link: $name" >&2; exit 1; }
done
[[ -e "$target/inventory.ini" ]] || cp "$src/inventory.example.ini" "$target/inventory.ini"
[[ -e "$target/ansible.cfg" ]] || cp "$src/ansible.cfg.example" "$target/ansible.cfg"
# Check an existing Vault setting before creating or importing a key.
python3 - "$target/ansible.cfg" <<'PY'
import configparser, pathlib, sys
p = pathlib.Path(sys.argv[1])
c = configparser.ConfigParser(interpolation=None)
c.read_string(p.read_text())
key = pathlib.Path.home()/'.config/sakura-inventory/vault.key'
v = c.get('defaults', 'vault_password_file', fallback='')
if v and pathlib.Path(v).expanduser().resolve() != key.resolve():
    sys.exit('The existing vault_password_file points to a different file. Refusing to overwrite it.')
if c.has_option('defaults', 'vault_identity_list'):
    sys.exit('vault_identity_list already exists. Manual migration is required.')
PY
stage=$(mktemp "$target/.sakura-setup-XXXXXX.py")
trap 'rm -f -- "$stage"' EXIT
cp "$src/sakura-inventory.py" "$stage"
python3 "$stage" --setup-vault
python3 - "$target/ansible.cfg" "$target/backups/ansible.cfg-$stamp" <<'PY'
import configparser, os, pathlib, re, shutil, sys, tempfile
p, backup = map(pathlib.Path, sys.argv[1:])
old = p.read_text()
c = configparser.ConfigParser(interpolation=None)
c.read_string(old)
if not c.has_option('defaults', 'vault_password_file'):
    line = 'vault_password_file = ' + str(pathlib.Path.home()/'.config/sakura-inventory/vault.key') + '\n'
    if c.has_section('defaults'):
        match = re.search(r'(?m)^\s*\[defaults\][ \t]*(?:[#;][^\n]*)?\n', old)
        if not match:
            sys.exit('Could not identify the defaults section.')
        new = old[:match.end()] + line + old[match.end():]
    else:
        new = old.rstrip() + '\n\n[defaults]\n' + line
    shutil.copyfile(p, backup)
    fd, temp = tempfile.mkstemp(dir=p.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(new)
        os.replace(temp, p)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
PY
if [[ -e "$target/sakura-inventory.py" || -L "$target/sakura-inventory.py" ]]; then
    if [[ ! -L "$target/sakura-inventory.py" || "$(readlink "$target/sakura-inventory.py")" != "$src/sakura-inventory.py" ]]; then
        cp -L -- "$target/sakura-inventory.py" "$target/backups/sakura-inventory-$stamp.py"
        mv -- "$target/sakura-inventory.py" "$target/backups/sakura-inventory-$stamp.original"
    fi
fi
[[ -L "$target/sakura-inventory.py" ]] || ln -s "$src/sakura-inventory.py" "$target/sakura-inventory.py"
for source in "$src"/playbooks/*.yml; do
    name=$(basename -- "$source")
    destination="$target/$name"
    [[ ! -L "$destination" ]] || { echo "Skipping symbolic link: $name"; continue; }
    if [[ ! -e "$destination" ]]; then
        cp "$source" "$destination"
    elif [[ "$refresh" == --refresh-playbooks ]]; then
        cp -- "$destination" "$target/backups/$name-$stamp"
        cp -- "$source" "$destination"
    fi
done
# Manual copies of the package playbooks also need their reporting include.
if [[ -L "$target/tasks" || ( -e "$target/tasks" && ! -d "$target/tasks" ) ]]; then
    echo "Unsupported symbolic link or file: $target/tasks" >&2
    exit 1
fi
mkdir -p "$target/tasks"
destination="$target/tasks/package-state.yml"
if [[ -L "$destination" ]]; then
    echo "Skipping symbolic link: $destination"
elif [[ ! -e "$destination" ]]; then
    cp "$src/playbooks/tasks/package-state.yml" "$destination"
elif [[ "$refresh" == --refresh-playbooks ]]; then
    [[ -f "$destination" ]] || { echo "Invalid file: $destination" >&2; exit 1; }
    cp -- "$destination" "$target/backups/package-state.yml-$stamp"
    cp -- "$src/playbooks/tasks/package-state.yml" "$destination"
fi
write_launcher() {
    local name=$1 temp
    shift
    temp=$(mktemp "$bin/.sakura-launcher-XXXXXX")
    if ! { printf '#!/usr/bin/env bash\n%s\nset -euo pipefail\n' "$marker"; printf "$@"; } > "$temp" ||
       ! chmod 700 "$temp" ||
       ! mv -fT -- "$temp" "$bin/$name"; then
        unlink "$temp" 2>/dev/null || true
        return 1
    fi
}
write_launcher sakura 'cd -- %q\nexec python3 ./sakura-inventory.py "$@"\n' "$target"
write_launcher sakura-update 'cd -- %q\nexec python3 ./sakura-inventory.py update "$@"\n' "$target"

echo "Ready: sakura (application), sakura-update (guarded code update)."
case ":$PATH:" in
    *":$bin:"*) ;;
    *) echo 'Add to PATH in the current session:'
       echo 'export PATH="$HOME/.local/bin:$PATH"' ;;
esac
echo "Data remains in: $target"
