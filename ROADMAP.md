# Sakura Ansible: etap II

Status: plan, bez wdrożenia. Jedna nazwa produktu dla inventory, uruchamiania zadań, harmonogramów i raportów. Repozytorium pozostaje `ansible-sakura`. Nie budujemy panelu WWW, nie korzystamy z Semaphore UI, nie dodajemy agentów ani bazy danych.

## Kolejność prac

- [ ] Wspólny runner: kod wyjścia, czas, wyniki hostów i błędy również przy przerwanym wykonaniu; blokada kolidujących zadań uruchamianych przez runner.
- [ ] Raportowanie: uporządkowane wyniki JSON, lokalne raporty HTML i tekstowe, jednolita nazwa Sakura Ansible, bez surowych sekretów w wiadomościach. Domyślna retencja do uzgodnienia: logi 30 dni, podsumowania 365 dni.
- [ ] SMTP: konfiguracja i poświadczenia poza repozytorium, weryfikowane TLS, test wysyłki, lokalna kolejka raportów do ponowienia niezależnie od wykonania playbooka.
- [ ] Diagnostyka: dostępność, dyski, RAM, usługi, aktualizacje, blokady pakietów i wymagane restarty; odróżnienie braku danych od poprawnego wyniku.
- [ ] Harmonogram systemd: osobny dostęp SSH bez nadzoru, test po restarcie kontrolera, jeden dzienny przebieg diagnostyki i audytu z raportem po zakończeniu obu zadań, raport tygodniowy i retencja. Proponowane godziny lokalne: dzienny 06:30, tygodniowy poniedziałek 07:00, retencja niedziela 03:00. Nie włączać harmonogramu przed testami i konfiguracją lokalną.
- [ ] Polecenia konsolowe: zachować sakura i sakura-update; zaplanowane sakura-run, sakura-audit, sakura-health, sakura-security, sakura-upgrade, sakura-reboot, sakura-report, sakura-history.
- [ ] Aktualizacje: raport zmian wersji, stan usług i restart; zachować HOLD Wazuh i Zabbix, produkcja wymaga jawnej zgody i aktualnych kopii zapasowych. Bez automatycznych pełnych aktualizacji i restartów. Automatyczne poprawki security wyłącznie po osobnej decyzji.
- [ ] Testy i wdrożenie: CI, testy awarii i niedostępnych hostów, błędu SMTP, blokady równoległych operacji, zadań bez sesji SSH oraz harmonogramu po restarcie; instrukcja instalacji i wycofania.

## Zasady

Używać istniejącego inventory i Vault. Zachować ścieżki i nazwy plików potrzebne do zgodności wstecznej. Nie publikować rzeczywistych adresów hostów, haseł, kluczy, konfiguracji SMTP ani raportów produkcyjnych. Raportowanie nie zastępuje monitoringu ani testów funkcjonalnych aplikacji. Błąd wysyłki nie może powodować ponownej instalacji pakietów. Raporty dowolnych playbooków nie mogą automatycznie rozsyłać ich surowego wyjścia; wymagane jawnie wybrane bezpieczne pola i respektowanie no_log.

Raporty i harmonogram są częścią Sakura Ansible, a nie osobnymi produktami.


## Backlog playbooków — wybór z 10.12.2026

Status: 28 plików przygotowanych na gałęzi rozwojowej; odbiór i wdrożenie jeszcze nieukończone. Nie są to aktywne harmonogramy. Kolejność grup i warunki odbioru poniżej stanowią propozycję realizacji, nie zgodę na zmiany produkcyjne.

### A. Diagnostyka systemu (6)

- [ ] `diagnostyka-rozszerzona.yml` — CPU, RAM, SWAP, dyski, inode.
- [ ] `journal-audyt.yml` — błędy systemowe z ostatnich 24 godzin.
- [ ] `oom-audyt.yml` — procesy zakończone z powodu braku pamięci.
- [ ] `systemd-audyt.yml` — uszkodzone usługi i nieaktywne timery, z uwzględnieniem tego, które jednostki powinny być aktywne.
- [ ] `certyfikaty-audyt.yml` — ważność certyfikatów TLS, kontrola wskazanych endpointów i progów wygaśnięcia.
- [ ] `mount-audyt.yml` — dostępność oczekiwanych zamontowanych zasobów, z ograniczonym czasem kontroli.

### B. Bezpieczeństwo (6)

- [ ] `ssh-audyt.yml` — konfiguracja bezpieczeństwa SSH.
- [ ] `sudo-audyt.yml` — użytkownicy z uprawnieniami administracyjnymi.
- [ ] `porty-audyt.yml` — otwarte porty i nasłuchujące procesy.
- [ ] `lynis-audyt.yml` — audyt bezpieczeństwa systemu; instalacja narzędzia wymaga osobnej zgody.
- [ ] `konfiguracja-integralnosc.yml` — wykrywanie zmian konfiguracji względem świadomie zatwierdzonego punktu odniesienia.
- [ ] `wazuh-agent-audyt.yml` — stan i wersja agenta Wazuh.

