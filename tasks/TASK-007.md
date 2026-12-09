# TASK-007: Konfiguracja pakietu (`pyproject.toml`) i warstwa prezentacji dla UI (`engine/presenter.py`)

- **Gałąź robocza:** `feat/task-007`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Przygotowanie `spec-qa-engine` do bezpośredniego importu w lokalnym backendzie FastAPI oraz wyświetlania w React (New Video Compare) — w 100% offline, bez I/O, kompatybilne z Python 3.9+ i wolne od wycieku ścieżek.

### 1.1. `pyproject.toml`
Doprecyzować istniejący plik [pyproject.toml](pyproject.toml) pod lokalną instalację `pip install -e .` zgodnie z PEP 621:
- `name = "spec-qa-engine"`, `version = "0.1.0"`, zwięzłe `description`,
- `requires-python = ">=3.9"`,
- `dependencies = ["pydantic>=2.0", "PyYAML>=6.0"]`,
- zachować `[project.optional-dependencies] dev` (`pytest`, `pyflakes`), `[tool.setuptools.packages.find]` (`include = ["engine*", "domains*"]`) oraz `[tool.pytest.ini_options]`.

### 1.2. `engine/presenter.py`
Czysta, deterministyczna warstwa prezentacji (`from __future__ import annotations`, wyłącznie `stdlib`, `engine.schema` oraz `BLOCKING_FLAGS` z `engine.verdict` — zero I/O, zero sieci, zero importów z `domains/`).

Wszystkie modele dziedziczą po `ContractModel` z `engine.schema` (`extra="forbid"`, `allow_inf_nan=False`), aby nadawały się bezpośrednio jako schematy odpowiedzi FastAPI / JSON:

- **`ProfileOption` oraz `present_profile(profile: Profile) -> ProfileOption`:**
  - Pola: `profile_id: StrictStr`, `domain: Domain`, `version: StrictStr`, `description: StrictStr`, `requires_order_duration: StrictBool`, `safe_zones: List[SafeZoneSpec]`.
  - `requires_order_duration` przyjmuje `True`, jeśli reguła `"video.duration_s"` ma `from_order=True` w `profile.rules` **lub** w którymkolwiek wariancie `profile.variants[*].rules`; inaczej `False`.
  - Waliduje `isinstance(profile, Profile)` (inaczej `TypeError`), nie mutuje `profile`.

- **`HumanFlagItem`:**
  - Pola: `code: Flag`, `blocking: StrictBool`, `label: StrictStr`, `description: StrictStr`.
  - `blocking` wyliczane jako `code in BLOCKING_FLAGS`.
  - Kompletne polskie `label` i `description` dla wszystkich 5 flag: `PROFILE_STALE`, `PROFILE_EXPIRED`, `PROFILE_CONFLICT`, `ORDER_DIMENSIONS_UNPARSEABLE`, `SPEC_HASH_UNVERIFIED`.

- **`HumanCheckItem`:**
  - Pola: `rule_id: StrictStr`, `label: StrictStr`, `status: CheckStatus`, `status_label: StrictStr`, `strength: RuleStrength`, `source: CheckSource`, `source_label: StrictStr`, `measured: Any`, `required: Any`, `description: StrictStr`.
  - Polskie nazwy (`label`) dla wszystkich znanych reguł wideo/audio/kontenera (m.in. `container.format`, `video.codec`, `video.profile`, `video.pix_fmt`, `video.width`, `video.height`, `video.resolution`, `video.aspect_ratio`, `video.fps`, `video.duration_s`, `video.bitrate_kbps`, `video.field_order`, `video.color_space`, `video.color_primaries`, `video.color_transfer`, `audio.present`, `audio.codec`, `audio.sample_rate_hz`, `audio.channels`, `audio.bitrate_kbps`, `audio.loudness.integrated`, `audio.loudness.lra`, `audio.true_peak_db`) oraz czytelny bezpieczny fallback dla nieznanego `rule_id`.
  - `status_label` po polsku dla wszystkich 5 wartości `CheckStatus` (`PASS`, `FAIL`, `REVIEW`, `INFO`, `NOT_SPECIFIED`) oraz `source_label` dla wszystkich 3 wartości `CheckSource` (`spec`, `order`, `measurement_margin`).
  - `description`: czytelny polski opis wyniku i powodu wynikającego z kombinacji `CheckStatus` × `CheckSource` oraz `measured`/`required` (np. spełnienie wymogu, przekroczenie limitu, przekroczenie w pasie marginesu pomiarowego, brak faktu wejściowego, brak wartości w zleceniu, brak danych ze zlecenia z powodu nieparsowalnych wymiarów). Nie używa surowych ścieżek systemowych i nie wymaga zmian w `engine/schema.py`.

