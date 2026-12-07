# TASK-005: Ekstraktor domeny wideo (`domains/video/probe.py`, `domains/video/extractor.py`)

- **Gałąź robocza:** `feat/task-005`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Dostarczenie pierwszej wtyczki domenowej `domains/video/` implementującej kontrakt `DomainExtractor` z `engine/runner.py`:
- **`domains/video/probe.py`** — czysty wrapper `stdlib-only` wywołujący lokalne binaria `.venv/bin/ffprobe` i `.venv/bin/ffmpeg` (`shell=False`, jawny timeout, zero wycieku ścieżek i surowego `stderr`),
- **`domains/video/extractor.py`** — `VideoExtractor` zwracający płaski, zredagowany `FactSet` zgodny z `docs/CONTRACTS.md` §2.

Stan wyjściowy `domains/` na `main`: szkielet zawierający wyłącznie puste pliki `domains/__init__.py` oraz `domains/video/__init__.py`.

### 1.1. `domains/video/probe.py` (wyłącznie `stdlib`, Python 3.9+, 100% offline)
- **Zasada zależności:** wyłącznie biblioteka standardowa Pythona (`subprocess`, `json`, `re`, `math`, `os`, `sys`, `dataclasses`, `pathlib`, `typing`). **Zakaz** importowania `pydantic`, `yaml`, `engine/` oraz jakichkolwiek modułów sieciowych.
- **Wykrywanie lokalnych binariów:**
  - Domyślnie względem `Path(sys.executable).parent` (`.venv/bin/ffprobe` oraz `.venv/bin/ffmpeg`) z możliwością jawnego nadpisania w konfiguracji (`ffprobe_bin`, `ffmpeg_bin`).
  - Fail-closed, gdy binarium nie istnieje, nie jest regularnym plikiem lub nie jest wykonywalne (`os.X_OK`).
- **Wywołania procesów potomnych:**
  - Wyłącznie `subprocess.run(..., shell=False, timeout=..., capture_output=True, check=False)` z jawnymi, dodatnimi limitami czasu (`probe_timeout_s > 0`, `loudness_timeout_s > 0`, odrzucanie `bool`, `NaN`, `±Inf`).
- **Zredagowana hierarchia wyjątków:**
  - `VideoProbeError(Exception)` oraz `VideoProbeTimeoutError(VideoProbeError)` (z odpowiednikiem także dla błędów głośności, np. jako podklasa `VideoProbeError`).
  - **Bezwzględny zakaz wycieku ścieżek, nazw plików oraz surowego `stderr`** w komunikatach wyjątków ani w `__cause__` / `__context__` (wszystkie wyjątki podnoszone przez `raise ... from None` lub poza blokiem `except`).
- **Funkcje inspekcji:**
  - `probe_media(file_path: Union[Path, str], *, ffprobe_bin: Optional[Union[Path, str]] = None, timeout_s: float = 15.0) -> Dict[str, Any]`:
    - Wywołuje `ffprobe -v error -print_format json -show_format -show_streams <file_path>`.
    - Parsuje `stdout` przez `json.loads` (z obsługą błędnego JSON lub wartości `NaN`/`Inf`) i zwraca słownik z `format` i `streams` do dalszego oczyszczenia w `extractor.py`.
  - `measure_loudness(file_path: Union[Path, str], *, ffmpeg_bin: Optional[Union[Path, str]] = None, timeout_s: float = 30.0) -> Optional[LoudnessResult]`:
    - Wywołuje `ffmpeg -nostdin -hide_banner -i <file_path> -map 0:a:0 -filter_complex ebur128=peak=true -f null -`.
    - Parsuje blok `Summary:` ze `stderr` (`I:` -> integrated LUFS, `LRA:` -> LRA, `Peak:` -> true peak dBTP).
    - Odporność na brak strumienia audio (gdy brak audio, `extractor.py` nie wywołuje pomiaru, a sama funkcja przy braku audio/podsumowania lub `-inf` przy cyfrowej ciszy obsługuje sytuację bezpiecznie i nigdy nie zwraca `NaN`/`±Inf`).

### 1.2. `domains/video/extractor.py` (`VideoExtractor` + `VideoExtractorConfig`)
- **Kierunek zależności:** importuje z `engine` wyłącznie `Domain` i `FactSet` (z `engine.schema`) oraz lokalnie `domains.video.probe`. **Zakaz** importowania `engine.runner`, `engine.evaluator`, `engine.registry`, `engine.verdict` (zgodność z `DomainExtractor` z `engine/runner.py` jest strukturalna przez `Protocol`).
- **Konfiguracja (`VideoExtractorConfig`):**
  - Parametry: `measure_loudness: bool = True`, `ffprobe_bin: Optional[Union[Path, str]] = None`, `ffmpeg_bin: Optional[Union[Path, str]] = None`, `probe_timeout_s: float = 15.0`, `loudness_timeout_s: float = 30.0` (z walidacją fail-closed limitów czasu i typów).