### C. Diagnostyka aplikacji (8)

- [ ] `nginx-diagnostyka.yml` — konfiguracja i dostępność HTTP.
- [ ] `mysql-diagnostyka.yml` — gotowość bazy danych MySQL/MariaDB.
- [ ] `postgresql-diagnostyka.yml` — gotowość PostgreSQL.
- [ ] `wazuh-diagnostyka.yml` — komponenty Wazuh.
- [ ] `moodle-diagnostyka.yml` — Moodle i cron.
- [ ] `keycloak-diagnostyka.yml` — dostępność SSO.
- [ ] `librenms-diagnostyka.yml` — poller i dispatcher.
- [ ] `glpi-diagnostyka.yml` — dostępność GLPI.

Kontrole aplikacyjne mają wykorzystywać jawnie wskazane hosty i endpointy, rozróżniać dostępność od gotowości oraz służyć również do weryfikacji przed i po aktualizacjach. Nie instalować brakujących zależności ani zmieniać konfiguracji automatycznie.

### D. Kopie zapasowe (2)

- [ ] `backup-konfiguracji.yml` — archiwizacja konfiguracji, z ochroną sekretów i uprawnień, jawnie wskazanym miejscem docelowym i zakresem.
- [ ] `backup-weryfikacja.yml` — weryfikacja poprawności kopii; rozróżnić kontrolę dostępności, integralności i faktyczne odtworzenie. Nie odtwarzać na produkcji.

### E. Konserwacja i operacje administracyjne (6)

- [ ] `aktualizacje-dnf.yml` — aktualizacje Oracle Linux, audyt/symulacja i jawnie zatwierdzana instalacja bez automatycznego restartu.
- [ ] `logi-czyszczenie.yml` — kontrolowane czyszczenie logów z zachowaniem uzgodnionej retencji i wymagań audytowych.
- [ ] `apt-czyszczenie.yml` — czyszczenie cache pakietów, bez automatycznego usuwania zainstalowanych pakietów.
- [ ] `kernel-czyszczenie.yml` — usuwanie starych kerneli z ochroną aktualnie uruchomionego kernela i wersji awaryjnej.
- [ ] `usluga-restart.yml` — kontrolowany restart wybranej usługi z kontrolą jej stanu.
- [ ] `usluga-reload.yml` — przeładowanie wybranej usługi po walidacji konfiguracji, bez automatycznego zastępowania reload przez restart.

### Zasady realizacji backlogu

- Wykorzystywać istniejący katalog `playbooks/`, inventory, Vault, runner, TUI, historię i raporty SMTP. Bez nowej bazy danych, osobnych definicji zadań i dodatkowego silnika automatyzacji.
- Preferować standardowe moduły Ansible i sprawdzone role, gdy upraszczają implementację; nie kopiować całych zewnętrznych systemów zarządzania.
- Najpierw testy lokalne i homelab (Proxmox), następnie osobno zatwierdzony test na Akademii (VMware). Ubuntu i Oracle Linux sprawdzać odpowiednio do obsługiwanego zakresu.
- Diagnostyka i audyty mogą zostać dopuszczone do harmonogramów dopiero po weryfikacji działania i raportowania. Samo dodanie pliku YAML nie nadaje zgody na automatyczne wykonanie.
- Operacje zmieniające stan systemu, usuwające dane, wykonujące kopie lub wpływające na dostępność usług wymagają określenia zakresu, testów i świadomego dopuszczenia. Dla operacji destrukcyjnych lub aktualizacji stosować podgląd planu tam, gdzie jest możliwy, oraz jawne potwierdzenie wykonania. Nie planować automatycznych aktualizacji ani restartów produkcji.
- Raporty muszą odróżniać wynik poprawny, ostrzeżenie, błąd, brak pomiaru i brak zastosowania. Nie zapisywać surowego wyjścia zawierającego sekrety, pełnych konfiguracji lub danych uwierzytelniających.
- Pozostałe prace z dotychczasowego planu (gotowość aplikacji, szyfrowanie poświadczeń SMTP, retencja i ponowienia wysyłki) pozostają w zakresie rozwoju. Rozbudowę CLI odłożyć do osobnego etapu.

**Stan odbioru:** kod 28 playbooków i integracja raportów na gałęzi rozwojowej. Pola pozostają odznaczone do zakończenia testów w homelabie. Bez wdrożenia produkcyjnego i bez zmian harmonogramów.


## CLI (etap rozpoczęty 10.12.2026)

- [x] Polecenia listowania, stanu, historii, testów dostępu i ręcznego uruchamiania.
- [x] Polecenia tworzenia, edycji, uruchamiania, włączania, wyłączania i usuwania dopuszczonych harmonogramów.
- [x] Zbiorcze `sakura check` z kontrolą lokalną, składnią playbooków i diagnostyką wybranej floty, bez Apply i bez SMTP.
- [ ] Odbiór CLI na rzeczywistym kontrolerze i serwerach; operacje dodawania/edycji serwerów i konfiguracji poświadczeń pozostają na razie w TUI.

