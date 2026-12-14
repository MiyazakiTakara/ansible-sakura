# Przegląd prototypu Sakura Reports (issue #41)

Instrukcja przeglądu wizualnego, iteracja 2: system wizualizacji danych i
poprawki UX po pierwszym przeglądzie. Do akceptacji wizualnej: wykresy
(sekcja 2E), **D5** (silnik wykresów, ponowna ocena), **D11** (miejsce
„Visual summary”), **D12** (czytelne tytuły prac serwisowych) oraz nadal
**D6** (nazwy checków i tytuły ustaleń). D7 (progi w raporcie) wymaga osobnej
analizy technicznej i nie jest częścią tego przeglądu.

Prototyp działa wyłącznie na danych syntetycznych (hosty `db-01`, `web-01`…,
domeny `example.edu`). Logowanie jest symulowane, nie ma serwera ani API.

## 1. Uruchomienie podglądu (WSL → przeglądarka Windows)

W WSL, w katalogu repozytorium:

```sh
design/sakura-reports/tools/serve.sh          # port 8041
design/sakura-reports/tools/serve.sh 8050     # inny port
```

Następnie w przeglądarce Windows:

- katalog ekranów: <http://localhost:8041/prototype/index.html>
- aplikacja: <http://localhost:8041/prototype/app.html>
- zrzuty ekranów: <http://localhost:8041/screenshots/>

Serwer nasłuchuje tylko na `127.0.0.1` w WSL; Windows widzi go przez
przekierowanie localhost WSL2 (tryb `nat`). Zatrzymanie: `Ctrl+C` albo
`pkill -f 'http.server 8041'`.

Logowanie: dowolna nazwa użytkownika i hasło. Hasło `wrong` albo nazwa
`disabled` pokazują ten sam ogólny błąd logowania (celowo, bez ujawniania,
czy konto istnieje). Przycisk SSO loguje od razu.
Wylogowanie czyści sesję karty.

Motyw: przełącznik w górnym pasku (zapamiętywany w przeglądarce) albo
`?theme=dark` / `?theme=light` przed `#` w adresie, np.
`http://localhost:8041/prototype/app.html?theme=dark#/reports`.

Widok telefonu: narzędzia deweloperskie (F12) → tryb urządzenia, szerokość
390 px oraz 320 px.

## 2. Ścieżka przeglądu

Zalecana kolejność, ok. 45 minut (w tym ok. 15 minut na wykresy, sekcja E). Każdy wariant warto obejrzeć w obu motywach.

### A. Logowanie

| Adres (po `app.html`) | Co ocenić |
|---|---|
| `#/login?next=/reports/20261214T054005-550c618a9261` | Wejście z linku w e-mailu: czy jasne, który raport się otworzy; kolejność SSO, potem konto lokalne |
| `#/login?error=no_role` | Konto SSO bez roli `sakura-reports-viewer`: czy wiadomo, co zrobić |
| `#/login?error=invalid`, `rate_limited`, `expired`, `revoked`, `signed_out` | Treść komunikatów |

### B. Lista raportów: `#/reports`

- Czy kolumny wystarczą do wyboru raportu: czas zakończenia, tytuł i rodzaj,
  zakres, status raportu, najpoważniejsze ustalenie, liczby ustaleń.
- Filtry, wyszukiwanie (tytuł, ID, host, check), sortowanie, stronicowanie.
- Stany: `#/reports?state=empty`, `?state=loading`, `?state=error`,
  `?q=nothing-matches`.

### C. Szczegóły raportu: warianty

