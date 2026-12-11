#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $EUID -eq 0 ]]; then
    echo "Uruchom jako zwykly uzytkownik Ansible, bez sudo." >&2
    exit 1
fi
src=$(cd -- "$(dirname -- "$0")" && pwd -P)
target=$(realpath -m -- "${1:-$HOME/ansible-lab}")
refresh=${2:-}
if [[ -n "$refresh" && "$refresh" != --refresh-playbooks ]]; then
    echo "Uzycie: bash install.sh [katalog] [--refresh-playbooks]" >&2
    exit 1
fi
if [[ "$src" == "$target" ]]; then
    echo "Katalog roboczy musi byc inny niz repozytorium." >&2
    exit 1
fi
for cmd in python3 ansible ansible-inventory ansible-vault ssh ssh-keygen ssh-keyscan git; do
    command -v "$cmd" >/dev/null || { echo "Brak: $cmd" >&2; exit 1; }
done
bin="$HOME/.local/bin"
marker='# managed by ansible-sakura installer'
mkdir -p "$bin"
for name in sakura sakura-update; do
    path="$bin/$name"
    if [[ -e "$path" || -L "$path" ]]; then
        if [[ -L "$path" || ! -f "$path" ]] || ! grep -Fxq -- "$marker" "$path"; then
            echo "Istnieje inne polecenie: $path. Nie nadpisuje go." >&2
            exit 1
        fi
    fi
done
mkdir -p "$target" "$target/backups"
stamp=$(date +%Y%m%d-%H%M%S-%N)
for name in inventory.ini ansible.cfg; do
    [[ ! -L "$target/$name" ]] || { echo "Nie obsluguje dowiazania: $name" >&2; exit 1; }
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
    sys.exit('Istniejacy vault_password_file wskazuje inny plik. Nie nadpisuje go.')
if c.has_option('defaults', 'vault_identity_list'):
    sys.exit('Istnieje vault_identity_list. Wymagana reczna migracja.')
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
            sys.exit('Nie rozpoznano sekcji defaults.')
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
    [[ ! -L "$destination" ]] || { echo "Pomijam dowiazanie: $name"; continue; }
    if [[ ! -e "$destination" ]]; then
        cp "$source" "$destination"
    elif [[ "$refresh" == --refresh-playbooks ]]; then
        cp -- "$destination" "$target/backups/$name-$stamp"
        cp -- "$source" "$destination"
    fi
done
# Manual copies of the package playbooks also need their reporting include.
if [[ -L "$target/tasks" || ( -e "$target/tasks" && ! -d "$target/tasks" ) ]]; then
    echo "Nie obsluguje dowiazania lub pliku: $target/tasks" >&2
    exit 1
fi
mkdir -p "$target/tasks"
destination="$target/tasks/package-state.yml"
if [[ -L "$destination" ]]; then
    echo "Pomijam dowiazanie: $destination"
elif [[ ! -e "$destination" ]]; then
    cp "$src/playbooks/tasks/package-state.yml" "$destination"
elif [[ "$refresh" == --refresh-playbooks ]]; then
    [[ -f "$destination" ]] || { echo "Nieprawidlowy plik: $destination" >&2; exit 1; }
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

echo "Gotowe: sakura (aplikacja), sakura-update (aktualizacja kodu)."
case ":$PATH:" in
    *":$bin:"*) ;;
    *) echo 'Dodaj do PATH w biezacej sesji:'
       echo 'export PATH="$HOME/.local/bin:$PATH"' ;;
esac
echo "Dane pozostaja w: $target"
