# CompServer

**CompServer** to backend REST API zbudowany w FastAPI połączony z cyklicznym silnikiem scrapującym oferty hurtowni internetowych do bazy danych MySQL. Stanowi serwer danych dla aplikacji desktopowej **Comp** oraz innych klientów HTTP, automatyzując indeksowanie linków produktowych, pobieranie nazw i aktualizację cen netto/brutto z wielu hurtowni.

## Główne funkcje

- **REST API (`FastAPI` + automatyczna dokumentacja Swagger `/docs` i ReDoc `/redoc`)**:
  - `GET /health` — kontrola stanu działania serwisu (`{"status": "ok"}`).
  - `GET /produkty` — lista unikalnych produktów (`kod`, `nazwa`) z paginacją (`limit` `1–1000`, domyślnie `100`; `offset` ≥ `0`), filtrem dokładnego kodu (`kod`), wyszukiwaniem (`q`: wszystkie słowa frazy muszą wystąpić w nazwie bez względu na wielkość liter, z bezpiecznym escapowaniem znaków `LIKE`; dla fraz złożonych wyłącznie z cyfr ASCII bez dopasowań w nazwach działa automatyczny fallback na wyszukiwanie fragmentu kodu) oraz deterministycznym sortowaniem (`kod`, `nazwa_asc`, `nazwa_desc`, `cena_asc`, `cena_desc` według najniższej ceny brutto — produkty bez ofert trafiają na koniec).
  - `GET /produkty/count` — liczba produktów pasujących do opcjonalnego filtru `q` (z tą samą logiką co `GET /produkty`).
  - `GET /produkty/oferta` — lista ofert (`hurtownia`, `cena_netto`, `cena_brutto`, `jednostka`) z opcjonalnym filtrowaniem po `hurtownia_id` oraz dokładnym kodzie `kod`.
  - `GET /produkty/cena` — pojedyncza oferta dla wskazanej nazwy hurtowni (bez względu na wielkość liter) oraz dokładnego kodu produktu (`404`, jeśli nie znaleziono rekordu).
- **Cykliczny harmonogram scrapowania (`JobScheduler` / APScheduler w strefie UTC)**:
  - **`refresh_product_links` (`RefreshProductLinksTask`)**: uruchamiany natychmiast po starcie serwera, następnie co `1` dzień. Pobiera adresy hurtowni z tabeli `hurtownia`, wielowątkowo przeszukuje strony paginowane (`/{numer}`, maks. `500` stron), zbiera linki `.html` (z pominięciem `/category/`), wykrywa koniec katalogu (`404` lub powtórzenie sygnatury strony w `CrawlState`), sprawdza limit długości (`≤ 255` znaków) i atomowo zastępuje linki danej hurtowni w `productlinks` (w przypadku błędu poprzednie linki pozostają nienaruszone).
  - **`refresh_product_names` (`RefreshProductNamesTask`)**: pierwsze uruchomienie po `5` minutach od startu, następnie co `96` godzin. Przetwarza unikalne linki w partiach po `200`, wyciąga nazwę z nagłówka `<h1>` oraz „Kod producenta” (`ProductPageParser`), waliduje dane (`ProductValidator`) i zapisuje wyłącznie brakujące kody do `nazwy_produktow` (z fallbackiem zapisu pojedynczego przy błędzie partii).
  - **`refresh_products` (`RefreshProductsTask`)**: pierwsze uruchomienie po `10` minutach od startu, następnie co `12` godzin. Pobiera zapisane linki z `productlinks` (domyślnie ograniczone do `products_links_limit = 100` na hurtownię w trybie testowym; `None` = bez limitu), parsuje kod producenta, parę cen brutto/netto (`PriceParser`) i jednostkę (`szt` / `kg`), waliduje zakresy (`DECIMAL(10,2)`, kod `≤ 13` znaków) i wykonuje operację insert/update w tabeli `produkt`.
  - Ochrona przed nakładaniem się uruchomień: `max_instances=1`, `coalesce=True`, `misfire_grace_time=3600`.
- **Odporna warstwa HTTP (`HttpSessionProvider`, `ParallelPageFetcher`)**:
  - Dedykowana sesja `requests.Session` na wątek (`threading.local`), domyślnie `5` wątków.
  - Automatyczne ponawianie żądań `GET` (`3` próby, `backoff_factor=1.0`, respektowanie nagłówka `Retry-After`) dla kodów `429, 500, 502, 503, 504`, timeout `(10, 30)` s.
