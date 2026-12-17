# Sakura Ansible

Zestaw narzędzi konsolowych do zarządzania inventory Ansible i wykonywania playbooków. Bez WWW, agentów i bazy danych. Plan automatyzacji i raportowania: [ROADMAP.md](ROADMAP.md).

Nazwa produktu to Sakura Ansible. Nazwa repozytorium `ansible-sakura`, polecenia `sakura` i `sakura-update` oraz istniejące ścieżki konfiguracji i Vault pozostają bez zmian dla zgodności z wcześniejszymi instalacjami.

**Release candidate:** [Administrator guide](docs/administrator-guide.md) is the authoritative installation, operation, security and recovery guide. See [acceptance gates](docs/rc05-acceptance.md) and [security review](docs/rc06-security-review.md).

## Instalacja na Linux

Wymagania kontrolera: Python 3.12 i ansible-core 2.20.1 (wersje CI), curses, Git, OpenSSH (klient i ssh-keygen/ssh-keyscan), Ansible Vault. Używaj dedykowanego użytkownika bez roota. Zakres odbioru 1.0 obejmuje Ubuntu; istniejący kod Oracle Linux pozostaje dla zgodności, poza zakresem odbioru. Na hostach wymagane są SSH, zgodny interpreter Python i dostęp do sudo.

```bash
git clone https://github.com/MiyazakiTakara/ansible-sakura.git ~/ansible-sakura
cd ~/ansible-sakura
bash install.sh ~/ansible-lab
export PATH="$HOME/.local/bin:$PATH"
sakura
```

Instalator zachowuje istniejące inventory, ustawienia ansible.cfg i playbooki, dopisując jedynie ustawienie klucza Vault, jeżeli nie było wcześniej skonfigurowane. Tworzy kopię zastępowanej aplikacji. Jeśli istnieją pliki Sakura Vault i nie ma lokalnego klucza, trzeba **jednorazowo** podać dotychczasowe hasło główne; nie zmienia ono istniejących zaszyfrowanych plików. Przy nowej instalacji powstaje losowy klucz automatycznie.

Klucz SSH przygotuj, jeśli go jeszcze nie masz: `ssh-keygen -t ed25519`. Klucz z hasłem odblokuj przez `ssh-agent` i `ssh-add ~/.ssh/id_ed25519`. Nie zastępuj istniejącego klucza.

## Aktualizacja

```bash
sakura-update
```

Polecenia `sakura` i `sakura-update` działają z dowolnego katalogu. Instalator zapisuje je w `~/.local/bin` i nie nadpisuje obcych poleceń o tych nazwach. Używaj `sakura-update` na działającym kontrolerze: wymaga czystego main, weryfikuje backup przed fast-forward i przywraca stan timerów. Nie zastępuj go ręcznym git pull. Jeżeli katalog `~/.local/bin` nie znajduje się w PATH, użyj powyższego `export` i dodaj go do konfiguracji powłoki.

Aplikacja w katalogu roboczym jest dowiązaniem do repozytorium. Nowe lub brakujące playbooki instaluje ponowne `bash install.sh ~/ansible-lab`. Aby świadomie zastąpić istniejące playbooki wersjami z repozytorium, użyj `bash install.sh ~/ansible-lab --refresh-playbooks`. Instalator robi ich kopie w backups/.

## Obsługa

Menu obsługiwane jest strzałkami, Enter i Esc. Dodawanie przez SSH: podaj IP i użytkownika, zweryfikuj odcisk klucza SSH na zaufanej konsoli, podaj wspólne hasło SSH i sudo, wybierz nazwę i środowisko. Aplikacja dodaje klucz publiczny do authorized_keys, sprawdza Ansible ping i sudo (id -u), szyfruje hasło i zapisuje inventory. Możliwa jest również rejestracja ręczna. Dla istniejących maszyn użyj „Haslo sudo / Vault”. Usunięcie hosta z inventory zachowuje jego host_vars, zaszyfrowany Vault i dostęp SSH; bezpośrednie odwołania w zapisanych harmonogramach blokują usunięcie. Anulowanie po przygotowaniu SSH może pozostawić klucz na hoście.

Edycja serwera: zmień nazwę, adres IPv4, użytkownika, port SSH lub środowisko. Zmiana nazwy przenosi `host_vars` i zachowuje zaszyfrowane hasło. Zmiana danych połączenia wymaga poprawnego klucza hosta, działającego dostępu kluczem SSH, a dla hosta z zapisanym hasłem również ponownego podania hasła sudo. Wpis inventory jest zapisywany po pozytywnych testach. Dla kontrolera lokalnego pola SSH nie są edytowane.

Menu „Test SSH i sudo” umożliwia sprawdzenie pojedynczego hosta lub wszystkich hostów. Test nie zmienia konfiguracji zdalnych maszyn. Przy błędzie SSH test sudo jest pomijany; brak hasła jest raportowany osobno. Wynik ostatniego wykonanego testu sudo jest zapamiętywany.

## Manual playbooks (English console)

Open **Playbooks**, choose a file, an explicit inventory target and execution mode. The console checks the playbook's actual host list before asking for confirmation and rechecks the target before execution. The existing reporting runner and lock are shared with schedules; no new job or timer is created.