- **`HumanVerdictReport` oraz `present_verdict(verdict: Verdict, profile: Optional[Profile] = None) -> HumanVerdictReport`:**
  - Pola:
    - `verdict: VerdictStatus`
    - `status_label: StrictStr` (polskie etykiety dla wszystkich 6 wartości `VerdictStatus`: `PASS`, `FAIL`, `REVIEW`, `NOT_APPLICABLE`, `NO_PROFILE`, `ERROR`)
    - `summary: StrictStr` (czytelne polskie podsumowanie uwzględniające werdykt, liczbę błędów/uwag oraz aktywne flagi blokujące)
    - `profile_id: Optional[StrictStr]`
    - `profile_sha256: Optional[StrictStr]`
    - `profile_description: Optional[StrictStr]`
    - `flags: List[HumanFlagItem]`
    - `failed_items: List[HumanCheckItem]` (`CheckStatus.FAIL`)
    - `review_items: List[HumanCheckItem]` (`CheckStatus.REVIEW`)
    - `passed_items: List[HumanCheckItem]` (`CheckStatus.PASS`)
    - `info_items: List[HumanCheckItem]` (`CheckStatus.INFO` oraz `CheckStatus.NOT_SPECIFIED`)
    - `safe_zones: List[SafeZoneSpec]`
  - Zachowanie `present_verdict`:
    - Waliduje `isinstance(verdict, Verdict)` oraz opcjonalnie `isinstance(profile, Profile)` (`TypeError` dla błędnych typów).
    - Jeśli przekazano `profile` i `verdict.profile_id is not None` oraz `profile.profile_id != verdict.profile_id` -> rzuca `ValueError` (fail-closed).
    - Gdy `profile` jest podany i zgodny -> wypełnia `profile_description` oraz `safe_zones`; gdy `profile is None` -> `profile_description=None`, `safe_zones=[]`.
    - Sortuje każdą grupę checków deterministycznie po `rule_id` oraz `flags` po `code.value`; nie mutuje wejść.

### 1.3. `engine/__init__.py`
Wyeksportować `HumanCheckItem`, `HumanFlagItem`, `HumanVerdictReport`, `ProfileOption`, `present_profile`, `present_verdict` i dopisać je do `__all__`.

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `pyproject.toml`
- `engine/presenter.py`
- `engine/__init__.py`
- `tests/test_presenter.py`

**Bezwzględny zakaz** edycji `engine/schema.py`, `engine/registry.py`, `engine/evaluator.py`, `engine/verdict.py`, `engine/runner.py`, `domains/`, `profiles/`, `docs/`, `tests/fixtures/` oraz robienia commitów na `main`.

---

## 3. Kryteria akceptacji i testy (`tests/test_presenter.py`)

1. `present_profile`: poprawne `ProfileOption` dla obu profili z `profiles/video/*.yaml`, `requires_order_duration=True` zarówno z `rules`, jak i z `variants`, oraz `False` przy braku `from_order`, zachowane `safe_zones`.
2. `present_verdict`: poprawne mapowanie dla wszystkich 6 `VerdictStatus`, wszystkich 5 `Flag` (`blocking=True/False`), wszystkich 5 `CheckStatus` (`FAIL`, `REVIEW`, `PASS`, `INFO`, `NOT_SPECIFIED` do właściwych list) i wszystkich 3 `CheckSource` (`spec`, `order`, `measurement_margin`).
3. Polskie etykiety znanych reguł + bezpieczny fallback dla nieznanego `rule_id`.
4. Ścisła serializacja JSON (`json.dumps(report.model_dump(mode="json"), allow_nan=False)`), determinizm kolejności, brak mutacji wejść, `TypeError` dla błędnych argumentów oraz `ValueError` przy niezgodnym `profile.profile_id`.
5. 100% offline (zablokowany `socket`), zero wycieku ścieżek, zgodność z Python 3.9+.

---

## 4. Wskazówka oszczędzania kontekstu i komendy weryfikacyjne

Aby oszczędzać kontekst i czas (dla Implementera i QA):
- W trakcie pracy i kolejnych poprawek uruchamiaj **wyłącznie** test docelowy:
```bash
.venv/bin/pytest tests/test_presenter.py
```
- Pełny zestaw testów i walidację uruchom **dopiero na sam koniec** przed zgłoszeniem gotowości:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine domains tests
git diff --check
```
