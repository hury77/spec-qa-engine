# TASK-003: Agregator werdyktu, flagi runtime i fasada silnika (`engine/verdict.py`, `engine/runner.py`)

- **Gałąź robocza:** `feat/task-003`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Dostarczenie warstwy wyliczania flag runtime, deterministycznej agregacji obiektu `Verdict` (`engine/verdict.py`) oraz głównej fasady silnika `QAEngine` wraz z protokołem `DomainExtractor` zdefiniowanym po stronie `engine/` (`engine/runner.py`), bez jakiegokolwiek importowania pakietu `domains/`.

### 1.1. `engine/verdict.py`
Zaimplementować kod kompatybilny z **Python 3.9+** (`from __future__ import annotations`), w 100% offline i deterministyczny (bez ukrytego użycia `date.today()` ani `datetime.now()`):

- **Stała flag blokujących:**
  - `BLOCKING_FLAGS = frozenset({Flag.PROFILE_STALE, Flag.PROFILE_EXPIRED, Flag.PROFILE_CONFLICT, Flag.ORDER_DIMENSIONS_UNPARSEABLE})`
  - `Flag.SPEC_HASH_UNVERIFIED` jest flagą czysto informacyjną i **nie należy** do `BLOCKING_FLAGS`.

- **Dodawanie miesięcy kalendarzowych (`add_calendar_months`):**
  - Sygnatura: `add_calendar_months(start: date, months: int) -> date`
  - Implementacja wyłącznie z użyciem `stdlib` (`calendar.monthrange`), z klamrowaniem ostatniego dnia miesiąca (np. `2026-01-31 + 1 -> 2026-02-28`, `2024-01-31 + 1 -> 2024-02-29`, `2024-02-29 + 12 -> 2025-02-28`).
  - Fail-closed dla niepoprawnych typów/wartości (`months <= 0`, `bool` jako `int`, `datetime` zamiast `date` -> `ValueError` / `TypeError`).

- **Wyliczanie flag profilu (`collect_profile_flags`):**
  - Sygnatura: `collect_profile_flags(profile: Profile, evaluation_date: date, runtime_spec_context: Optional[RuntimeSpecContext] = None) -> List[Flag]`
  - Wymaga jawnego parametru `evaluation_date: date` (odrzuca `datetime` i nieprawidłowe typy).
  - **`Flag.PROFILE_EXPIRED`:** ustawiana, gdy `add_calendar_months(profile.review.reviewed_on, profile.review.valid_months) < evaluation_date` (w samym dniu wygaśnięcia `expiry == evaluation_date` profil jest jeszcze ważny).
  - **`Flag.PROFILE_STALE` i `Flag.SPEC_HASH_UNVERIFIED`** (zgodnie z `docs/CONTRACTS.md` §1.1 i §3.2):
    - Profil definiuje źródło, gdy `(profile.source.url is not None and profile.source.url != "")` lub `len(profile.source.files) > 0`.
    - Silnik **nigdy** nie szuka plików specyfikacji na dysku ani nie wykonuje połączeń sieciowych.
    - Gdy profil definiuje źródło, a `runtime_spec_context is None` (lub kontekst nie dostarcza ani `observed_url` przy zdefiniowanym `source.url`, ani `observed_file_hashes` przy zdefiniowanych `source.files`) -> ustawiana jest informacyjna flaga `Flag.SPEC_HASH_UNVERIFIED`.
    - Gdy przekazano `runtime_spec_context`:
      - jeśli `observed_url is not None` i różni się od `profile.source.url` -> `Flag.PROFILE_STALE`,
      - jeśli `observed_file_hashes` zawiera hash niezgodny z oczekiwanym `sha256` dla danego pliku z `profile.source.files` lub nieznaną nazwę pliku niewystępującą w `profile.source.files` -> `Flag.PROFILE_STALE`,
      - jeśli `profile.source.files` zawiera pliki, których nazw brakuje w `observed_file_hashes` (przy braku niezgodności), lub `profile.source.url` jest ustawione, a `observed_url is None` -> dodawana jest dodatkowo `Flag.SPEC_HASH_UNVERIFIED`.
    - Zwracana lista flag jest zdeduplikowana i posortowana leksykograficznie po `flag.value`.

