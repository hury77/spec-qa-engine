# TASK-006: Produkcyjne profile wideo YAML, detekcja duplikatów kluczy YAML i testy E2E

- **Gałąź robocza:** `feat/task-006`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Domknięcie pełnego stosu `spec-qa-engine` w domenie wideo poprzez:
1. Dostarczenie pierwszych produkcyjnych profili specyfikacji YAML w `profiles/video/`, zgodnych ze schematem `engine/schema.py` i kluczami faktów produkowanymi przez `VideoExtractor` (`domains/video/extractor.py`).
2. Domknięcie zaległej uwagi doradczej z `tasks/QA-001.md` w `engine/registry.py` — wykrywanie zduplikowanych kluczy mapowania w plikach YAML (hardening fail-open).
3. Dodanie testów integracyjnych end-to-end w `tests/test_e2e_video_profiles.py`, spinających cały stos offline (`ProfileRegistry` + `video_factory` + `VideoExtractor` + `QAEngine`).

### 1.1. Produkcyjne profile wideo YAML w `profiles/video/`
Wszystkie profile muszą spełniać `Profile` z `engine/schema.py` oraz nie zawierać zduplikowanych kluczy YAML.
Uwaga techniczna na `StrictFloat` w `engine/schema.py`: pola `measurement_margin` oraz `safe_zones.*_pct` muszą być zapisane w YAML jako liczby zmiennoprzecinkowe z kropką dziesiętną (np. `0.5`, `10.0`), a `profile_id` musi używać kanonicznej notacji kropkowej.

1. **`profiles/video/social_9x16_1080p.yaml`:**
   - `profile_id: "social.vertical.1080p"`
   - `domain: "video"`, `version: "1.0.0"`, czytelny `description`, `source` (jawny `url` oraz `files: []`), `review` (`reviewed_by`, `reviewed_on` jako ISO-8601 `YYYY-MM-DD`, `valid_months`).
   - Bazowe `rules` dopasowane do faktów z `VideoExtractor`:
     - `container.format`: `allowed: ["mov,mp4,m4a,3gp,3g2,mj2"]`
     - `video.codec`: `equals: "h264"`
     - `video.pix_fmt`: `equals: "yuv420p"`
     - `video.resolution`: `equals: "1080x1920"`
     - `video.aspect_ratio`: `equals: "9:16"`
     - `video.fps`: `allowed: ["25/1", "30/1", "30000/1001"]`
     - `video.duration_s`: `from_order: true`, `tol_frames: 1`, `strength: "required"`
     - `audio.present`: `equals: true`
     - `audio.codec`: `equals: "aac"`
     - `audio.sample_rate_hz`: `equals: 48000`
     - `audio.channels`: `equals: 2`
     - `audio.loudness.integrated`: `target: -14.0`, `tol: 1.0`, `measure: "ebu_r128"`, `measurement_margin: 0.5`, `on_missing: "review"`
     - `audio.true_peak_db`: `max: -1.0`, `measure: "ebu_r128"`, `measurement_margin: 0.3`, `on_missing: "review"`
   - `variants`: dwa wzajemnie wykluczające się warianty dla `when: {video.fps: "25/1"}` oraz `when: {video.fps: "30000/1001"}` (nadpisujące pełny obiekt reguły np. dla `video.duration_s` z `from_order: true` i odpowiednim `tol_frames` / `strength`, bez polegania na deep-merge!).
   - `safe_zones`: co najmniej jedna strefa `margin` (`top_pct`, `bottom_pct`, `left_pct`, `right_pct` jako floaty) oraz jedna strefa wykluczeń UI typu `rect` (`x_pct`, `y_pct`, `w_pct`, `h_pct` jako floaty).