For the existing package and reboot playbooks, **Preview** is the default. Preview uses Ansible check mode for full/selected package updates, simulation for security updates and a reboot-requirement check for reboots. Check mode is not a sandbox. The existing reporting playbooks use **Run report**; audit tasks may refresh APT indexes. **Apply** requires typing APPLY after reviewing the target, verifying backups and the maintenance window. The legacy security playbook is simulation only. Other trusted repository playbooks can be run as written after explicit confirmation; they must not be assumed read-only. Only repository playbooks are listed. Ansible `--limit` is not a sandbox for delegated tasks; review custom playbooks before use. Selected package installation rejects Wazuh and Zabbix package names; maintain those products separately. Ubuntu-only playbooks reject targets containing unsupported hosts. Scheduled installs/reboots are not enabled.

Manual runs appear in Report history and are mailed when SMTP is configured. Generic reports show Ansible task counts (OK, Changed, Failed, Unreachable), not counts of updated packages or restarted services. Raw stdout/stderr are not sent.

For full, selected-package and controlled security updates, the report records the difference between installed package versions measured before and after the operation, including additions and removals. The observed delta may include concurrent changes by another package manager; it is not proof of attribution. Full and selected-package previews report planned version changes separately when APT exposes them. Security preview currently does not provide a reliable version plan; the report explicitly says it is unavailable. Preview changes to actual installed versions are treated as errors.

The reboot and update summaries include the measured reboot requirement. Controlled reboot reports include the before/after requirement, whether a reboot occurred and its duration. Full updates and successful controlled reboots list services checked active and systemd failures before/after; selected-package and security updates do not currently perform those service checks. Missing results are shown as missing, not as zero. The measurements do not establish application readiness. Press Enter on a host to inspect these details or read the email. Historical reports remain readable. The additional read-only package snapshot tasks are installed alongside manual playbook copies; no scheduling policy is changed.


## Custom schedules (English console)

The existing daily report at 06:30 Europe/Warsaw remains unchanged. Open **Schedules → Custom schedules → Add job** to choose a playbook directly from the repository's `playbooks/` directory. The menu automatically discovers regular `.yml` and `.yaml` files (not symlinks); no additional task definitions are required. The existing diagnostics and detailed update-audit playbooks are approved for scheduling. Other playbooks appear as `[not schedulable]` until their execution and reporting are reviewed; installing packages and rebooting are not enabled. Existing combined-report custom jobs retain their legacy option when edited, and the independent daily combined report is unchanged. Choose one inventory host or group and a daily, weekdays or Monday schedule. All selected hosts must support the selected task. Group membership is resolved again before each run, so new members are included automatically if their access works. A missing target produces a failed report rather than silently falling back to all hosts.

Jobs are initially disabled. Select **Enable schedule** to test actual unattended SSH and sudo access before installing the user timer. **Run now** uses the interactive SSH environment. **Schedule status** displays the next run in Europe/Warsaw, boot activation and last service result. Disable a job before editing or deleting it. Deleting a job preserves previously generated reports.

The local job definitions live in the private working directory `.sakura-automation/jobs/`, not in the repository. Each custom job has its own `sakura-ansible-job-<id>.timer` and service. Existing daily timer and SMTP settings are not migrated or replaced by updating the code. Schedule only reporting jobs; installing updates and rebooting are not available in custom schedules. Avoid overlapping schedules: scheduled runners wait up to 90 seconds for the shared execution lock, then fail explicitly; there is no durable queue. A conflicting timer execution can be diagnosed via its systemd service status.

The console, report layout and email subjects use English. Stored historical status values and Vault/inventory formats remain unchanged for backwards compatibility. Previously saved notes and local historical playbook copies may contain Polish text; current application output uses English.

## Zakładki Sakura Ansible

Po uruchomieniu `sakura` przełączaj pięć zakładek strzałkami lewo/prawo. Góra/dół wybiera operację, Enter ją otwiera, Esc wraca z podmenu lub kończy aplikację na ekranie głównym. Wszystkie istniejące operacje na serwerach są w pierwszej zakładce.

- Serwery: inventory, edycja, dodawanie, testy SSH i sudo, Vault.
- Playbooks: wybór rzeczywistego pliku YAML z repozytorium i ręczne wykonanie na wybranym hoście lub grupie.
- Harmonogram: ręczne uruchomienie diagnostyki, audytu lub raportu dziennego (oba playbooki), edycja godziny, stan, włączenie i wyłączenie timera.
- Historia raportów: lokalne wyniki z datą, statusem i ostatnim wynikiem wysyłki, podgląd i ponowna wysyłka bez wykonywania playbooka.
- Ustawienia: SMTP, adres nadawcy, odbiorcy, test poczty, ścieżka osobnego klucza SSH automatyzacji.

Raporty obejmują wybrane pola diagnostyki i audytu, podsumowania per host i błędy wykonania. Nie wysyłamy surowego stdout/stderr ani treści zadań no_log. HTML jest alternatywą wiadomości tekstowej; błąd SMTP nie powoduje ponownego wykonania zadania. Raport z błędem pozostaje w historii do ręcznej ponownej wysyłki. Dane zapisują się w katalogu roboczym `.sakura-automation/` (700), pliki JSON mają prawa 600. Hasło SMTP jest szyfrowane przy zapisie ustawień przez Sakura Vault. Starsze ustawienia mogą zawierać hasło jawne; użyj `sakura housekeeping migrate-smtp` przed tworzeniem backupów. Nie kopiuj katalogu do repozytorium i zabezpiecz kopie zapasowe. SMTP wymaga poprawnie zweryfikowanego TLS (STARTTLS lub SSL); login można pozostawić pusty dla autoryzowanego relaya.