- **Agregacja werdyktu (`aggregate_verdict`):**
  - Sygnatura: `aggregate_verdict(checks: Sequence[CheckResult], flags: Sequence[Flag], *, profile_id: Optional[str], profile_sha256: Optional[str]) -> Verdict`
  - Deterministycznie sortuje `checks` po `rule_id` oraz deduplikuje i sortuje `flags` po `flag.value`.
  - Hierarchia bazowa statusów `checks`: **`FAIL` > `REVIEW` > `PASS`**.
  - Statusy `CheckStatus.INFO` oraz `CheckStatus.NOT_SPECIFIED` są neutralne i **nigdy nie zmieniają** zagregowanego werdyktu (jeśli brak `FAIL` i `REVIEW`, bazowy werdykt to `PASS`).
  - Wpływ flag z `BLOCKING_FLAGS`:
    - nigdy nie obniżają `FAIL` (gdy z `checks` wynika `FAIL`, końcowy werdykt pozostaje `FAIL`),
    - podnoszą `PASS` do `REVIEW` (gdy brak `FAIL` i występuje co najmniej jedna flaga z `BLOCKING_FLAGS`).
  - `Flag.SPEC_HASH_UNVERIFIED` **nigdy nie zmienia** `PASS` na `REVIEW`.

- **Fabryki stanów brzegowych werdyktu:**
  - `build_no_profile_verdict(profile_id: Optional[str] = None, flags: Sequence[Flag] = ()) -> Verdict` -> `VerdictStatus.NO_PROFILE`, `profile_sha256=None`, `checks=[]`. Jeśli przekazany `profile_id` zawiera separatory ścieżki (`/` lub `\`) albo jest pusty, musi zostać zredagowany (np. do `None`), aby zapobiec wyciekowi ścieżek i naruszeniu walidacji `Verdict`.
  - `build_not_applicable_verdict(profile_id: str, profile_sha256: str, flags: Sequence[Flag] = ()) -> Verdict` -> `VerdictStatus.NOT_APPLICABLE`, `checks=[]`.
  - `build_error_verdict(profile_id: Optional[str] = None, profile_sha256: Optional[str] = None, flags: Sequence[Flag] = ()) -> Verdict` -> `VerdictStatus.ERROR`, `checks=[]` (z taką samą redakcją `profile_id`).

### 1.2. `engine/runner.py`
Zaimplementować protokół domenowy i główną fasadę silnika:

- **Protokół `DomainExtractor`:**
  - Zdefiniowany w `engine/runner.py` jako `@runtime_checkable class DomainExtractor(Protocol)`:
    - atrybut/właściwość `domain: Domain`,
    - metoda `def extract(self, file_path: Union[Path, str]) -> FactSet: ...`.
  - **Kierunek zależności:** `engine/runner.py` nie może importować niczego z `domains/`.

- **Fasada `QAEngine`:**
  - Konstruktor: `QAEngine(registry: ProfileRegistry, extractors: Optional[Mapping[Domain, DomainExtractor]] = None)`
    - Waliduje spójność mapowania `extractors` (np. jeśli klucz `domain` nie zgadza się z `extractor.domain` lub obiekt nie spełnia `DomainExtractor`, zgłasza błąd konfiguracji fail-closed przy inicjalizacji lub wyraźny błąd typu).
  - **`evaluate_fact_set`:**
    - Sygnatura: `evaluate_fact_set(self, fact_set: FactSet, profile_id: Optional[str], *, evaluation_date: date, order_context: Optional[OrderContext] = None, runtime_spec_context: Optional[RuntimeSpecContext] = None) -> Verdict`
    - Kolejność obsługi:
      1. Brak `profile_id` (`None` / pusty) lub profil nieznany w `registry` -> `build_no_profile_verdict(profile_id=profile_id)`.
      2. Załadowanie `loaded = self._registry.get(profile_id)` i wyliczenie flag profilu: `profile_flags = collect_profile_flags(loaded.profile, evaluation_date, runtime_spec_context)`.
      3. Niezgodność domeny (`fact_set.domain != loaded.profile.domain`) -> `build_not_applicable_verdict(profile_id=loaded.profile.profile_id, profile_sha256=loaded.sha256, flags=profile_flags)`.
      4. Krytyczny błąd ekstrakcji (`len(fact_set.extraction_errors) > 0` i `len(fact_set.facts) == 0`) -> `build_error_verdict(profile_id=loaded.profile.profile_id, profile_sha256=loaded.sha256, flags=profile_flags)`.
      5. Częściowe błędy ekstrakcji przy obecnych faktach (`len(fact_set.facts) > 0`) przechodzą do normalnej ewaluacji reguł (`evaluate_profile` obsłuży ewentualne brakujące fakty przez `on_missing`).
      6. Ewaluacja: `eval_result = evaluate_profile(loaded.profile, fact_set, order_context=order_context)`, połączenie flag `profile_flags + eval_result.flags`, zwrot `aggregate_verdict(eval_result.checks, all_flags, profile_id=loaded.profile.profile_id, profile_sha256=loaded.sha256)`.
  - **`evaluate_file`:**
    - Sygnatura: `evaluate_file(self, file_path: Union[Path, str], profile_id: Optional[str], *, evaluation_date: date, order_context: Optional[OrderContext] = None, runtime_spec_context: Optional[RuntimeSpecContext] = None) -> Verdict`
    - Kolejność obsługi:
      1. Brak `profile_id` lub brak profilu w `registry` -> `build_no_profile_verdict(profile_id=profile_id)` (bez wywoływania ekstraktora).
      2. Pobranie `loaded = self._registry.get(profile_id)` i `profile_flags = collect_profile_flags(...)`.
      3. Brak zarejestrowanego ekstraktora dla `loaded.profile.domain` -> `build_error_verdict(profile_id=loaded.profile.profile_id, profile_sha256=loaded.sha256, flags=profile_flags)`.
      4. Wywołanie `extractor.extract(file_path)` w bloku `try ... except Exception:`: dowolny wyjątek z ekstraktora (albo zwrot wartości niebędącej instancją `FactSet`) kończy się **fail-closed** zwrotem `build_error_verdict(profile_id=loaded.profile.profile_id, profile_sha256=loaded.sha256, flags=profile_flags)` — **zero wycieku ścieżek systemowych i nazw plików** z komunikatu wyjątku.
      5. Delegacja poprawnego `FactSet` do `self.evaluate_fact_set(...)`.

### 1.3. `engine/__init__.py`
Rozszerzyć eksporty i `__all__` o publiczne symbole z `engine/verdict.py` i `engine/runner.py` (`BLOCKING_FLAGS`, `DomainExtractor`, `QAEngine`, `add_calendar_months`, `aggregate_verdict`, `build_error_verdict`, `build_no_profile_verdict`, `build_not_applicable_verdict`, `collect_profile_flags`).

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `engine/__init__.py`
- `engine/verdict.py`
- `engine/runner.py`
- `tests/test_verdict.py`
- `tests/test_runner.py`

Zakaz edycji `engine/schema.py`, `engine/registry.py`, `engine/evaluator.py`, dokumentacji (`docs/`), innych pakietów (`domains/`, `profiles/`) oraz wykonywania commitów na `main`.

---

## 3. Odniesienia do kontraktów i architektury

- `docs/CONTRACTS.md`:
  - Sekcja 1.1 (`source`, `review`, `runtime_spec_context`, `PROFILE_EXPIRED`, `PROFILE_STALE`, `SPEC_HASH_UNVERIFIED`).
  - Sekcja 3.1–3.3 (`Verdict`, dozwolone stany werdyktu, `flags`, zasady agregacji i wpływu flag).
- `docs/ARCHITECTURE.md`:
  - Sekcja 2.1, 2.2, 2.4 (`DomainExtractor` w `engine/`, kierunek zależności).
  - Sekcja 3 (100% offline, deterministyczność, fail-closed, brak wycieku ścieżek, Python 3.9+).

---

## 4. Kryteria akceptacji i przypadki brzegowe do przetestowania

### `tests/test_verdict.py`
1. **Kalendarzowe dodawanie miesięcy (`add_calendar_months`):**
   - `2026-01-31 + 1 -> 2026-02-28`, `2024-01-31 + 1 -> 2024-02-29` (rok przestępny), `2024-02-29 + 12 -> 2025-02-28`, przejście przez przełom roku (`2025-11-15 + 3 -> 2026-02-15`).
   - Odrzucenie `months <= 0`, `bool` jako `months` oraz `datetime` jako `start`.
2. **Flagi runtime (`collect_profile_flags`):**
   - `PROFILE_EXPIRED`: dokładnie w dniu wygaśnięcia (`expiry == evaluation_date`) brak flagi; dzień po (`expiry < evaluation_date`) -> `PROFILE_EXPIRED`.
   - `PROFILE_STALE`: niezgodny `observed_url`, niezgodny hash w `observed_file_hashes`, nieznany plik w `observed_file_hashes`, normalizacja wielkości liter hex SHA-256 (wielkie vs małe litery nie powodują fałszywego `PROFILE_STALE`).
   - `SPEC_HASH_UNVERIFIED`: profil z `source.url` lub `source.files` i brak `runtime_spec_context` -> `SPEC_HASH_UNVERIFIED`; profil bez `source.url` i z pustym `source.files` -> brak flagi nawet bez `runtime_spec_context`; częściowa weryfikacja plików -> `SPEC_HASH_UNVERIFIED`.
3. **Agregacja `Verdict` (`aggregate_verdict`):**
   - Pełna macierz: `PASS`, `REVIEW`, `FAIL`, neutralność `INFO` i `NOT_SPECIFIED` (same `INFO`/`NOT_SPECIFIED` -> `PASS`).
   - Każda z 4 flag blokujących (`PROFILE_STALE`, `PROFILE_EXPIRED`, `PROFILE_CONFLICT`, `ORDER_DIMENSIONS_UNPARSEABLE`): podnosi `PASS` do `REVIEW`, ale nigdy nie obniża `FAIL`.
   - `SPEC_HASH_UNVERIFIED` nigdy nie podnosi `PASS` do `REVIEW`.
   - Deterministyczne sortowanie `checks` i deduplikacja/sortowanie `flags`.
4. **Stany brzegowe i redakcja:**
   - `build_no_profile_verdict` z `profile_id="/secret/path/profile.yaml"` lub `"C:\\secret\\p.yaml"` nie wycieka ścieżki i zwraca ważny `Verdict`.

### `tests/test_runner.py`
1. **`QAEngine.evaluate_fact_set`:**
   - `NO_PROFILE` dla `profile_id=None`, `""`, nieznanego ID oraz ID ze ścieżką (redakcja).
   - `NOT_APPLICABLE` dla niezgodnej domeny (`FactSet(domain="html5")` vs `Profile(domain="video")`) z zachowaniem `profile_id`, `profile_sha256` i flag profilu.
   - `ERROR` dla krytycznego błędu ekstrakcji (`extraction_errors` niepuste i `facts == {}`).
   - Częściowe `extraction_errors` przy niepustych `facts` -> normalna ewaluacja reguł (w tym `on_missing: "fail"` / `"review"`).
   - Połączenie flag profilu (`PROFILE_EXPIRED`/`PROFILE_STALE`) i flag ewaluatora (`PROFILE_CONFLICT`/`ORDER_DIMENSIONS_UNPARSEABLE`) w końcowym `Verdict`.
2. **`QAEngine.evaluate_file`:**
   - Poprawne wywołanie mock/stub `DomainExtractor` zgodnego z `Protocol` i pełny przebieg do `PASS`/`REVIEW`/`FAIL`.
   - `NO_PROFILE` bez wywołania ekstraktora, gdy profil nie istnieje.
   - Brak zarejestrowanego ekstraktora dla domeny profilu -> `VerdictStatus.ERROR`.
   - Wyjątek z ekstraktora zawierający tajną ścieżkę (`/Users/alice/secret_campaign/spot_final.mov`) oraz zwrot błędnego typu (nie-`FactSet`) -> `VerdictStatus.ERROR`, zero wycieku ścieżki w zserializowanym `Verdict`.
3. **Izolacja i niezmienniki:**
   - `import engine` nie ładuje `domains` ani modułów sieciowych, brak użycia `date.today()`, 100% offline (zablokowany `socket`).

---

## 5. Komendy weryfikacyjne

Wszystkie komendy muszą zakończyć się kodem wyjścia `0`:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine tests
git diff --check
```