- **Zarządzanie cyklem życia (`lifespan`)**: automatyczne tworzenie schematu tabel przy starcie (`Base.metadata.create_all`), uruchamianie i oczekiwanie na bezpieczne zakończenie zadań harmonogramu (`scheduler.shutdown(wait=True)`) oraz zwalnianie połączeń bazodanowych (`engine.dispose()`) przy zamykaniu.

## Stos technologiczny

| Kategoria | Technologia / Biblioteka | Szczegóły z repozytorium |
| :--- | :--- | :--- |
| Język i środowisko | Python 3.10+ | Środowisko `.venv` z Python `3.14.5` (w kodzie użyta składnia `X \| Y`) |
| API i serwer ASGI | `FastAPI` (`0.143.3`), `Uvicorn` (`0.54.0`), `Pydantic` (`2.14.1`) | Kontrolery w `api/`, schematy odpowiedzi w `schemas/produkty.py` |
| Baza danych i ORM | `MySQL`, `SQLAlchemy` (`2.1.5`), `PyMySQL` (`1.2.3`) | Silnik `InnoDB`, kodowanie `utf8mb4_unicode_ci`, `pool_pre_ping=True` |
| Harmonogram zadań | `APScheduler` (`3.11.3`) | `BackgroundScheduler(timezone="UTC")` |
| Web scraping i HTTP | `requests` (`2.34.2`), `beautifulsoup4` (`4.15.0`), `lxml` (`6.1.3`) | Wielowątkowy crawler i parsery kart produktów |
| Pakowanie (Windows) | `PyInstaller` (`6.22.3`) | Plik `serwerComp.spec`, tryb konsolowy (`console=True`) |

## Architektura i baza danych

Kompozycja zależności odbywa się w jednym miejscu (`core/container.py`). Punkt wejścia `main.py` inicjalizuje klasę `Application`, która uruchamia serwer FastAPI oraz zarządza cyklem życia bazy danych i harmonogramu zadań.

```mermaid
flowchart TD
    Client["Klient (Comp / HTTP)"] --> API["FastAPI (HealthController, ProduktyController)"]
    API --> ProdRepo["ProduktRepository"]
    ProdRepo --> DB["MySQL (hurtownia, productlinks, produkt, nazwy_produktow)"]

    Sched["JobScheduler (APScheduler UTC)"] --> T1["RefreshProductLinksTask"]
    Sched --> T2["RefreshProductNamesTask"]
    Sched --> T3["RefreshProductsTask"]

    T1 --> S1["ProductLinkService / LinkCrawler"]
    T2 --> S2["ProductNameScraper"]
    T3 --> S3["ProductScraper"]

    S1 & S2 & S3 --> HTTP["HttpSessionProvider (requests + Retry)"]
    HTTP <--> Shops["Strony hurtowni (HTTP)"]

    T1 --> LinkRepo["ProductLinkRepository"]
    T2 --> NameRepo["NazwaProduktuRepository"]
    T3 --> ProdRepo

    LinkRepo & NameRepo --> DB
```

### Schemat bazy danych (`db/models.py`)

Wszystkie tabele tworzone są automatycznie przy starcie z silnikiem `InnoDB` oraz kodowaniem `utf8mb4` (`utf8mb4_unicode_ci`):

| Tabela | Kolumny i ograniczenia | Rola |
| :--- | :--- | :--- |
| `hurtownia` | `hurtownia_id` (PK, AI), `nazwa` (`VARCHAR(50)`), `link` (`VARCHAR(255)`) | Słownik hurtowni i startowych adresów katalogu. **Rekordy muszą zostać dodane ręcznie przed pierwszym crawlowaniem.** |
| `productlinks` | `id` (PK, AI), `hurtownia_id` (FK → `hurtownia.hurtownia_id`), `link` (`VARCHAR(255)`) | Aktualna lista adresów URL produktów przypisanych do hurtowni. |
| `produkt` | `produkt_id` (PK, AI), `hurtownia_id` (FK → `hurtownia.hurtownia_id`), `kod` (`VARCHAR(13)`), `brutto` (`DECIMAL(10,2)`), `netto` (`DECIMAL(10,2)`), `jednostka` (`ENUM('kg', 'szt')`), `UNIQUE(hurtownia_id, kod)` | Aktualne ceny i jednostki produktów w poszczególnych hurtowniach. |
| `nazwy_produktow` | `kod` (`VARCHAR(13)`, PK), `nazwa` (`VARCHAR(100)`) | Katalog nazw produktów powiązany z kodem producenta. |