2. **`profiles/video/broadcast_16x9_1080p25.yaml`:**
   - `profile_id: "broadcast.hd.1080p25"`
   - `domain: "video"`, `version: "1.0.0"`, `description`, `source`, `review`.
   - Bazowe `rules`:
     - `container.format`: `allowed: ["mov,mp4,m4a,3gp,3g2,mj2"]`
     - `video.codec`: `allowed: ["h264", "prores"]`
     - `video.resolution`: `equals: "1920x1080"`
     - `video.aspect_ratio`: `equals: "16:9"`
     - `video.fps`: `equals: "25/1"`
     - `video.duration_s`: `from_order: true`, `tol_frames: 0`, `strength: "required"`
     - `audio.present`: `equals: true`, `on_missing: "fail"`
     - `audio.sample_rate_hz`: `equals: 48000`, `on_missing: "fail"`
     - `audio.channels`: `equals: 2`, `on_missing: "fail"`
     - `audio.loudness.integrated`: `target: -23.0`, `tol: 0.5`, `measure: "ebu_r128"`, `measurement_margin: 0.2`, `on_missing: "fail"`
     - `audio.true_peak_db`: `max: -1.0`, `measure: "ebu_r128"`, `measurement_margin: 0.2`, `on_missing: "fail"`
   - `safe_zones`: klasyczne strefy broadcastowe `margin` (np. `title_safe` i `action_safe` z wartościami float).

### 1.2. Hardening fail-open w `engine/registry.py` (uwaga doradcza z QA-001)
- Zaimplementować podklasę `yaml.SafeLoader` (np. `_UniqueKeySafeLoader(yaml.SafeLoader)`), która podczas konstruowania mapowań YAML wykrywa **zduplikowane klucze** na dowolnym poziomie zagnieżdżenia (w tym w root, `rules`, `variants`, `source`, `review`, `safe_zones`) zamiast cichego nadpisywania „last wins” z PyYAML.
- W przypadku wykrycia duplikatu klucza:
  - podnosi zredagowany `ProfileLoadError` (albo `ProfileValidationError` będący jego podklasą) z `from None` (czysty łańcuch wyjątków, brak wycieku ścieżek, nazw plików ani surowych wartości danych),
  - w przypadku niehashowalnych kluczy mapowania (np. listy/słowniki jako klucze YAML) nie wycieka surowego `TypeError` — również obsługuje je fail-closed jako `ProfileLoadError` z `from None`.
- Zachować pełną zgodność z Python 3.9+ i brak regresji w istniejących testach (w `tests/test_task_001_qa.py` istniejący test `test_yaml_duplicate_keys_are_not_silently_accepted` ma `strict=False`, więc przejdzie jako `XPASS` bez błędu — **nie modyfikować** `tests/test_task_001_qa.py`!).

### 1.3. Testy jednostkowe i E2E
- **`tests/test_registry.py`:** dopisać testy detekcji zduplikowanych kluczy YAML na poziomie głównym, wewnątrz `rules`, wewnątrz `variants` (przez `load_profile_from_bytes`, `load_profile_from_file` i `ProfileRegistry`) oraz weryfikację braku wycieku ścieżek/nazw plików w komunikacie i `__cause__`/`__context__`.
- **`tests/test_e2e_video_profiles.py`:** testy integracyjne end-to-end z użyciem `ProfileRegistry([REPO_ROOT / "profiles"])`, `tests/fixtures/video_factory.py`, `VideoExtractor` oraz `QAEngine`, uruchamiane w trybie 100% offline (z zablokowanym `socket.socket`).

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `profiles/video/social_9x16_1080p.yaml`
- `profiles/video/broadcast_16x9_1080p25.yaml`
- `engine/registry.py`
- `tests/test_registry.py`
- `tests/test_e2e_video_profiles.py`

**Bezwzględny zakaz** edycji `engine/schema.py`, `engine/evaluator.py`, `engine/verdict.py`, `engine/runner.py`, `domains/`, `docs/`, `tests/fixtures/`, `tests/test_task_001_qa.py` oraz wykonywania commitów na `main`.

---

## 3. Odniesienia do kontraktów i architektury