- **Klasa `VideoExtractor`:**
  - `@property def domain(self) -> Domain:` zwraca `Domain.VIDEO`.
  - `def extract(self, file_path: Union[Path, str]) -> FactSet:` (kompatybilne z `DomainExtractor` i `QAEngine.evaluate_file`).
- **Mapowanie na płaski `FactSet` (`schema_version="1.0"`, `domain=Domain.VIDEO`):**
  - `file_extension`: wyłącznie z małych liter z wiodącą kropką (np. `".mp4"`, `".mov"`) albo `""` (bez ścieżek i nazwy bazowej; dla katalogu lub nietypowego rozszerzenia niezgodnego ze schematem `FactSet` użyć `""`).
  - `file_size_bytes`: rozmiar pliku w bajtach (`0` gdy plik nie istnieje lub nie jest regularnym plikiem).
  - Płaski słownik `facts` (bez zagnieżdżonych `dict`/`list`, bez `NaN`/`±Inf`):
    - **Kontener:** `container.format`
    - **Wideo** (pierwszy strumień `codec_type == "video"`):
      - `video.codec` (`codec_name`)
      - `video.profile` (`profile`, jeśli dostępny)
      - `video.pix_fmt` (`pix_fmt`, jeśli dostępny)
      - `video.width` (`int`), `video.height` (`int`)
      - `video.resolution` (`f"{width}x{height}"`)
      - `video.aspect_ratio` (zredukowany przez `math.gcd` ułamek `f"{width // g}:{height // g}"`, np. `"9:16"`, `"16:9"`)
      - `video.fps` (kanoniczny string `"N/D"` np. `"25/1"`, `"30000/1001"` przez `fractions.Fraction` z `avg_frame_rate` / `r_frame_rate`)
      - `video.duration_s` (`float`, z dokładnością do wartości skończonej `> 0`)
      - `video.bitrate_kbps` (`float`, przeliczone z `bit_rate` w bps `/ 1000.0`, jeśli dostępne)
      - `video.field_order`, `video.color_space`, `video.color_primaries`, `video.color_transfer` (jeśli obecne i niepuste w `ffprobe`)
    - **Audio:**
      - `audio.present` (`bool` — `True`, gdy istnieje co najmniej jeden strumień `codec_type == "audio"`, inaczej `False`)
      - Gdy strumień audio istnieje (pierwszy strumień `codec_type == "audio"`):
        - `audio.codec` (`codec_name`)
        - `audio.sample_rate_hz` (`int`)
        - `audio.channels` (`int`)
        - `audio.bitrate_kbps` (`float`, jeśli dostępne)
      - Gdy `measure_loudness=True` i pomiar się powiódł (oraz wartości są skończone):
        - `audio.loudness.integrated` (`float`)
        - `audio.loudness.lra` (`float`)
        - `audio.true_peak_db` (`float`)
- **Ścisła biała lista (allowlist) dla `raw_probe`:**
  - `raw_probe` konstruowane jest **od zera** wyłącznie z jawnie dozwolonych kluczy technicznych:
    - `format`: `{"format_name", "duration", "size", "bit_rate", "nb_streams"}` (tylko obecne pola o wartościach JSON bez `NaN`/`Inf`),
    - `streams`: lista słowników po strumieniach zawierająca wyłącznie jawne klucze techniczne (`"index"`, `"codec_type"`, `"codec_name"`, `"profile"`, `"pix_fmt"`, `"width"`, `"height"`, `"r_frame_rate"`, `"avg_frame_rate"`, `"duration"`, `"bit_rate"`, `"field_order"`, `"color_space"`, `"color_primaries"`, `"color_transfer"`, `"sample_rate"`, `"channels"`, `"channel_layout"`).
  - **Bezwzględny zakaz kopiowania** `format.filename`, jakichkolwiek ścieżek, `format.tags`, `stream.tags`, `side_data_list` / `side_data` ani nieznanych kluczy — wrażliwe tagi kontenera (np. `comment`, `title`, `artist`, `nle_project_path`) nie mogą nigdy trafić do `FactSet`.
- **Obsługa błędów (fail-closed, zero wycieku ścieżek):**
  - Nieistniejący plik, katalog zamiast pliku, plik pusty (`0` B), uszkodzony/ucięty kontener, losowe bajty `.mp4`, timeout lub błąd `ffprobe` -> `extract(...)` zwraca poprawny `FactSet(schema_version="1.0", domain=Domain.VIDEO, file_extension=..., file_size_bytes=..., facts={}, raw_probe={}, extraction_errors=[...])` ze zredagowanym kodem/opisem błędu (bez ścieżek i nazw plików).
  - Błąd lub timeout pomiaru `measure_loudness` przy poprawnym `ffprobe` -> zwraca częściowy `FactSet` z wydobytymi faktami wideo/audio, bez kluczy loudness, oraz zredagowanym wpisem w `extraction_errors`.

