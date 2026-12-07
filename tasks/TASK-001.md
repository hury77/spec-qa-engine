# TASK-001: Modele danych kontraktów i rejestr/loader profili YAML

- **Gałąź robocza:** `feat/task-001`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Dostarczenie ścisłych modeli danych Pydantic v2 zgodnych z `docs/CONTRACTS.md` oraz deterministycznego, działającego w 100% offline loadera i rejestru profili YAML z wyliczaniem SHA-256 surowej zawartości pliku.

### 1.1. `engine/schema.py`
Zaimplementować modele i enumy kompatybilne z **Python 3.9+** (`from __future__ import annotations`), z `model_config = ConfigDict(extra="forbid")` na modelach kontraktowych:

- **Enumy / typy wyliczeniowe:**
  - `Domain`: `"video"`, `"html5"`
  - `RuleStrength`: `"required"`, `"review"`, `"info"`
  - `OnMissing`: `"review"`, `"fail"`
  - `VerdictStatus`: `"PASS"`, `"FAIL"`, `"REVIEW"`, `"NOT_APPLICABLE"`, `"NO_PROFILE"`, `"ERROR"`
  - `CheckStatus`: `"PASS"`, `"FAIL"`, `"REVIEW"`, `"INFO"`, `"NOT_SPECIFIED"`
  - `CheckSource`: `"spec"`, `"order"`, `"measurement_margin"`
  - `Flag`: `"PROFILE_STALE"`, `"PROFILE_EXPIRED"`, `"PROFILE_CONFLICT"`, `"ORDER_DIMENSIONS_UNPARSEABLE"`, `"SPEC_HASH_UNVERIFIED"`

- **Kontrakt `Profile` i podmodele:**
  - `SourceFileSpec`: `name: str` (niepusty), `sha256: str` (dokładnie 64 znaki hex `[0-9a-fA-F]{64}`, normalizowane lub walidowane jednoznacznie jako hex).
  - `SourceSpec`: `url: Optional[str]` (klucz wymagany w YAML, wartość może być pustym stringiem lub `None`), `files: list[SourceFileSpec]` (domyślnie `[]`).
  - `ReviewSpec`: `reviewed_by: str` (niepusty), `reviewed_on: date` (ISO-8601 `YYYY-MM-DD`), `valid_months: int` (`> 0`).
  - `RuleSpec`:
    - operatory i modyfikatory: `equals`, `allowed`, `min`, `max`, `target`, `tol`, `tol_frames`, `measure`, `measurement_margin: float = 0.0`, `from_order: bool = False`, `strength: RuleStrength = RuleStrength.REQUIRED`, `on_missing: OnMissing = OnMissing.REVIEW`.
    - walidatory:
      - co najmniej jeden warunek ewaluacji (`equals`, `allowed`, `min`, `max`, `target` lub `from_order=True`),
      - `equals`, `allowed` i `target` wzajemnie się wykluczają w obrębie jednej reguły,
      - `target` wymaga podania `tol`,
      - `tol >= 0`, `tol_frames >= 0`, `measurement_margin >= 0.0`,
      - `min <= max` (gdy oba ustawione),
      - `allowed` nie może być pustą listą (gdy ustawione).
  - `VariantSpec`: `when: dict[str, Any]` (niepusty słownik; wartości skalarne lub listy wartości), `rules: dict[str, RuleSpec]` (niepusty słownik).
  - `SafeZoneSpec` (warianty `margin` oraz `rect`):
    - `margin`: `name: str`, `top_pct`, `bottom_pct`, `left_pct`, `right_pct` w `[0.0, 100.0]`, oraz `left_pct + right_pct < 100.0` i `top_pct + bottom_pct < 100.0`.
    - `rect`: `name: str`, `x_pct`, `y_pct`, `w_pct`, `h_pct` w `[0.0, 100.0]`, oraz `x_pct + w_pct <= 100.0` i `y_pct + h_pct <= 100.0`.
    - Brak możliwości mieszania pól `margin` i `rect` lub pominięcia wymaganych pól wybranego wariantu.
  - `Profile`: `profile_id: str` (niepusty, w notacji kropkowej), `domain: Domain`, `version: str`, `description: str`, `source: SourceSpec`, `review: ReviewSpec`, `rules: dict[str, RuleSpec]`, `variants: list[VariantSpec] = []`, `safe_zones: list[SafeZoneSpec] = []`.