| Wariant | Adres | Na co patrzeć |
|---|---|---|
| Zbiorczy (comprehensive) | `#/reports/20261214T054005-550c618a9261` | Kluczowe liczby (21 ustaleń, status, pokrycie, hosty); czy „Requires attention” wystarcza do decyzji; Visual summary (16 wykresów); macierz Hosts (checki w wierszach) |
| Bezpieczeństwo | `#/reports/20261213T190900-fe1b3b106980` | Certyfikat wygasły (critical); host nieosiągalny `mail-01`: czy brak danych jest wyraźnie odróżniony od wyniku OK |
| Aktualizacje | `#/reports/20261212T060755-e6e92a8161e5` | Security vs pozostałe (bez sumowania z HOLD), kandydaci vs symulacja, HOLD osobno, kafelki restartu; Oracle Linux pominięty z powodu `unsupported_os` |
| Pojedynczy check TLS | `#/reports/20261211T054540-62b8e9f0fcf8` | Wykres dni do wygaśnięcia z progami 7/30 dni, strefa „wygasł”; tabela punktów końcowych |
| Prace serwisowe Before/After | `#/reports/20261210T210650-e57b93f3cfc7` | Tytuł „Package update, applied” i „Stored as”; status Before/After (PHP-FPM gorszy po pracach); pakiety stara → nowa wersja |
| Prace serwisowe z pomiarami (nowy) | `#/reports/20261211T210840-68fdf42a2a15` | Wiek heartbeat Moodle przed i po, z linią limitu; pakiet spoza planu widoczny w tabeli |
| Przebieg przerwany (timeout) | `#/reports/20261209T054615-c7fd02635545` | Checki niewykonane, kod 124, pokrycie częściowe |
| Kopie zapasowe | `#/reports/20261208T232020-d6dcff72b36b` | Niezgodna suma kontrolna; e-mail niewysłany |
| Bez ustaleń | `#/reports/20261208T053128-bd669946d722` | Czy „nic do zrobienia” jest czytelne i spokojne |
| Legacy (sprzed schema v2) | `#/reports/20261102T053210-a95d3fc31a98` | Oznaczenie „Not assessed”, brak wymyślonych ocen |
| Usunięty przez retencję | `#/reports/20261001T053012-3c0ffee00001` | Strona 410 |
| Nieprawidłowy raport | `#/reports/20261020T053009-badc0ffee000` | Raport odrzucony przez walidację |
| Nieznane ID | `#/reports/20990101T000000-000000000000` | Strona 404 |

Wszystkie powyższe adresy są też linkami w `prototype/index.html`.

### D. Interakcje do sprawdzenia w raporcie zbiorczym

1. Odznaczyć poziom „Medium” w filtrach ważności; wybrać host `mon-01`.
2. Rozwinąć ustalenie i kliknąć „View measurement”: otwiera się check
   z podświetlonym wierszem.
3. Zakładka Hosts: kliknięcie komórki macierzy przenosi do pomiaru.
4. „Only checks with problems” w Results.
5. Klawiatura: `Tab` od początku strony (pierwszy jest „Skip to content”),
   `Enter` rozwija ustalenia i checki.
6. „Expand all” / „Collapse all” przy ustaleniach i w Results.
7. „Copy ID” przy skróconym ID raportu (pełne ID trafia do schowka).
8. Execution: oś czasu przebiegów, tabela przebiegów i podsumowanie Ansible
   zwinięte.

### E. Wykresy (Visual summary)

W raporcie zbiorczym, sekcja „Visual summary” (druga w indeksie sekcji):

1. Każdy wykres ma tytuł w formie pytania. Czy pytania są właściwe i czy
   wykres na nie odpowiada?
2. Najechanie na słupek lub punkt pokazuje dokładną wartość; kliknięcie
   otwiera pomiar albo check w Results.
3. Klawiatura: `Tab` do wykresu (pojawia się ramka fokusu), strzałki przechodzą po
   wartościach (odczyt w dymku), `Enter` otwiera pomiar, `Esc` chowa dymek.
4. „Data table” pod każdym wykresem: ta sama treść w tabeli.
5. Chipy hostów nad wykresami: odznaczenie `mail-01` usuwa go ze wszystkich
   wykresów; „All hosts” przywraca. Ustalenia i Results nie są filtrowane.
6. Progi (linie przerywane) pochodzą z reguł oceny: dysk 75/90%, pamięć 85/95%,
   TLS 30/7 dni.
7. Na telefonie (390 px) wykresy w jednej kolumnie, legenda donuta pod
   wykresem, mniej podziałek osi.

