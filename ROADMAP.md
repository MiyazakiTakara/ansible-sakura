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
