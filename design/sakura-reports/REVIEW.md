# Przegląd prototypu Sakura Reports (issue #41)

Instrukcja przeglądu wizualnego, iteracja 3. To ostatnia, ograniczona
iteracja projektowa: zwijane grupy wykresów, krótsze raporty Comprehensive i
Security, lepsze wykorzystanie siatki, cykl życia wykresów i test na 40
hostach (sekcja 2F).

Do potwierdzenia zostały dwie decyzje:

- **D5**, zaakceptowana warunkowo. Weryfikacja zależności jest zrobiona
  (sekcja 3).
- **D11**, zaakceptowana ze zwijanymi grupami. Do obejrzenia jest działanie
  grup.

D1–D4, D6, D8–D10 i D12 są zaakceptowane. D7 (progi w raporcie) czeka na
analizę techniczną, która jest etapem 0 planu w `IMPLEMENTATION-PLAN.md`.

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

Zalecana kolejność, ok. 45 minut (w tym ok. 15 minut na wykresy, sekcja E). Przy samej iteracji 3 wystarczy sekcja F, ok. 15 minut. Każdy wariant warto obejrzeć w obu motywach.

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
- Długość raportu zbiorczego: rozwiązana w iteracji 3 zwijanymi grupami
  (sekcja F).

Linie, obszary i sparkline są zaprojektowane na przyszłą historię raportów,
ale nie są pokazywane: wersja 1.1 nie przechowuje historii, a prototyp jej nie
generuje.

### F. Iteracja 3: grupy, długość i skala

Raport zbiorczy: `#/reports/20261214T054005-550c618a9261`.

| Co | Jak sprawdzić | Czego oczekiwać |
|---|---|---|
| Domyślnie otwarte grupy | Wejdź w raport zbiorczy, potem w Security (`20261213T190900-fe1b3b106980`), Health (`20261209T054615-c7fd02635545`) i Updates (`20261212T060755-e6e92a8161e5`) | Zawsze Findings oraz grupa właściwa dla raportu (Measurement results, Security and exposure, System resources, Updates); pozostałe zwinięte z liczbą wykresów w nagłówku |
| Expand all groups / Collapse all groups | Przyciski nad grupami | Otwiera lub zamyka wszystkie grupy naraz |
| Leniwe wykresy | Otwórz zwiniętą grupę | Wykresy pojawiają się od razu w pełnej szerokości; zamknięcie zwalnia je (sprawdzone testem) |
| Zakres filtra hostów | Odznacz jeden chip | Pod chipami „Showing 5 of 6 hosts: …” i informacja, że filtr dotyczy tylko Visual summary; w nagłówku każdej grupy „5 of 6 hosts”; Requires attention bez zmian |
| Krótsze raporty | Results by check w raporcie zbiorczym | Otwarte tylko checki z ustaleniem high/critical albo wynikiem Error/Unknown; pozostałe zwinięte z liczbami w nagłówku. Expand all pokazuje wszystko |
| Siatka | System resources w raporcie Health | Pojedynczy wykres w wierszu zajmuje całą szerokość; karty w wierszu mają równą wysokość |
| Zmiana rozmiaru i obrót | Zwęź okno albo przełącz tryb urządzenia 390 ↔ 800 px | Wykresy dopasowują się bez przeładowania |
| 40 hostów | `app.html?fixtures=scale#/reports` (powrót: `?fixtures=default`) | Baner „Scale-test data”; chipy pod „Choose hosts”; wykresy rankingowe do 20 wierszy z notką, które pokazują; wiersze OK zwinięte pod „Show n more hosts with an OK result”; hosty z ustaleniami zawsze widoczne |

Nowe zrzuty: `21-report-comprehensive-groups-expanded`,
`22-scale-comprehensive-40-hosts`, `23-scale-security-40-hosts`,
`24-mobile-scale-report`, każdy w obu motywach.

Długość strony przed zmianami i po nich:

| Raport | Desktop | Telefon |
|---|---|---|
| Comprehensive | o 24% krótszy | o 28% krótszy |
| Security | o 16% krótszy | o 17% krótszy |

Żadne dane ani rekomendacje nie zostały usunięte.

## 3. Pytania do decyzji

### D2: kierunek wizualny

- Czy śliwkowy akcent i szaro-różowe tła (z obecnego e-maila Sakury) pasują
  do narzędzia administracyjnego, w obu motywach?
- Czy IBM Plex Sans/Mono jest czytelny w tabelach i identyfikatorach?
- Czy gęstość informacji jest właściwa (za dużo / za mało powietrza)?
- Czy wskaźnik ważności (4 słupki) jest zrozumiały bez legendy?
- Czy pas kluczowych liczb (ustalenia, status, pokrycie, hosty) przyciąga
  uwagę jako pierwszy?

### D5: silnik wykresów, wynik weryfikacji zależności

Szczegóły i polecenia do powtórzenia są w `tools/echarts/README.md`.

- **Zależności w paczce:** echarts 6.1.0 (Apache-2.0), zrender 6.1.0
  (BSD-3-Clause) i tslib 2.3.0 (0BSD). esbuild 0.25.12 (MIT) służy tylko do
  budowania.
- **Podatności:** `npm audit` nie zgłasza żadnej. W GitHub Advisory Database:
  - echarts: luka XSS GHSA-fgmj-fm8m-jvvx dotyczy wersji poniżej 6.1.0, więc
    nie tej;
  - zrender: GHSA-fhv8-fx5f-7fxf dotyczy wersji 5.0.0–5.2.0 oraz 4.3.2 i
    starszych;
  - esbuild: zakresy aktywnych zgłoszeń nie obejmują 0.25.12;
  - tslib: brak zgłoszeń.
- **Licencje:** w katalogu `prototype/vendor/echarts/` dodałem licencje
  zrender i tslib. Licencja BSD-3 wymaga dołączania noty przy dystrybucji.
- **Powtarzalność:** `package-lock.json` przypina wersje, a czysta instalacja
  z `npm ci` daje paczkę identyczną bajt w bajt (SHA-256 `f8e9aa3e…`).
  Biblioteka nadal jest serwowana lokalnie, bez CDN.

Pytanie: czy po tej weryfikacji akceptujecie D5 bez warunku?

### D11: Visual summary ze zwijanymi grupami

Opis jest w DESIGN.md, sekcja 5b.

- Czy wybór grupy otwieranej domyślnie dla danego rodzaju raportu jest
  właściwy?
- Czy próg 20 wierszy w wykresach rankingowych przy dużej liczbie hostów jest
  odpowiedni?

### Stan pozostałych decyzji

- **Zaakceptowane:** D1–D4, D6, D8–D10 i D12.
- **D7:** etap 0 planu implementacji.

## 4. Zgłaszanie uwag

Najlepiej komentarzem w Draft PR, z adresem ekranu, motywem i szerokością
okna, np. „`#/reports/20261213T190900-fe1b3b106980`, dark, 390 px: …”.
Dla D6 wystarczy lista „klucz → proponowana nazwa”.

## 5. Znane ograniczenia prototypu

- Renderowanie w przeglądarce (produkcja: po stronie serwera, D9).
- Adresy z `#` (produkcja: `/reports/<id>`, D10).
- 15 raportów na stronę, by pokazać stronicowanie (produkcja: 25, D8).
- Progi reguł są zapisane w UI według wersji reguł (D7, etap 0 planu).
- Nie było testów czytnikiem ekranu ani na fizycznym telefonie, także dla
  odczytu wykresów strzałkami (etap 9 planu).
- Przełącznik danych testowych `?fixtures=scale` istnieje tylko w prototypie i
  używa `document.write`.
