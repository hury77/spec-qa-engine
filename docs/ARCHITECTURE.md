# Architecture (`spec-qa-engine`)

## 1. Cel systemu

`spec-qa-engine` to lokalny, działający w 100% offline silnik walidacji technicznej zasobów mediowych i reklamowych (Technical QA), niezależny od jakiejkolwiek platformy zleceń lub workflow produkcyjnego.

- **Brak powiązań platformowych w rdzeniu:** moduły `engine/`, `domains/` i `profiles/` nie zawierają odwołań, modeli ani nazewnictwa specyficznego dla zewnętrznych systemów zleceń (np. Cradle).
- **Integracje zewnętrzne:** ewentualne mapowanie metadanych zlecenia (np. nazwa profilu, parametry z zamówienia) odbywa się wyłącznie w zewnętrznych, cienkich adapterach przekazujących ustandaryzowane wejście do silnika.

---

## 2. Podział warstw

```text
spec-qa-engine/
├── engine/          # Agnostyczny rdzeń walidacji i agregacji werdyktów
├── domains/         # Wtyczki ekstrakcji faktów z plików (DomainExtractor)
│   ├── video/       # Domena wideo (w tym stdlib-only probe.py)
│   └── html5/       # Przyszła domena pakietów HTML5 (rezerwa architektoniczna)
├── profiles/        # Kanoniczne profile YAML oraz profile użytkownika
│   ├── video/       # Profile specyfikacji wideo (np. meta.ig.stories_9x16, xr.es.tvc_hd)
│   └── custom/      # Lokalne profile użytkownika
├── docs/            # Dokumentacja architektury, kontraktów i procesu pracy
├── tasks/           # Bilety implementacyjne (TASK-XXX.md) i raporty QA (QA-XXX.md)
└── tests/           # Testy jednostkowe, kontraktowe i adversarial
```

### 2.1. `engine/` — Rdzeń silnika
Moduł całkowicie agnostyczny wobec formatu i typu badanego pliku. Odpowiada za:
- ładowanie, parsowanie i walidację schematu profili YAML (`Profile`),
- weryfikację aktualności profilu (`review`), spójności hashy źródeł (`source`) oraz rozwiązywanie wariantów warunkowych (`variants`),
- ewaluację reguł (`rules`) względem dostarczonego obiektu `FactSet` oraz opcjonalnych parametrów zlecenia (`order_context`),
- deterministyczną agregację wyników cząstkowych (`checks`) oraz flag (`flags`) do końcowego obiektu `Verdict`.

`engine/` **nie** otwiera badanych plików mediowych, **nie** wywołuje `ffprobe`/`ffmpeg` i **nie** interpretuje surowych struktur kontenerów.

### 2.2. `domains/` — Ekstraktory domenowe
Zestaw izolowanych wtyczek implementujących wspólny kontrakt `DomainExtractor`.
- Zadaniem domeny jest wyłącznie inspekcja pliku wejściowego i zwrócenie znormalizowanego, zredagowanego obiektu `FactSet`.
- Domeny **nie znają** profili YAML, wymagań konkretnych publisherów ani logiki werdyktów (`PASS`/`FAIL`/`REVIEW`).
- **`domains/video/`:** pierwsza wspierana domena. Zawiera `probe.py` oparty wyłącznie na bibliotece standardowej Pythona (`stdlib-only`: `subprocess`, `json`, `fractions`, `pathlib` itd.), wywołujący lokalne binaria `ffprobe`/`ffmpeg` (np. pomiar głośności EBU R128 / LUFS) z jawnymi limitami czasu (`timeout`) i bez użycia powłoki (`shell=False`).
- **`domains/html5/`:** architektura i kontrakty (`domain: "html5"`, płaski słownik `facts`) są przygotowane na dodanie ekstraktora paczek ZIP/HTML5 bez modyfikacji logiki `engine/`.

### 2.3. `profiles/` — Definicje specyfikacji
Deklaratywne pliki YAML opisujące wymagania techniczne wydawców i stacji.
- **Profile kanoniczne** (np. `meta.ig.stories_9x16`, `xr.es.tvc_hd`) są wersjonowane w repozytorium i powiązane z dokumentacją źródłową (`source.files[].sha256`) oraz datą przeglądu (`review`).
- **`profiles/custom/`** służy do przechowywania lokalnych profili użytkownika, ładowanych według tego samego schematu i walidacji co profile kanoniczne.

### 2.4. Kierunek zależności
- `engine/` zależy wyłącznie od kontraktów danych (`FactSet`, `Profile`, `Verdict`), `pydantic` i `pyyaml`. Nie importuje konkretnych podmodułów z `domains/*` poza rejestrem/protokołem `DomainExtractor`.
- `domains/<name>/` zależy wyłącznie od kontraktu `FactSet` (oraz `stdlib` w `probe.py`). Nie importuje modułów ewaluacji z `engine/`.
- `profiles/` zawiera wyłącznie dane (YAML) — zero kodu wykonywalnego.

---

## 3. Twarde zasady niefunkcjonalne (Invariants)

1. **100% Offline:**
   - Zero wywołań sieciowych (HTTP, DNS, sockety TCP/UDP) w `engine/` i `domains/` w czasie działania i w testach.
   - Pole `source.url` w profilach YAML pełni wyłącznie funkcję dokumentacyjną/audytową — silnik nigdy go nie pobiera.
2. **Deterministyczność:**
   - Ten sam plik wejściowy, ten sam profil YAML, ten sam `order_context` oraz referencyjna data ewaluacji (`evaluation_date`) muszą zawsze dawać bitowo identyczny wynik logiczny (`FactSet` i `Verdict`).
   - Kolejność elementów w `checks` i `flags` jest deterministyczna.
3. **Fail-closed:**
   - Brak możliwości jednoznacznej weryfikacji nigdy nie skutkuje cichym `PASS`.
   - Uszkodzony plik, błąd ekstraktora, nieobsługiwany operator lub uszkodzony profil kończy się jawnym statusem błędu (`ERROR`, `FAIL` lub `REVIEW` zgodnie z kontraktem `on_missing` i regułami agregacji).
   - Konflikt wariantów profilu (`>1` dopasowany wariant) wymusza flagę blokującą `PROFILE_CONFLICT`.
   - Przeterminowany lub niezweryfikowany profil wymusza odpowiednie flagi (`PROFILE_EXPIRED`, `PROFILE_STALE`, `SPEC_HASH_UNVERIFIED`).
4. **Redakcja danych i prywatność (Zero Path / Tag Leakage):**
   - Struktury wyjściowe (`FactSet`, `Verdict`), zredagowana migawka `raw_probe` oraz komunikaty błędów (`extraction_errors`, `checks[].message`, wyjątki) **nie mogą zawierać** ścieżek systemowych, nazw plików wejściowych, nazw użytkowników systemu ani wrażliwych metadanych kontenera (np. tagów autorskich, komentarzy produkcyjnych, ścieżek eksportu z NLE).
   - `raw_probe` przechowuje wyłącznie białą listę pól technicznych niezbędnych do diagnostyki.
5. **Środowisko wykonawcze i narzędzia:**
   - Kompatybilność kodu z **Python 3.9+** (typowanie zgodne z 3.9 lub `from __future__ import annotations`).
   - Wszystkie polecenia uruchomieniowe, testowe i statycznej analizy wykonuje się wyłącznie przez lokalne środowisko wirtualne projektu:
     - `.venv/bin/python`
     - `.venv/bin/pytest`
     - `.venv/bin/pyflakes`