### Struktura katalogów

```text
CompServer/
├── main.py                              # Główny punkt wejścia (Application, eksport app, uruchomienie Uvicorn)
├── application.py                       # Alternatywny moduł z klasą Application (nieimportowany przez main.py)
├── job_scheduler.py                     # Harmonogram zadań cyklicznych APScheduler
├── api/
│   ├── controller.py                    # Klasa bazowa Controller z APIRouter
│   ├── health_controller.py             # Endpoint GET /health
│   └── produkty_controller.py           # Endpointy /produkty, /produkty/count, /produkty/oferta, /produkty/cena
├── core/
│   ├── settings.py                      # Dataclass Settings z parametrami serwera i harmonogramu
│   ├── container.py                     # Kontener zależności (serwisy, zadania, kontrolery)
│   ├── database.py                      # Opakowanie create_schema() i dispose()
│   └── http_session_provider.py         # Sesje requests per wątek z obsługą Retry
├── db/
│   ├── session.py                       # Konfiguracja połączenia MySQL z os.getenv i SessionLocal
│   └── models.py                        # Modele SQLAlchemy: Hurtownia, ProductLink, Produkt, Nazwy_produktow
├── domain/
│   ├── scraped_product.py               # Dataclass ScrapedProduct
│   ├── product_name.py                  # Dataclass ProductName
│   ├── scrape_error.py                  # Dataclass ScrapeError
│   └── product_validator.py             # Walidacja kodów (<= 13), cen DECIMAL(10,2), jednostek i nazw
├── repositories/
│   ├── base_repository.py               # Bazowe repozytorium z sesją SQLAlchemy
│   ├── hurtownia_repository.py          # Odczyt hurtowni i adresów startowych
│   ├── product_link_repository.py       # Zastępowanie i odczyt linków produktów
│   ├── produkt_repository.py            # Zapis cen, wyszukiwanie, sortowanie i paginacja ofert/produktów
│   └── nazwa_produktu_repository.py     # Dodawanie brakujących nazw produktów
├── schemas/
│   └── produkty.py                      # Modele Pydantic: OfertaResponse, ProduktResponse, CountResponse
├── services/
│   ├── crawl_state.py                   # Bufor paginacji i wykrywanie końca katalogu
│   ├── link_crawler.py                  # Wielowątkowy crawler stron katalogowych
│   ├── product_link_service.py          # Czyszczenie, deduplikacja i walidacja długości linków
│   ├── parallel_page_fetcher.py         # Generyczny, wielowątkowy fetcher stron z zachowaniem kolejności
│   ├── price_parser.py                  # Wyrażenie regularne dla par cen brutto/netto i jednostek
│   ├── product_page_parser.py           # Ekstrakcja h1, tekstu strony i „Kod producenta”
│   ├── product_scraper.py               # Scraper cen i kodów produktów
│   └── product_name_scraper.py          # Scraper nazw produktów
└── tasks/
    ├── task.py                          # Abstrakcyjna klasa bazowa zadania cyklicznego
    ├── refresh_stats.py                 # Statystyki wykonania (inserted, updated, errors, skipped)
    ├── refresh_product_links_task.py    # Zadanie odświeżania linków produktów
    ├── refresh_products_task.py         # Zadanie aktualizacji cen i ofert produktów
    └── refresh_product_names_task.py    # Zadanie uzupełniania nazw produktów
```

## Wymagania wstępne

- **Python >= 3.10** (projekt rozwijany na wersji `3.14.5`).
- Działający serwer **MySQL** obsługujący silnik `InnoDB` oraz kodowanie `utf8mb4`.

## Instalacja i konfiguracja

Repozytorium nie zawiera pliku `requirements.txt` ani `pyproject.toml`.

1. **Sklonuj repozytorium:**
   ```bash
   git clone https://github.com/pieczares/CompServer
   cd CompServer
   ```