### 1.3. `domains/__init__.py` oraz `domains/video/__init__.py`
Eksport `VideoExtractor`, `VideoExtractorConfig`, `VideoProbeError`, `VideoProbeTimeoutError`.

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `domains/__init__.py`
- `domains/video/__init__.py`
- `domains/video/probe.py`
- `domains/video/extractor.py`
- `tests/test_video_extractor.py`

**Bezwzględny zakaz** edycji `engine/`, `profiles/`, `docs/`, `tests/fixtures/` oraz wykonywania commitów na `main`.

---

## 3. Odniesienia do kontraktów i architektury

- `docs/CONTRACTS.md`: Sekcja 2 (`2.1`–`2.2` — kontrakt `FactSet`, płaski `facts`, redakcja `raw_probe` i `extraction_errors`).
- `docs/ARCHITECTURE.md`:
  - Sekcja 2.2 (`domains/video/`, `stdlib-only probe.py`, izolacja od reguł publishera).
  - Sekcja 2.4 (kierunek zależności).
  - Sekcja 3 (100% offline, deterministyczność, fail-closed, brak wycieku ścieżek/tagów, Python 3.9+, `.venv/bin/*`).
- `engine/runner.py`: definicja `@runtime_checkable class DomainExtractor(Protocol)`.

---

## 4. Kryteria akceptacji i przypadki brzegowe do przetestowania (`tests/test_video_extractor.py`)

Testy w `tests/test_video_extractor.py` powinny wykorzystywać generator `tests/fixtures/video_factory.py` z `TASK-004`:

1. **Poprawne pliki MP4 i MOV:**
   - Pionowy MP4 (`1080x1920`, `"25/1"`, audio AAC 48 kHz stereo) -> poprawne `facts`: `video.width=1080`, `video.height=1920`, `video.resolution="1080x1920"`, `video.aspect_ratio="9:16"`, `video.fps="25/1"`, `video.codec="h264"`, `audio.present=True`, `audio.codec="aac"`, `audio.sample_rate_hz=48000`, `audio.channels=2`, skończone `audio.loudness.integrated`, `audio.loudness.lra`, `audio.true_peak_db`, `extraction_errors == []`.
   - Poziomy MOV (`1920x1080`, `"30000/1001"`, audio) -> `file_extension == ".mov"`, `video.aspect_ratio == "16:9"`, `video.fps == "30000/1001"`.
2. **Warianty audio i loudness:**
   - Porównanie sygnału głośnego (`audio_volume_db=-6.0`) i cichego (`audio_volume_db=-30.0`) -> głośniejszy plik ma wyższe `audio.loudness.integrated` oraz `audio.true_peak_db`.
   - Wideo bez audio (`include_audio=False`) -> `audio.present is False`, brak kluczy `audio.codec`, `audio.loudness.*`, `audio.true_peak_db`, `extraction_errors == []` (brak zbędnego wywołania `measure_loudness`).
   - Konfiguracja `measure_loudness=False` -> pomija pomiar głośności i nie wypełnia kluczy `audio.loudness.*`.
3. **Redakcja wrażliwych tagów i brak wycieku ścieżek:**
   - Plik z `create_video_with_sensitive_metadata(...)` zapisany w ścieżce z tajną nazwą katalogu i pliku (`secret_campaign_dir/tajny_spot.mp4`) -> po zserializowaniu pełnego `FactSet` (`model_dump_json()`) **zero wystąpień** ścieżki katalogu, nazwy pliku, `SecretClient_2026`, `master.prproj`, `Jane Editor`, `final_cut.mov`, `tags`, `filename`.
4. **Fail-closed dla błędów i uszkodzonych danych:**
   - `random_bytes`, `truncated_mp4`, `empty`, plik nieistniejący, katalog zamiast pliku -> zwracany `FactSet` z `facts == {}` i niepustym `extraction_errors`; zero wycieku ścieżki/nazwy pliku w całym `FactSet`.
   - Błąd lub timeout `ffmpeg` podczas `measure_loudness` przy poprawnym `ffprobe` -> zwracany częściowy `FactSet` (obecne fakty wideo/audio, brak kluczy loudness, niepuste zredagowane `extraction_errors`).
   - Błędy w `probe.py` (timeout, brak binarium, błąd procesu) nie przenoszą ścieżek ani w `str(exc)`, ani w `__cause__` / `__context__`.
5. **Kompatybilność protokołu, izolacja i offline:**
   - `isinstance(VideoExtractor(), DomainExtractor)` jest `True`; smoke test połączenia z `QAEngine.evaluate_file(...)`.
   - Statyczne sprawdzenie importów: `domains/video/probe.py` nie importuje spoza `stdlib`; brak wywołań sieciowych (test z zablokowanym `socket`); Python 3.9+.

---

## 5. Komendy weryfikacyjne

Wszystkie komendy muszą zakończyć się kodem wyjścia `0`:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine domains tests
git diff --check
```