Raporty mailowe mają układ HTML z podsumowaniem, ostrzeżeniami, tabelami dysków, usług i aktualizacji oraz wersję tekstową dla klientów bez HTML. Daty w wiadomościach i historii są wyświetlane w strefie Europe/Warsaw (przy braku danych strefy: UTC); zapis pozostaje w UTC. Audyt rozróżnia wszystkie HOLD od kandydatów APT rzeczywiście objętych blokadą. Symulacja `apt-get upgrade` nie jest liczbą wszystkich niezablokowanych kandydatów, ponieważ APT może odraczać pakiety. Przy ponownej wysyłce starszych raportów brak nowych pól jest jawnie oznaczany jako brak danych; nie wykonujemy ponownie audytu.

### Harmonogram bez aktywnej sesji

Pierwsza wersja obsługuje jeden dzienny timer użytkownika systemd (domyślnie 06:30 czasu lokalnego), który kolejno uruchamia diagnostykę i audyt. Audyt odświeża indeksy APT, ale nie instaluje pakietów. Timer nie jest włączany przez instalator ani aktualizację kodu. Przed włączeniem:

1. Przygotuj osobny, zabezpieczony klucz automatyzacji dostępny bez odblokowywania agenta. Nie usuwaj hasła z istniejącego klucza administracyjnego. Dedykowany klucz bez hasła jest dodatkowym ryzykiem: ogranicz jego dostęp po stronie SSH, przechowuj plik wyłącznie na kontrolerze, nadaj mu prawa 600 i zabezpiecz konto kontrolera.
2. Dodaj jego publiczną część na właściwych hostach i skonfiguruj ścieżkę w Ustawieniach. Zachowaj istniejący Vault. Używaj zweryfikowanych kluczy hostów.
3. Administrator kontrolera włącza `sudo loginctl enable-linger NAZWA_UZYTKOWNIKA` dla konta Ansible. Pozwala to uruchamiać timery użytkownika po wylogowaniu i restarcie.
4. Wybierz godzinę, następnie Włącz / zastosuj harmonogram. Aplikacja najpierw wykonuje rzeczywisty raport dzienny bez agenta SSH. Jeśli test zakończy się błędem, nie instaluje ani nie włącza nowego timera. Zapisany testowy raport można przeczytać w historii.

Stan timera sprawdzisz z aplikacji lub `systemctl --user status sakura-ansible-daily.timer`. Logi jednostki: `journalctl --user -u sakura-ansible-daily.service`. Wyłączenie timera nie przerywa już rozpoczętego zadania. Jeden harmonogram na konto systemowe; używaj jednego katalogu roboczego dla tej instalacji. Wspólna blokada chroni operacje uruchamiane przez nowy runner, ale nie bezpośrednie polecenia ansible-playbook poza nim.

Retencja i ponowienia wysyłki są opcjonalne (domyślnie wyłączone); dostępne są kontrole gotowości skonfigurowanych aplikacji i kontrolowane aktualizacje Oracle Linux. Poczta i timery wymagają lokalnej konfiguracji.

## Vault

Klucz: `~/.config/sakura-inventory/vault.key` (600). Hasła hostów: `host_vars/<host>/sakura-vault.yml`. Ansible korzysta z klucza automatycznie, bez -J ani -K. Nie ustawiamy NOPASSWD. Przejęcie konta kontrolera lub roota umożliwia odszyfrowanie haseł; klucz i zaszyfrowane pliki należy zabezpieczyć i osobno archiwizować. Nie publikować kluczy, haseł ani rzeczywistego inventory. Klucz nie jest przechowywany w repozytorium. Nie uruchamiaj ansible-inventory --list w logowanym terminalu, ponieważ może wypisać odszyfrowane zmienne.

## Przykłady z katalogu roboczego

```bash
ansible linux -m ansible.builtin.ping
ansible test -m ansible.builtin.command -a 'id -u' -b
ansible-playbook diagnostyka.yml
ansible-playbook aktualizacje-audyt.yml --limit test
ansible-playbook aktualizacje-pakiety.yml -e '{"packages":["curl"]}' --check --diff
ansible-playbook aktualizacje-instalacja.yml --check --diff
ansible-playbook aktualizacje-security.yml
```

Repozytoryjne playbooki instalacyjne domyślnie obejmują testowe Ubuntu. Do symulacji na produkcji wskaż cel jawnie, np. `-e '{"target_hosts":"example","packages":["curl"]}' --check --diff`. Rzeczywista instalacja poza testem dodatkowo wymaga `-e allow_production=true`. Nie ma automatycznego restartu systemu, ale APT może restartować usługi i instalować potrzebne zależności. Wybranie konkretnego pakietu może ominąć phasing. Przed instalacją na produkcji sprawdź backup, plan zmian i okno serwisowe. Audyt odświeża indeksy APT i wymaga sudo; API Ubuntu Pro nie jest pełnym skanerem podatności. Playbook security pozostaje **wyłącznie symulacją** konfiguracji unattended-upgrades danego hosta. Playbooki aktualizacyjne Oracle Linux/DNF nie są jeszcze gotowe.

## Codzienna obsluga aktualizacji

Uruchamiaj wersje z repozytorium z katalogu roboczego (zachowuje lokalne inventory i Vault):