## Parametry playbooków

- [x] Walidowane parametry hosta w istniejącym host_vars, osobny plik obok Vault, weryfikacja efektywnego inventory i kopia poprzednich ustawień.
- [x] Edycja z konsoli i CLI (config schema/list/show/set/set-many/reset).
- [ ] Odbiór na kontrolerze; konfiguracja faktycznych endpointów, usług, certyfikatów i kopii. Bez automatycznego wykrywania i bez włączania harmonogramów.

## Rozpoznawanie infrastruktury i kolejne audyty

- [x] CLI `sakura discover --target linux`, propozycje brakujących parametrów bez automatycznego zapisu.
- [x] Apache, Stalwart, Semaphore, Docker, PHP-FPM i cron: pliki diagnostyczne, parametry i raportowanie.
- [ ] Odbiór nowych audytów na rzeczywistych hostach, weryfikacja adresów i oczekiwanych usług oraz dopuszczenie sprawdzonych kontroli do harmonogramów.

## Harmonogramy sprawdzonych audytów

- [x] Rozszerzenie istniejącego mechanizmu o 13 audytów sprawdzonych na flocie; kontrola zakresu i wymaganych parametrów przed wykonaniem, bez operacji administracyjnych.
- [ ] Odbiór tworzenia, ręcznego uruchomienia i włączenia nowego harmonogramu na kontrolerze. Pozostałe kontrole po odbiorze.

## Kontrole przed i po pracach administracyjnych

- [x] `sakura preflight` bez zmian na hostach, integracja skonfigurowanych kontroli przed i po Apply aktualizacji oraz restartu.
- [x] Blokada Apply przy niepełnym pomiarze, pojedynczy host, raport Before/After, bez automatycznego rollbacku.
- [ ] Odbiór preflight na Akademii i rzeczywisty test Apply wyłącznie w środowisku testowym.

## Poświadczenia SMTP i historia raportów

- [x] Szyfrowanie hasła SMTP istniejącym kluczem Vault, migracja i weryfikacja bez wysyłki maila.
- [x] Retencja z podglądem, ochroną nieudanych wysyłek i zachowaniem najnowszych raportów; domyślnie wyłączona.
- [x] Ograniczone ponowienia jednoznacznych błędów sprzed wysłania SMTP; domyślnie wyłączone.
- [ ] Odbiór migracji i polityki na kontrolerze, test rzeczywistej dostawy SMTP.

## Zarządzanie hostami przez CLI

- [x] Dodawanie przygotowanych hostów SSH, edycja, zmiana nazwy, test, zapis hasła sudo, usuwanie z inventory.
- [x] Autouzupełnianie Bash: polecenia, opcje, hosty, grupy, playbooki, identyfikatory harmonogramów i klucze parametrów.
- [ ] Odbiór rzeczywistych połączeń SSH i sudo na kontrolerze. Bootstrap przez hasło pozostaje dostępny w TUI.

## Kandydat do 1.0

- [x] Ukierunkowany przegląd zabezpieczeń: zakres SSH/sudo, blokady TUI/CLI, uprawnienia Vault i kopii inventory, rewalidacja harmonogramów, kompatybilność raportów.
- [x] Dodany test integracyjny instalacji i rzeczywistego lokalnego Ansible oraz dokumentacja odbioru (`RELEASE-CANDIDATE.md`).
- [ ] Zielone CI całego kandydata i odbiór rzeczywistego kontrolera, SMTP, timerów oraz operacji Apply na testowej VM.
- [ ] Wydanie stabilne 1.0 po akceptacji.


## Reporting framework — zakres 1.0 (11.12.2026)

- [x] RF-01: wersjonowany model raportu i rozdzielenie wyników kontroli (odbiór CI i kontrolera osobno).
- [x] RF-02: rejestr kontroli, schematy metryk i adaptery istniejących playbooków (odbiór CI i kontrolera osobno).
- [x] RF-03: jawne reguły oceny, klasyfikacja i rekomendacje (odbiór CI i kontrolera osobno).
- [x] RF-04: profile wielosekcyjne, agregacja i kompletność pomiarów (odbiór CI i kontrolera osobno).
- [x] RF-05: CLI/TUI, harmonogramy profili i zgodność dotychczasowych maili (odbiór CI i kontrolera osobno).
- [ ] RF-06: audyt i test migracji/rollbacku w CI; odbiór kontrolera oraz TUI pozostaje otwarty (docs/REPORTING-V2.md).

Plan: docs/REPORTING-V2.md. Panel WWW i link do konkretnego szczegółowego
raportu po 1.0; historia problemów i trendy w kolejnych wydaniach.
Nie uruchamiać aktualizacji ani restartów Akademii w ramach odbioru.