- `docs/CONTRACTS.md` (Sekcje 1, 2, 3 — pełne kontrakty `Profile`, `FactSet`, `Verdict` i reguły agregacji).
- `docs/ARCHITECTURE.md` (Sekcje 2.3, 3 — `profiles/video/`, 100% offline, deterministyczność, fail-closed, brak wycieku ścieżek, Python 3.9+).
- `tasks/QA-001.md` (uwaga doradcza dot. duplikatów kluczy YAML w PyYAML).

---

## 4. Kryteria akceptacji i przypadki brzegowe do przetestowania

1. **Rejestr prawdziwych profili (`tests/test_e2e_video_profiles.py`):**
   - `ProfileRegistry([REPO_ROOT / "profiles"])` ładuje oba produkcyjne profile bez błędów walidacji i bez duplikatów `profile_id` (`social.vertical.1080p`, `broadcast.hd.1080p25`), wyliczając 64-znakowy `sha256` dla każdego z nich.
2. **Pełny stos E2E offline (`QAEngine.evaluate_file`, zablokowany `socket`):**
   - **`PASS`:** poprawny MP4 (`1080x1920`, `"25/1"` oraz `"30000/1001"`, dopasowany poziom audio dla `-14.0` LUFS, `OrderContext(values={"video.duration_s": ...})`) na `social.vertical.1080p` (z weryfikacją wariantu `variants`) oraz poprawny MP4/MOV (`1920x1080`, `"25/1"`, loudness w granicach `-23.0 ± 0.5` LUFS) na `broadcast.hd.1080p25`.
   - **`REVIEW`:**
     - wynik `audio.loudness.integrated` naruszający `tol`, lecz mieszczący się w pasie `measurement_margin` -> check z `status == CheckStatus.REVIEW` oraz `source == CheckSource.MEASUREMENT_MARGIN`,
     - `OrderContext(dimensions_unparseable=True)` -> `VerdictStatus.REVIEW` z flagą `Flag.ORDER_DIMENSIONS_UNPARSEABLE`,
     - `evaluation_date` po dacie wygaśnięcia `reviewed_on + valid_months` -> `VerdictStatus.REVIEW` z flagą `Flag.PROFILE_EXPIRED`.
   - **`FAIL`:** zła rozdzielczość, zły FPS, loudness daleko poza `tol + measurement_margin`, brak wymaganego strumienia audio (`include_audio=False`).
   - **`NOT_SPECIFIED`:** pusty `OrderContext()` (brak `video.duration_s`) przy pozostałych regułach przechodzących -> check `video.duration_s` ma `status == CheckStatus.NOT_SPECIFIED`, a końcowy `Verdict` to `PASS` (lub `REVIEW`, jeśli nie podano `runtime_spec_context`? Uwaga: `SPEC_HASH_UNVERIFIED` jest informacyjne, więc nie blokuje `PASS`!).
   - **`ERROR` i brak wycieku danych:**
     - uszkodzony plik z `create_corrupt_video_file(...)` w tajnym katalogu -> `VerdictStatus.ERROR`, zero ścieżek i nazw plików w zserializowanym `Verdict`,
     - plik z `create_video_with_sensitive_metadata(...)` w tajnym katalogu -> po `evaluate_file(...)` zero wystąpień ścieżki katalogu, nazwy pliku i wrażliwych tagów NLE w całym JSON `Verdict`.
3. **Detekcja duplikatów YAML (`tests/test_registry.py`):**
   - Duplikat klucza na dowolnym poziomie (`profile_id`, `rules`, `variants`, `safe_zones` lub zagnieżdżone obiekty) odrzucany przez `ProfileLoadError`, bez wycieku ścieżek systemowych ani nazw plików w błędzie lub `__cause__`/`__context__`.

---

## 5. Komendy weryfikacyjne

Wszystkie komendy muszą zakończyć się kodem wyjścia `0`:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine domains tests
git diff --check
```