```bash
cd ~/ansible-lab
ansible-playbook ~/ansible-sakura/playbooks/aktualizacje-audyt-szczegolowy.yml
ansible-playbook ~/ansible-sakura/playbooks/aktualizacje-security-kontrolowane.yml -e target_hosts=ubuntu
ansible-playbook ~/ansible-sakura/playbooks/aktualizacje-instalacja.yml -e target_hosts=ubuntu --check
ansible-playbook ~/ansible-sakura/playbooks/restart-kontrolowany.yml -e target_hosts=ubuntu
```

Instalacje uruchamiaj po potwierdzeniu kopii zapasowych i okna serwisowego, na wybranym hoscie (dodaj `--limit NAZWA_HOSTA`). W security dodaj `-e security_install=true -e allow_production=true`; w pelnej aktualizacji usun `--check` i dodaj `-e allow_production=true`. Restart zdalnego hosta wymaga `-e reboot_now=true -e allow_production=true` i istniejacego znacznika reboot-required. Kontroler z lokalnym polaczeniem restartuj osobno.

Pelna aktualizacja sprawdza blokady zainstalowanych pakietow o nazwach wazuh i zabbix (oraz wazuh-* i zabbix-*), stan dpkg, wybrane dzialajace uslugi infrastruktury i nowe bledy systemd. Brak HOLD zatrzymuje aktualizacje; blokad nie zmienia automatycznie. Wazuh i Zabbix aktualizuj recznie: zdejmij odpowiednie HOLD przed dedykowana aktualizacja i przywroc po niej. HOLD nie blokuje restartow uslug przez APT. Sprawdzaj dostepne poprawki tych produktow niezaleznie. Kontrole uslug nie zastepuja testow funkcjonalnych aplikacji ani sprawdzenia backupu. Raport jest wyswietlany dla kazdego poprawnie obsluzonego hosta, a bledy sa widoczne w PLAY RECAP.

## Testy

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh
```

Testy lokalne nie zastępują rejestracji rzeczywistego serwera i testu sudo. Uruchom pierwszy raz na maszynie testowej.


## New operations playbooks (development branch)

The 28 backlog playbooks use the existing Playbooks tab, report history and SMTP. They are not approved for scheduling yet. No real host data is included in the repository. The diagnostic/audit playbooks do not install missing tools. Lynis uses a private temporary report/log directory, DNF Preview refreshes metadata, and the integrity audit requires an independently approved baseline.

Configure the applicable values in the working inventory's `host_vars/<host>.yml` (or group_vars, outside this repository). Examples below are illustrative and must be adapted to the host. Do not copy production secrets or inventory into Git.

```yaml
sakura_disk_paths: [/, /var]
sakura_expected_timers: [apt-daily.timer]
sakura_expected_mounts: [/mnt/backup]
sakura_tls_targets:
  - host: example.invalid
    port: 443