2. **Utwórz i aktywuj środowisko wirtualne:**
   - Windows (PowerShell):
     ```powershell
     python -m venv .venv
     .\.venv\Scripts\Activate.ps1
     ```
   - Linux / macOS:
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```

3. **Zainstaluj zależności wykorzystywane przez serwer:**
   ```bash
   pip install fastapi uvicorn pydantic sqlalchemy pymysql apscheduler requests beautifulsoup4 lxml
   ```
   Opcjonalnie do budowania pliku `.exe`:
   ```bash
   pip install pyinstaller
   ```

4. **Utwórz bazę danych w MySQL** (tabele zostaną utworzone automatycznie przy pierwszym starcie serwera):
   ```sql
   CREATE DATABASE python_server
     CHARACTER SET utf8mb4
     COLLATE utf8mb4_unicode_ci;
   ```

5. **Dodaj przynajmniej jedną hurtownię do tabeli `hurtownia`** (po pierwszym uruchomieniu serwera lub po utworzeniu tabel), aby zadania cykliczne miały źródła do crawlowania:
   ```sql
   INSERT INTO hurtownia (nazwa, link)
   VALUES ('NazwaHurtowni', 'https://przykladowa-hurtownia.pl/katalog');
   ```

## Konfiguracja

### Zmienne środowiskowe (`db/session.py`)

Aplikacja **nie ładuje automatycznie plików `.env`** — zmienne środowiskowe muszą być ustawione bezpośrednio w systemie lub powłoce przed uruchomieniem procesu.

| Zmienna | Wymagana | Wartość domyślna | Opis |
| :--- | :--- | :--- | :--- |
| `DB_USER` | Nie | `root` | Nazwa użytkownika bazy danych MySQL. |
| `DB_PASSWORD` | Nie | `""` (pusty ciąg) | Hasło użytkownika bazy danych MySQL. |
| `DB_HOST` | Nie | `127.0.0.1` | Adres hosta serwera MySQL. |
| `DB_PORT` | Nie | `3306` | Numer portu serwera MySQL. |
| `DB_NAME` | Nie | `python_server` | Nazwa docelowej bazy danych w MySQL. |

### Parametry aplikacji (`core/settings.py`)

Ustawienia serwera i harmonogramu zdefiniowane są w niemodyfikowalnym dataclass `Settings`:

| Pole | Wartość domyślna | Opis |
| :--- | :--- | :--- |
| `app_title` | `"Serwer zadań cyklicznych"` | Tytuł aplikacji w OpenAPI / FastAPI. |
| `host` | `"127.0.0.1"` | Adres nasłuchu dla uruchomienia przez `python main.py`. |
| `port` | `8000` | Port HTTP dla uruchomienia przez `python main.py`. |
| `http_threads` | `5` | Liczba równoległych wątków HTTP w crawlerze i scraperach. |
| `crawl_page_limit` | `500` | Maksymalna liczba stron paginacji przeszukiwanych dla jednej hurtowni. |
| `products_links_limit` | `100` | Limit linków przetwarzanych przez `RefreshProductsTask` na hurtownię (`100` = tryb testowy; `None` = bez limitu w trybie produkcyjnym). |
| `links_refresh_days` | `1` | Interwał odświeżania linków produktów (w dniach). |
| `products_refresh_hours` | `12` | Interwał aktualizacji cen produktów (w godzinach). |
| `products_first_run_delay_minutes` | `10` | Opóźnienie pierwszego uruchomienia `RefreshProductsTask` po starcie (w minutach). |
| `names_refresh_hours` | `96` | Interwał uzupełniania nazw produktów (w godzinach). |
| `names_first_run_delay_minutes` | `5` | Opóźnienie pierwszego uruchomienia `RefreshProductNamesTask` po starcie (w minutach). |
| `names_batch_size` | `200` | Liczba linków przetwarzanych w jednej partii przez `RefreshProductNamesTask`. |

> [!IMPORTANT]
> Domyślnie `Settings.products_links_limit` ma wartość `100` (tryb testowy). Aby w trybie produkcyjnym aktualizować ceny wszystkich zapisanych linków, ustaw `products_links_limit: int | None = None` w pliku `core/settings.py`.

## Uruchomienie i przykłady użycia

### Uruchomienie serwera

- **Windows (PowerShell) z ustawieniem zmiennych bazy danych:**
  ```powershell
  $env:DB_USER="root"
  $env:DB_PASSWORD="twoje_haslo"
  $env:DB_HOST="127.0.0.1"
  $env:DB_PORT="3306"
  $env:DB_NAME="python_server"
  python main.py
  ```

- **Uruchomienie bezpośrednio przez `uvicorn`:**
  ```bash
  uvicorn main:app --host 127.0.0.1 --port 8000
  ```
  Aby udostępnić serwer w sieci lokalnej (np. dla zdalnych klientów **Comp**):
  ```bash
  uvicorn main:app --host 0.0.0.0 --port 8000
  ```

Po uruchomieniu interaktywna dokumentacja API jest dostępna pod adresami:
- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`