- **Kontrakt `FactSet`:**
  - `schema_version: str`, `domain: Domain`, `file_extension: str`, `file_size_bytes: int` (`>= 0`), `facts: dict[str, Union[str, int, float, bool, None]]`, `raw_probe: dict[str, Any]`, `extraction_errors: list[str]`.
  - Walidatory `FactSet`:
    - `file_extension`: wyłącznie `""` albo lowercase zaczynające się od `"."`, bez znaków `"/"` ani `"\\"`,
    - `facts`: płaski słownik — zabronione zagnieżdżone `dict` lub `list`/`tuple`/`set` jako wartości.

- **Kontrakt `Verdict` i modele kontekstów wejściowych:**
  - `CheckResult`: `rule_id: str`, `status: CheckStatus`, `strength: RuleStrength`, `source: CheckSource`, `measured: Any`, `required: Any`, `message: str`.
  - `Verdict`: `verdict: VerdictStatus`, `flags: list[Flag]` (automatyczna deduplikacja i deterministyczne sortowanie leksykograficzne po wartościach), `profile_id: Optional[str]`, `profile_sha256: Optional[str]` (64 znaki hex lub `None`), `checks: list[CheckResult]`.
  - `OrderContext`: `values: dict[str, Union[str, int, float, bool]] = {}`, `dimensions_unparseable: bool = False`.
  - `RuntimeSpecContext`: `observed_url: Optional[str] = None`, `observed_file_hashes: dict[str, str] = {}`.

### 1.2. `engine/registry.py`
Zaimplementować ładowanie, walidację i rejestr profili YAML:
- `LoadedProfile` (dataclass lub model z `profile: Profile` oraz `sha256: str`).
- Hierarchia wyjątków bez wycieku danych wrażliwych:
  - `ProfileLoadError(Exception)`
  - `ProfileValidationError(ProfileLoadError)`
  - `ProfileNotFoundError(ProfileLoadError)`
  - `DuplicateProfileError(ProfileLoadError)`
  - **Wymóg bezpieczeństwa:** komunikaty wyjątków **nie mogą zawierać** ścieżek systemowych, nazw katalogów ani nazw plików YAML.
- `load_profile_from_bytes(raw_bytes: bytes) -> LoadedProfile`:
  - wylicza `sha256` z dokładnych surowych bajtów `raw_bytes`,
  - parsuje YAML przez `yaml.safe_load` (fail-closed przy pustym dokumencie, typie innym niż `dict` lub błędzie składni YAML -> `ProfileLoadError` / `ProfileValidationError`),
  - waliduje obiekt przez `Profile.model_validate(...)`.
- `load_profile_from_file(path: Path) -> LoadedProfile`:
  - wczytuje surowe bajty i deleguje do `load_profile_from_bytes`,
  - błędy I/O (`OSError`, brak pliku) oraz błędy parsowania/walidacji opakowuje tak, aby nie ujawnić w komunikacie ścieżki ani nazwy pliku.
- `ProfileRegistry`:
  - ładowanie profili z listy katalogów (np. `profiles/` i `profiles/custom/`, rekurencyjne skanowanie `*.yaml` / `*.yml` w deterministycznej kolejności),
  - fail-closed przy niepoprawnym pliku YAML lub duplikacie `profile_id` (`DuplicateProfileError`),
  - metody: `list_ids() -> list[str]` (posortowana lista), `get(profile_id: str) -> LoadedProfile` (rzuca `ProfileNotFoundError` dla nieznanego ID), `contains(profile_id: str) -> bool` (lub `__contains__`).

### 1.3. `engine/__init__.py`
Opcjonalny eksport publicznych symboli `engine.schema` i `engine.registry` (z zachowaniem czystych zależności i bez importów z `domains/`).

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `engine/__init__.py`
- `engine/schema.py`
- `engine/registry.py`
- `tests/test_schema.py`
- `tests/test_registry.py`