sakura_config_sha256: {} # Explicit /etc paths and approved SHA-256 values.
sakura_nginx_url: https://example.invalid/
sakura_nginx_http_codes: [200]
sakura_nginx_services: [nginx.service]
sakura_mysql_services: [mariadb.service]
sakura_postgresql_services: [postgresql.service]
sakura_wazuh_services: [wazuh-manager.service]
sakura_wazuh_url: https://example.invalid/
sakura_moodle_url: https://example.invalid/
sakura_moodle_services: [cron.service]
sakura_moodle_cron_heartbeat: /var/lib/example/cron-success
sakura_moodle_cron_heartbeat_max_age: 900
sakura_keycloak_url: https://example.invalid/realms/example/.well-known/openid-configuration
sakura_keycloak_services: [keycloak.service]
sakura_librenms_url: https://example.invalid/
sakura_librenms_services: [librenms.service]
sakura_librenms_poller_heartbeat: /var/lib/example/poller-success
sakura_librenms_poller_heartbeat_max_age: 900
sakura_glpi_url: https://example.invalid/
sakura_glpi_http_codes: [200, 302]
sakura_backup_dir: /var/backups/sakura-config
sakura_backup_paths: [/etc/nginx]
sakura_journal_retention_days: 90
sakura_old_kernel_releases: [] # Explicit old releases, never the running kernel.
sakura_service_unit: nginx.service
```

- Application HTTP checks validate TLS and configured expected HTTP codes; no redirects are followed. HTTP status alone does not establish application readiness. Moodle/LibreNMS freshness requires an independently maintained successful-run marker (not a file created merely when a service starts). Local database queries use existing local authentication, without storing database passwords. Missing configuration, absent tools and unsupported checks are reported separately.
- The configuration archive is stored privately on the target, not transferred off-host. Verification checks the newest archive checksum and tar readability, not restore or disaster recovery. Archive/checksum permissions and location must be reviewed.
- DNF Preview lists available candidate updates, not a fully resolved transaction. Wazuh/Zabbix names are excluded; dependencies and service availability still require separate review. Ubuntu kernel cleanup requires exact releases, a running kernel and remaining fallback, and an APT simulation with no additional removals. Do not use it as unattended cleanup.
- Log cleanup only vacuums archived systemd journal logs, after explicit retention selection; it does not delete application logs. APT cleanup only clears cached packages. Reload is limited to Nginx/Apache units with built-in config checks. Service restart/reload requires one named active unit and a post-operation state check; application readiness remains separate.
- Controlled operations require Preview/Apply and typed APPLY in TUI. Direct Ansible invocations default to preview unless explicitly passed `sakura_apply=true`; outside test inventory, also require `allow_production=true`. No timer or scheduled mutation is introduced. Review effective inventory settings, maintenance window and backups before Apply. Do not use direct Apply on production until lab validation.
- Reports may include internal account names, ports, service names, paths and package versions. Restrict SMTP recipients and report access. Raw journal entries, full sudo rules, full configuration and command stdout/stderr are not mailed.


## CLI

`sakura` without arguments still opens the console. The installed launcher forwards arguments, so no reinstall is needed after `sakura-update`.

```bash
sakura help
sakura version
sakura servers
sakura playbooks
sakura tasks
sakura status
sakura settings
sakura history --limit 10
sakura report --latest
sakura ping --target linux
sakura run diagnostyka.yml --target linux
sakura run aktualizacje-instalacja.yml --target example-host
sakura createtask --name "Diagnostics" --playbook diagnostyka.yml --target linux --frequency daily --time 07:00
sakura edittask Diagnostics --time 08:00
sakura runtask Diagnostics
sakura enabletask Diagnostics
sakura disabletask Diagnostics
sakura deletetask Diagnostics --confirm DELETE
```

The `run` command defaults to report/preview, saves the result in existing history and only sends mail with `--mail`. Mutating operations require `--apply --confirm APPLY` and the normal inventory settings and playbook safeguards. For selected-package operations use `--packages curl libssl3`. Only approved reporting playbooks may be scheduled. Creating a task does not enable its timer. Enabling performs the existing unattended test and may send its report; task execution uses the normal SMTP configuration. Server onboarding/editing is also available through sakura server; use the relevant --help. Credential entry remains interactive.

### One-command diagnostic suite

```bash
sakura check --target linux
sakura check --target linux --full
sakura check --target linux --full --details
sakura check --local
```

The check command inspects the current repository revision, working tree, tools, inventory, redacted SMTP/key settings, linger, daily/custom timers, latest report status and syntax of all available repository playbooks (missing expected files are failures). It then tests SSH/sudo and runs reviewed diagnostic playbooks on the selected Linux scope, skipping further remote checks for unreachable hosts. Application and backup-verification checks run only for hosts with explicit applicable inventory settings; missing configuration is reported as skipped. `--full` includes Lynis (if installed) and Ubuntu/DNF update audits; these may create temporary audit files and refresh package metadata but do not install updates. Alternatively select `--deep` or `--updates` independently. `--local` does not connect to targets.

Check does not create schedules, execute Apply, delete data, restart services, send SMTP mail or add a report per playbook to history. SSH/sudo testing may update the local saved access-test stamp. Results are printed live, with a final PASS/WARN/FAIL/SKIP count. Exit codes: 0 = no warnings/failures (may include skips), 2 = warning, 1 = failure. A playbook timeout/interruption stops the remaining suite; the controller process is terminated but this does not guarantee immediate remote task termination. Default output lists safe summary metrics; `--details` adds collected detail including potentially internal account, port, path and service names. Review before sharing. Neither mode emits raw Ansible logs or inventory secrets. Check does not prove that mutating playbooks are safe to apply or that applications are functionally ready.


### Playbook parameters

From the console, select a configurable playbook and choose **Configure parameters**, or open Settings > Playbook parameters. Select one inventory host, then view, set or reset a supported field. Lists, objects and numbers use JSON. Esc cancels; no execution is triggered by editing.

```bash
sakura config schema
sakura config schema --playbook glpi-diagnostyka.yml
sakura config list --target linux
sakura config show example-host --playbook glpi-diagnostyka.yml
sakura config set example-host sakura_glpi_url https://example.invalid/
sakura config set example-host sakura_glpi_services '["nginx.service"]'
sakura config set-many example-host '{"sakura_glpi_http_codes":[200,302],"sakura_tls_targets":[{"host":"example.invalid","port":443}]}'
sakura config reset example-host sakura_glpi_url
```

All examples use placeholders. The editor manages only `host_vars/<host>/zz-sakura-playbooks.json` in the working inventory. Existing Vault files and unrelated variables are left untouched. The file is private (mode 600); prior managed settings are backed up in `.sakura-automation/parameter-backups/`. A standalone host_vars file with the same alias must be moved manually into the corresponding host directory before editing; Sakura does not automatically migrate or overwrite it. Symlinks and unsafe directory permissions are rejected. The effective Ansible variables are checked after each write and the managed file is rolled back on failure, including when a later-precedence setting overrides the intended value. A reset removes only the managed value; other inventory sources may supply a default.

Only the defined playbook settings are supported, never passwords, SSH connection variables or Apply flags. Do not put credentials or access tokens into endpoint paths; URLs containing credentials, query strings, fragments or templates are rejected. `config list` shows key names and source/status only; `config show` displays validated settings and may contain internal paths and endpoint names. CLI arguments may be recorded in shell history. Existing manually configured values may be overridden by an explicit managed setting, without altering the source file. Configuration is per host; each host is saved independently. A change does not run a playbook, enable a schedule, or modify any target host. It checks syntax/type and inventory resolution, not endpoint availability, paths, services or backup safety. Test the applicable diagnostics using `sakura run` or `sakura check`. Review existing managed parameters if you re-register a deleted inventory alias, since host_vars are retained by inventory removal.


### Infrastructure discovery and additional diagnostics

```bash
sakura discover --target linux
sakura discover --target example-host
```

Discovery runs the read-only `infrastruktura-discover.yml` through the existing runner. It prints selected installed systemd service names, local TCP listener ports, candidate web names from common enabled vhost directories, and running local Docker container names (if Docker is detected). It never prints raw configuration, container environment or command output. It does not scan other hosts or save inventory, send mail or persist a report. A failed or partial host measurement yields no configuration proposal. It prints candidate `sakura config set-many` commands for missing settings only; review these before execution. Installed units or currently running containers do not establish which components are required. Multiple web names, reverse proxies, custom configuration directories and containers can require manual endpoint selection. The generated commands are suggestions, not approval of any operation. Existing settings are not included in proposals; review any changes since discovery before copying a command.

New diagnostics (all manual reports and included in `check` when their parameters are configured):

| Playbook | Scope |
|---|---|
| apache-diagnostyka.yml | Configtest, expected service state, configured HTTP(S) endpoint |
| stalwart-diagnostyka.yml | Mail service state and explicitly selected local SMTP/IMAP greetings; implicit TLS 465/993 verifies the configured server name with the system trust store |
| semaphore-diagnostyka.yml | Expected service state and explicit HTTP(S) endpoint (may be a container-backed panel) |
| docker-diagnostyka.yml | Local Docker daemon and selected expected container names, status and health; stopped optional containers are not failures |
| php-diagnostyka.yml | Configured PHP-FPM units, config syntax and configured pool names |
| cron-audyt.yml | Explicit cron/crond service state and count of candidate entries in common crontab locations |

Use `sakura config schema --playbook NAME.yml` to see the fields. Stalwart probes only connect to loopback; they do not send mail, authenticate, or test STARTTLS. Set `sakura_stalwart_ports` and `sakura_stalwart_tls_host` explicitly. Docker uses the local Unix socket and does not print container commands or secrets. PHP checks syntax, not a FastCGI response. Cron counts candidate entries without showing commands or asserting job success. A missing endpoint or expected container list is incomplete, not a pass. No schedules are enabled or newly approved by this change.


### Reviewed diagnostic schedules

The scheduler now supports thirteen additional diagnostics that have been exercised on the fleet, alongside the existing diagnostics and detailed update audit. Use `sakura playbooks` to see the current allowlist. Example:

```bash
sakura createtask --name "TLS check" --playbook certyfikaty-audyt.yml --target example-host --frequency daily --time 07:15
sakura runtask "TLS check"
sakura enabletask "TLS check"
sakura status
```

For a manual, read-only inventory of local web TLS configuration, run:

```bash
sakura run certyfikaty-discover.yml --target example-host
```

This discovery report inspects only common local Nginx/Apache configuration paths, candidate TLS directives, public PEM certificate metadata, listening TCP processes, relevant running services, and ACME timer/lineage names. It does not read key files referenced by key-only directives into the report, send raw configuration, issue or install certificates, reload services, or make network probes. Unsupported characters are percent-encoded; oversized fields or collections are marked as truncated. Includes, application-specific TLS, containers, and certificates actually served on the network require separate verification. Treat paths and names as internal inventory data. The check is manual-only; it does not change the existing scheduled endpoint certificate audit.


Creating a task saves it disabled. Enabling runs the existing unattended test and refuses an error result. Warnings are allowed. The schedule uses the existing dedicated SSH key, report history and SMTP configuration. A test or scheduled execution can send email. Every execution revalidates the exact current inventory scope and required parameters; certificate and application checks require explicit valid settings for every selected host. Missing settings cause an error report without executing the playbook. A group target follows current inventory membership; choose a specific host for fixed scope. Avoid overlapping run times because scheduled runners wait up to 90 seconds for the shared lock, then fail explicitly.

The thirteen new choices are extended diagnostics, journal, OOM, systemd, SSH, sudo, listening ports, Wazuh agent, TLS certificates, Nginx, MySQL/MariaDB, Wazuh manager and GLPI. LibreNMS requires a validated poller freshness check first. Discovery, six newly added application checks, destructive/administrative operations and unverified checks remain manual-only. No timer is created or enabled by the code update itself.


### Application readiness before maintenance

```bash
sakura preflight --target linux
sakura preflight --target example-host
```

Preflight runs only configured application diagnostics, plus configured TLS/cron checks. No package operation, report persistence or SMTP delivery occurs. A host is READY only when at least one complete application diagnostic is configured and all selected checks return OK. Missing required settings, warning, incomplete measurement or execution failure blocks readiness. For example, LibreNMS requires a real independently maintained poller successful-run marker; Sakura does not fabricate it. Existing manually configured application parameters are reused.

The same gate is mandatory for Apply through Sakura's CLI and TUI for full, selected-package, controlled security and Oracle Linux DNF updates, plus controlled reboot. Apply is restricted to one host at a time; Preview remains unchanged and may target a compatible group. After preflight succeeds, Sakura revalidates the scope and configured checks before invoking the maintenance playbook. It runs the same diagnostic set afterward, even if maintenance returns an error, unless the run is interrupted/times out or settings change. A non-OK post-check makes the overall result ERROR; the report retains the original package/reboot result and the individual Before/After measurements. There is no automatic rollback or restart. A failed preflight records an error with maintenance attempted = No. The entire guarded sequence holds the existing local job lock; manual changes outside Sakura are not locked.

This is a Sakura controller guard, not a change to the standalone Ansible playbooks. Direct ansible-playbook invocation and arbitrary custom playbooks are outside its scope. It covers only explicitly configured diagnostics, does not discover or verify every application automatically, and HTTP status/greetings are not complete functional tests. Keep backups, access and a maintenance window. No existing timer is modified.

### SMTP Vault and report housekeeping

Existing SMTP configuration remains usable after upgrading. Migrate the current password explicitly without retyping it or sending mail:

```bash
sakura housekeeping status
sakura housekeeping migrate-smtp
sakura housekeeping status
```

Saving settings also encrypts the password. Sakura uses the existing private `~/.config/sakura-inventory/vault.key` and verifies encryption/decryption before replacing the settings atomically. The ciphertext is stored in `settings.json`, with no plaintext password field. A failed encryption leaves the original settings intact. Do not copy the key alongside backups of encrypted settings. Older backups and filesystem snapshots may contain the legacy plaintext password; review them and rotate the SMTP credential if appropriate. This protects at-rest settings, not against compromise of the controller account that can read the key. A downgrade to software that does not understand the ciphertext requires reconfiguring SMTP; do not restore plaintext backups casually.

Retention and automatic retry are disabled initially. To opt in:

```bash
sakura housekeeping configure --retention-days 90 --keep-latest 50 --retry on
sakura housekeeping prune
sakura housekeeping status
```

The example keeps reports for at least 90 days and always retains the newest 50 valid reports. The preview does not delete anything. Once enabled, housekeeping runs after existing scheduled report executions; there is no new timer. To remove eligible reports immediately, use `sakura housekeeping prune --apply --confirm PRUNE`. Only private, regularly named and parseable report files qualify. Failed or uncertain mail deliveries are preserved, as are unsafe/invalid files. Disable retention with `--retention-days 0` and retry with `--retry off`.

Safe automatic retries are limited to transient failures before SMTP message submission, with minimum delays of 15 minutes, 1 hour and 4 hours following each failed attempt, at most three retries per report and three attempts per housekeeping run. The actual retry time depends on scheduled runs; `sakura housekeeping retry` processes the same due queue on demand. A changed SMTP destination/account or recipient configuration prevents automatic retry. Failures after submission begins, partial recipient rejection, legacy errors without retry metadata and interrupted attempts require manual review/resend. No delivery guarantee or exactly-once claim is made. Retry does not execute playbooks. Manual CLI reports without mail are not queued. The existing TUI resend action remains available.


### CLI server management

```bash
sakura servers
sakura server show example-host
sakura server test example-host
sakura server add example-host --address 192.0.2.10 --user admin --os ubuntu --environment test --confirm ADD
sakura server edit example-host --environment production --confirm EDIT
sakura server sudo example-host --confirm SAVE
sakura server remove example-host --confirm REMOVE
```

CLI registration requires already provisioned key-based SSH access. The existing public key (the same one used by the TUI) must be authorized on the target account, and the target must have Python and sudo. For password-based bootstrap or manual registration use the existing TUI. Unknown SSH host keys require independently verifying the fingerprint on the server console and providing `--fingerprint SHA256:...`; a conflicting known_hosts entry is never silently replaced. The sudo password is requested interactively, not as a command-line argument, and is verified before saving it in Vault. `--port` selects a non-default SSH port; `--sudo-ws` selects the sudo.ws executable when needed.

Connection edits require successful SSH/Python and sudo checks. Renaming moves host_vars and blocks direct references in saved schedules. Removing an inventory entry retains its host_vars (including encrypted Vault data) and does not revoke SSH access or change the remote machine. Review and archive the retained host_vars manually before reusing a removed alias. An inventory backup is created for changes. Group-target schedules follow inventory membership, so review their scope after adding, removing or regrouping servers.

### Bash completion

```bash
source <(sakura completion bash)
```

Add the same line to your Bash startup file if desired. Completion reads only the local CLI definitions, repository playbook names, inventory aliases/groups, saved schedule IDs and supported parameter names. No network calls, playbook runs or password prompts are made during completion. No shell startup file is modified automatically.

### Release candidate and operational acceptance

See [RELEASE-CANDIDATE.md](RELEASE-CANDIDATE.md) for the threat model, controller test coverage, installation/upgrade notes and remaining production acceptance gates. Inventory host names may not collide with any group names. SSH and sudo tests must resolve exactly one host. TUI inventory mutations and configuration writes share the runner lock with CLI and scheduled execution; an open editing session may temporarily block a scheduled run, which fails rather than executing concurrently. The operator must review retained host_vars before reusing a removed alias. These local protections do not replace operating-system permissions or compensate for a compromised controller.


### Built-in report profiles

```bash
sakura reports list
sakura reports plan comprehensive --target linux
sakura reports run health --target linux
sakura reports run security --target linux --mail
sakura report --latest
```

A plan lists exact scopes and skipped checks without connecting to remote
hosts. A run creates one saved report; use --mail to send it. Comprehensive
includes health, security and explicitly configured application/backup checks,
not package updates. The separate updates profile refreshes Ubuntu APT
metadata only; it never installs packages. No profiles enable timers yet.
See [reporting framework](docs/REPORTING-V2.md) for scope and limitations.


### Custom profiles and schedules

```bash
sakura reports checks
sakura reports create custom-morning --title "Morning diagnostics" --checks oom-audyt.yml journal-audyt.yml
sakura reports show custom-morning
sakura reports plan custom-morning --target linux
sakura createtask --name "Morning diagnostics" --profile custom-morning --target linux --frequency daily --time 07:00
sakura enabletask "Morning diagnostics"
```

Creating a profile or job never starts a timer. Enabling tests unattended
execution first. Only previously reviewed diagnostics can be scheduled,
including the built-in routine profile; comprehensive and updates remain
manual. All scheduled checks must apply to every selected host. To edit or
delete a custom profile, first remove or change every referencing job.
In TUI open Report history / Report profiles or Schedules / Custom schedules.


### SSH access for scheduled execution

When a dedicated unattended key is configured, adding a server in CLI/TUI
authorizes its public key over the already verified interactive connection
and checks both interactive and unattended SSH/sudo before saving inventory.
The existing interactive key must work; no second fingerprint or password
prompt is needed. A configured automation key failure blocks registration.
Newly added authorization lines use OpenSSH restrict (no forwarding or PTY).
Existing authorized_keys entries are preserved, including restricted entries.
A public key may remain authorized if a subsequent registration step fails;
review the target account before retrying or manually revoking access.

Use sakura server test HOST or sakura ping --target linux to check both
access modes. If a previously registered SSH host lacks the automation key,
sakura server automation HOST --confirm AUTHORIZE installs the configured
public key and verifies unattended SSH/sudo using the stored Vault password.
Unknown or changed SSH host identity is not accepted. No private key leaves
the controller. If no automation key is configured, registration remains
available for manual use and reports NOT CONFIGURED; configure the key and
verify the fleet before enabling schedules.


### Controller backup and recovery

- sakura backup (or sakura backup create): create and verify a local snapshot.
- sakura backup list: list available snapshot IDs, revisions and sizes.
- sakura backup verify [ID]: verify SHA-256 and exact file coverage (latest if omitted).
- sakura restore [ID]: verified recovery preview; no live changes.
- sakura restore ID --destination /absolute/new-directory --confirm RESTORE:
  recover into a new private working directory using the same Git revision.
- sakura update: stop existing active managed timers, take a verified backup
  before fast-forwarding clean main, restore previously active timers.
  Persistent timers may catch up. No package changes.
- Settings > Controller backups offers the same snapshot and recovery actions.

Snapshots live in ~/sakura-backups/managed, outside the working directory.
They include inventory, ansible.cfg, host_vars, group_vars, local playbook
copies and tasks, sudo verification stamps, settings, reports, profiles,
saved jobs and managed systemd units/state as recovery evidence, and the
report viewer's publication settings (`publish.json`, `report-link.json`,
`publication-removed.json`; published copies are rebuilt, not backed up). They exclude
private SSH keys, Vault key, global known_hosts, transient runs, historical
inventory backups and arbitrary files outside the allowlist. Keep keys and
trusted host identities separately. The known Sakura Vault files must be
encrypted, and legacy plaintext SMTP must be migrated first. Other user
variables/configuration may contain secrets: snapshots are private (700/600),
not independently encrypted. Never upload them to Git. SHA-256 detects
corruption, not malicious modification by someone who controls the backup.

Recovery never overwrites a working directory, switches the launcher,
installs units, enables schedules, sends mail or executes remote playbooks.
It verifies local inventory/Vault decoding, report JSON and saved definitions;
it does not establish remote access or successful delivery. Use the same
controller user, trusted code revision and separately retained keys.
Review the recovered state before manually switching directories and
reinstalling/re-enabling reviewed schedules. Saved systemd files are evidence
only, not automatically executed. Full host loss also requires an independent
off-host backup of these data and keys; local copies alone are not disaster recovery.

Existing installations must refresh their managed launchers once with
bash install.sh "$HOME/ansible-lab" (use the actual working directory).
The original sakura-update launcher only runs git pull; after refresh it
invokes the guarded update command. Alternatively call sakura update directly.
Use an independently secured backup for the initial upgrade to this feature.


### Automated controller backups and retention (BR-05 / BR-06)

Scheduling is opt-in. The backup timer is a user systemd unit named
`sakura-ansible-backup.timer`; its service performs a local, verified
controller snapshot only. It never connects to inventory hosts, sends mail,
or changes report schedules. The existing user linger requirement applies.
Choose a time outside reporting and maintenance windows (Europe/Warsaw).
The shared execution lock rejects overlapping jobs; a missed/failed backup
must be investigated in the service journal. Persistent timers catch up after
downtime. No retry loop is installed.

```bash
sakura backup status
sakura backup schedule set --time 02:30
sakura backup schedule enable --confirm ENABLE
sakura backup schedule disable