### Endpointy REST API

| Metoda | Ścieżka | Parametry zapytania (Query) | Opis |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | — | Zwraca status działania serwera (`{"status": "ok"}`). |
| `GET` | `/produkty` | `kod` (`1–13` zn.), `q` (`1–100` zn.), `limit` (`1–1000`, dom. `100`), `offset` (`>= 0`, dom. `0`), `sort` (`kod`, `nazwa_asc`, `nazwa_desc`, `cena_asc`, `cena_desc`, dom. `kod`) | Zwraca listę produktów (`kod`, `nazwa`). |
| `GET` | `/produkty/count` | `q` (`1–100` zn.) | Zwraca całkowitą liczbę unikalnych produktów spełniających filtr `q`. |
| `GET` | `/produkty/oferta` | `hurtownia_id` (`>= 1`), `kod` (`1–13` zn.) | Zwraca oferty produktów ze wszystkich lub wskazanej hurtowni. |
| `GET` | `/produkty/cena` | `hurtownia` (wymagany, min. `1` zn.), `kod` (wymagany, `1–13` zn.) | Zwraca aktualną ofertę produktu w danej hurtowni (lub `404`). |

### Przykłady wywołań `curl`

1. **Sprawdzenie stanu serwera:**
   ```bash
   curl http://127.0.0.1:8000/health
   ```
   Przykładowa odpowiedź:
   ```json
   {"status": "ok"}
   ```

2. **Pobranie listy produktów z wyszukiwaniem i sortowaniem po cenie rosnąco:**
   ```bash
   curl "http://127.0.0.1:8000/produkty?q=kabel&limit=20&offset=0&sort=cena_asc"
   ```
   Przykładowa odpowiedź (`list[ProduktResponse]`):
   ```json
   [
     {
       "kod": "5901234567890",
       "nazwa": "Kabel zasilający 3x1.5"
     }
   ]
   ```

3. **Pobranie liczby produktów dla frazy wyszukiwania:**
   ```bash
   curl "http://127.0.0.1:8000/produkty/count?q=kabel"
   ```
   Przykładowa odpowiedź (`CountResponse`):
   ```json
   {
     "count": 12
   }
   ```

4. **Pobranie wszystkich ofert dla produktu o podanym kodzie:**
   ```bash
   curl "http://127.0.0.1:8000/produkty/oferta?kod=5901234567890"
   ```
   Przykładowa odpowiedź (`list[OfertaResponse]`):
   ```json
   [
     {
       "hurtownia": "Hurtownia A",
       "cena_netto": "12.50",
       "cena_brutto": "15.38",
       "jednostka": "szt"
     }
   ]
   ```

5. **Pobranie ceny produktu w konkretnej hurtowni:**
   ```bash
   curl "http://127.0.0.1:8000/produkty/cena?hurtownia=Hurtownia%20A&kod=5901234567890"
   ```
   Przykładowa odpowiedź (`OfertaResponse`):
   ```json
   {
     "hurtownia": "Hurtownia A",
     "cena_netto": "12.50",
     "cena_brutto": "15.38",
     "jednostka": "szt"
   }
   ```

## Budowanie pliku wykonywalnego (PyInstaller)

Na Windows można zbudować plik wykonywalny `dist/serwerComp.exe` z aktywnym oknem konsoli (`console=True`):

- Bezpośrednio z linii poleceń (plik `serwerComp.spec` jest ignorowany w `.gitignore`):
  ```powershell
  pyinstaller --onefile --console --name serwerComp main.py
  ```