Zakaz edycji dokumentacji (`docs/`), innych pakietów (`domains/`, `profiles/`) oraz wykonywania commitów na `main`.

---

## 3. Odniesienia do kontraktów i architektury

- `docs/CONTRACTS.md`:
  - Sekcja 1 (`1.1`–`1.4`): kontrakt `Profile`, `SourceSpec`, `ReviewSpec`, `RuleSpec`, `VariantSpec`, `SafeZoneSpec`.
  - Sekcja 2 (`2.1`–`2.2`): kontrakt `FactSet`.
  - Sekcja 3 (`3.1`–`3.2`): kontrakt `Verdict`, `CheckResult`, `Flag`, `profile_sha256`.
- `docs/ARCHITECTURE.md`:
  - Sekcja 2.1, 2.3, 2.4 (kierunek zależności: `engine/` niezależny od `domains/`).
  - Sekcja 3 (100% offline, deterministyczność, fail-closed, brak wycieku ścieżek/nazw plików, Python 3.9+).

---

## 4. Kryteria akceptacji i przypadki brzegowe do przetestowania

1. **Zgodność typowania i offline:** kod działa pod Python 3.9+ (brak składni 3.10+ bez `from __future__ import annotations`, brak `X | Y` w wywołaniach runtime), brak jakichkolwiek wywołań sieciowych.
2. **Walidacja `Profile` i `RuleSpec` (`tests/test_schema.py`):**
   - odrzucenie nieznanych pól (`extra="forbid"`) na poziomie głównym oraz w podmodelach,
   - odrzucenie reguły bez żadnego warunku ewaluacji,
   - odrzucenie wzajemnie wykluczających się operatorów (`equals` + `allowed`, `equals` + `target`, `allowed` + `target`),
   - odrzucenie `target` bez `tol` oraz ujemnych `tol`, `tol_frames`, `measurement_margin`,
   - odrzucenie `min > max` oraz pustego `allowed: []`,
   - odrzucenie `valid_months <= 0` oraz błędnego formatu `sha256` (inna długość niż 64 lub znaki spoza hex),
   - odrzucenie niepoprawnych `safe_zones` (wartości poza `[0, 100]`, `left_pct + right_pct >= 100`, `top_pct + bottom_pct >= 100`, `x_pct + w_pct > 100`, `y_pct + h_pct > 100`, mieszanie pól `margin` i `rect`).
3. **Walidacja `FactSet` i `Verdict` (`tests/test_schema.py`):**
   - odrzucenie zagnieżdżonych `dict` lub `list` w `FactSet.facts`,
   - odrzucenie ścieżki, nazwy pliku lub wielkich liter w `FactSet.file_extension` (np. `"/tmp/a.mp4"`, `".MP4"`, `"mp4"`),
   - automatyczna deduplikacja i deterministyczne sortowanie `Verdict.flags`,
   - walidacja `OrderContext` oraz `RuntimeSpecContext`.
4. **Rejestr i loader YAML (`tests/test_registry.py`):**
   - stabilność i poprawność `sha256` liczonego z dokładnych surowych bajtów pliku/bufora (zmiana 1 bajtu lub komentarza zmienia `profile_sha256`),
   - ładowanie z katalogów `profiles` i `profiles/custom` w deterministycznej kolejności,
   - fail-closed przy zduplikowanym `profile_id` (`DuplicateProfileError`), niepoprawnym YAML oraz błędach schematu,
   - **test prywatności błędów:** komunikaty wyjątków rzucanych przez `load_profile_from_file` i `ProfileRegistry` (dla nieistniejącego pliku, błędnego YAML, duplikatu `profile_id`, błędu walidacji) **nie zawierają** ścieżki katalogu ani nazwy pliku (np. `tmp_path` ani `secret_name.yaml`).

---

## 5. Komendy weryfikacyjne

Wszystkie komendy muszą zakończyć się kodem wyjścia `0`:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine tests
git diff --check
```