Do oceny:

- Czy wykresy pomagają szybciej znaleźć problem niż same tabele?
- Czy któryś wykres jest zbędny albo mylący? (Zasada: wykres tylko tam, gdzie
  dane go uzasadniają; przy 1–2 ustaleniach lub jednym hoście wykresów nie ma.)
- Kolory: status (zielony/bursztynowy/czerwony), ważność (od ciemnego
  bordowego), kategorie (śliwka, bursztyn, morski, fiolet, zieleń), skala
  śliwkowa w mapie cieplnej. Czy rozróżnialne w obu motywach?
- Czy raport zbiorczy nie jest za długi? (Można domyślnie zwinąć część grup,
  D11.)

Linie, obszary i sparkline są zaprojektowane na przyszłą historię raportów,
ale nie są pokazywane: wersja 1.1 nie przechowuje historii, a prototyp jej nie
generuje.

## 3. Pytania do decyzji

### D2: kierunek wizualny

- Czy śliwkowy akcent i szaro-różowe tła (z obecnego e-maila Sakury) pasują
  do narzędzia administracyjnego, w obu motywach?
- Czy IBM Plex Sans/Mono jest czytelny w tabelach i identyfikatorach?
- Czy gęstość informacji jest właściwa (za dużo / za mało powietrza)?
- Czy wskaźnik ważności (4 słupki) jest zrozumiały bez legendy?
- Czy pas kluczowych liczb (ustalenia, status, pokrycie, hosty) przyciąga
  uwagę jako pierwszy?

### D5: silnik wykresów (ponowna ocena)

Rekomendacja: jeden wspólny silnik, Apache ECharts 6.1.0, okrojona lokalna
paczka SVG (213 KB gzip), bez CDN. Porównanie z własnym CSS/SVG (utrzymanie,
interaktywność, dostępność, bezpieczeństwo, rozmiar): DESIGN.md, sekcja 5a.
Wersje poniżej 6.1.0 mają lukę XSS (GHSA-fgmj-fm8m-jvvx), dlatego 6.1.0.

### D11: Visual summary

- Osobna sekcja zaraz po „Requires attention”, z chipami hostów, które
  zawężają tylko wykresy. Czy to dobre miejsce, czy wykresy powinny być przy
  checkach?

### D12: tytuły prac serwisowych

- `aktualizacje-pakiety.yml | Apply` → „Package update, applied”, Preview →
  „preview only”; oryginalny tytuł jako „Stored as”. Mapa nazw:
  `prototype/js/core.js`, `S.reportTitle`.

### D6: nazwy i tytuły

- Nazwy checków: `prototype/js/core.js`, obiekt `S.CHECKS` (klucz to plik
  playbooka, np. `ssh-audyt.yml` → „SSH configuration”).
- Tytuły ustaleń: `prototype/js/core.js`, obiekt `S.RULES` (klucz to
  `rule_id`, np. `disk.capacity` → „Filesystem nearly full”).
- Rekomendacje nie są tu do oceny: pochodzą z reguł oceny bez zmian.

## 4. Zgłaszanie uwag

Najlepiej komentarzem w Draft PR, z adresem ekranu, motywem i szerokością
okna, np. „`#/reports/20261213T190900-fe1b3b106980`, dark, 390 px: …”.
Dla D6 wystarczy lista „klucz → proponowana nazwa”.

## 5. Znane ograniczenia prototypu

- Renderowanie w przeglądarce (produkcja: po stronie serwera, D9).
- Adresy z `#` (produkcja: `/reports/<id>`, D10).
- 15 raportów na stronę, by pokazać stronicowanie (produkcja: 25, D8).
- Progi reguł zapisane w UI według wersji reguł (D7, do analizy).
- Brak testów czytnikiem ekranu i na fizycznym telefonie (także odczytu
  wykresów strzałkami).
- Wykresy budowane dla szerokości okna przy renderowaniu; po obrocie telefonu
  układ odświeża się przy następnym renderze.