sakura backup retention
sakura backup retention --days 30 --keep 7 --auto off
sakura backup prune
# Only after reviewing the preview:
sakura backup prune --confirm PRUNE
# Optional, explicitly enable pruning after successful scheduled snapshots:
sakura backup retention --days 30 --keep 7 --auto on --confirm PRUNE
```

The schedule is saved disabled; enabling it first creates and verifies a
backup. Disable it before changing the time. A configured backup timer is
included in controller snapshots and is paused/restored by guarded updates
alongside report timers. Recovered data include the policy but never activate
systemd units.

Retention defaults to 30 days and at least seven snapshots, with automatic
pruning OFF. A snapshot is eligible only if it is older than the age limit
AND outside the newest configured count (minimum two). All snapshots of the
current controller are verified before deletion; a corrupt snapshot stops
pruning. Foreign controller snapshots and non-managed directories are not
deleted. Preview never deletes anything. Manual and pre-update snapshots
do not trigger pruning; automatic pruning, when explicitly enabled, runs
only after successful scheduled creation. No per-revision pinning is provided:
retention may eventually remove old-revision snapshots. Keep independent
archives for long-term recovery.

`sakura backup status` shows policy, systemd state and latest manifest (not
a fresh integrity check). For failures, inspect
`journalctl --user -u sakura-ansible-backup.service`.
Use `sakura backup verify [ID]` to verify contents. Snapshots still live on
the controller and are not encrypted as a whole; off-host storage, independent
key protection and notifications remain separate work.
