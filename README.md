# Ansible Sakura

Małe narzędzie konsolowe do zarządzania inventory Ansible. Bez WWW, agentów, bazy danych i dodatkowych bibliotek Pythona.

## Instalacja na Linux

Wymagania: Python 3.9+, curses, OpenSSH (klient i ssh-keygen/ssh-keyscan), ansible-core 2.20 (playbooki), Ansible Vault. Na kontrolerze używaj zwykłego użytkownika administracyjnego, nie roota. Na serwerze docelowym wymagany jest Python 3.9+, SSH oraz dostęp do sudo; obecna rejestracja obsługuje IPv4, klucze Ed25519 i Ubuntu / Oracle Linux.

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

Polecenia `sakura` i `sakura-update` działają z dowolnego katalogu. Instalator zapisuje je w `~/.local/bin` i nie nadpisuje obcych poleceń o tych nazwach. Jeśli masz już zainstalowaną aplikację, uruchom jednorazowo `git -C ~/ansible-sakura pull --ff-only`, a następnie `bash ~/ansible-sakura/install.sh ~/ansible-lab`. Jeżeli katalog `~/.local/bin` nie znajduje się w PATH, użyj powyższego `export` w bieżącej sesji i upewnij się, że jest dodawany przez konfigurację powłoki po zalogowaniu. `sakura-update` pobiera wyłącznie kod przez Git, bez wymuszania nadpisania lokalnych zmian.

Aplikacja w katalogu roboczym jest dowiązaniem do repozytorium. Nowe lub brakujące playbooki instaluje ponowne `bash install.sh ~/ansible-lab`. Aby świadomie zastąpić istniejące playbooki wersjami z repozytorium, użyj `bash install.sh ~/ansible-lab --refresh-playbooks`. Instalator robi ich kopie w backups/.

## Obsługa

Menu obsługiwane jest strzałkami, Enter i Esc. Dodawanie przez SSH: podaj IP i użytkownika, zweryfikuj odcisk klucza SSH na zaufanej konsoli, podaj wspólne hasło SSH i sudo, wybierz nazwę i środowisko. Aplikacja dodaje klucz publiczny do authorized_keys, sprawdza Ansible ping i sudo (id -u), szyfruje hasło i zapisuje inventory. Możliwa jest również rejestracja ręczna. Dla istniejących maszyn użyj „Haslo sudo / Vault”. Usunięcie hosta usuwa również jego plik Sakura Vault, lecz nie usuwa klucza SSH z serwera. Anulowanie po przygotowaniu SSH może pozostawić klucz na hoście.

Edycja serwera: zmień nazwę, adres IPv4, użytkownika, port SSH lub środowisko. Zmiana nazwy przenosi `host_vars` i zachowuje zaszyfrowane hasło. Zmiana danych połączenia wymaga poprawnego klucza hosta, działającego dostępu kluczem SSH, a dla hosta z zapisanym hasłem również ponownego podania hasła sudo. Wpis inventory jest zapisywany po pozytywnych testach. Dla kontrolera lokalnego pola SSH nie są edytowane.

Menu „Test SSH i sudo” umożliwia sprawdzenie pojedynczego hosta lub wszystkich hostów. Test nie zmienia konfiguracji zdalnych maszyn. Przy błędzie SSH test sudo jest pomijany; brak hasła jest raportowany osobno. Wynik ostatniego wykonanego testu sudo jest zapamiętywany.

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

## Testy

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh
```

Testy lokalne nie zastępują rejestracji rzeczywistego serwera i testu sudo. Uruchom pierwszy raz na maszynie testowej.
