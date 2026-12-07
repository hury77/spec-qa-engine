# TASK-004: Generator syntetycznych plików wideo offline (`tests/fixtures/video_factory.py`)

- **Gałąź robocza:** `feat/task-004`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Dostarczenie szybkiego, deterministycznego, działającego w **100% offline** generatora syntetycznych plików wideo do testów jednostkowych i integracyjnych (`tests/fixtures/video_factory.py`), wykorzystującego wyłącznie bibliotekę standardową Pythona (`stdlib`) oraz lokalne binarium `.venv/bin/ffmpeg`.

### 1.1. Zasady techniczne i izolacja
- **Python 3.9+:** zachować pełną kompatybilność składni i typowania (`from __future__ import annotations`, bez runtime-owych unii `X | Y`).
- **Wyłącznie `stdlib`:** brak dodatkowych zależności zewnętrznych (`subprocess`, `pathlib`, `sys`, `dataclasses`, `fractions`, `random`, `typing`).
- **Lokalne binaria bez `brew` i sieci:**
  - Wykrywanie `ffmpeg` (oraz opcjonalnie pomocniczego `ffprobe` w testach) względem `Path(sys.executable).parent` (tj. `.venv/bin/ffmpeg`), z możliwością jawnego nadpisania ścieżki binarium w argumencie funkcji/klasy (fail-closed, gdy binarium nie istnieje lub nie jest wykonywalne).
  - Wszystkie wywołania `ffmpeg` wykonywane wyłącznie przez `subprocess.run(..., shell=False, timeout=..., capture_output=True)` z jawnym, skończonym limitem czasu (`timeout > 0`, np. domyślnie `30.0` s) i deterministycznymi flagami (`-y`, `-nostdin`, `-hide_banner`, `-loglevel error`, `-bitexact`).
- **Bezpieczeństwo systemu plików:**
  - Zapisywanie plików **wyłącznie** wewnątrz jawnie wskazanego katalogu wyjściowego `output_dir` (np. `tmp_path` w `pytest`) — bez tworzenia jakichkolwiek plików w katalogu głównym repozytorium.
  - Odrzucanie niebezpiecznych nazw plików (pustych, zawierających separatory `/` lub `\`, `..`, bajt NUL `\x00`) oraz sprawdzanie, że ścieżka docelowa po rozwiązaniu pozostaje wewnątrz `output_dir`.

### 1.2. API i scenariusze w `tests/fixtures/video_factory.py` i `tests/fixtures/__init__.py`
Zaimplementować konfigurację specyfikacji (np. `@dataclass(frozen=True) class VideoSpec`) oraz czytelne funkcje pomocnicze do generowania deterministycznych fixture'ów:

1. **Poprawne pliki MP4 i MOV (`create_video_file`):**
   - Konfigurowalne parametry:
     - `container`: `"mp4"` lub `"mov"` (z dopasowaniem nazwy/rozszerzenia pliku `.mp4` / `.mov`),
     - `width: int` i `height: int` (np. `1080x1920`, `1920x1080`, jak i mniejsze rozdzielczości dla szybkich testów jednostkowych),
     - `fps: Union[str, int, float]` (np. `"25/1"`, `"30000/1001"`, walidowane przez `fractions.Fraction` jako wartość dodatnia `> 0`),
     - `duration_s: float` (krótkie czasy np. `0.5`–`2.0` s dla szybkości testów, `> 0`),
     - `video_codec: str` (domyślnie `"libx264"`, z szybkim presetem `ultrafast` i `pix_fmt="yuv420p"` dla determinizmu i szybkości).
   - Syntetyczne źródło obrazu (np. `color=c=black:s={width}x{height}:r={fps}:d={duration_s}` lub `testsrc2`).

2. **Warianty audio:**
   - **Z audio (`include_audio=True`):** syntetyczny strumień audio (domyślnie `aac`, `48000` Hz, `2` kanały / stereo) generowany z deterministycznego źródła `sine=frequency=1000:sample_rate=48000:duration={duration_s}` z regulacją poziomu wzmocnienia/amplitudy (np. `audio_volume_db: float = -23.0` przez filtr `volume={audio_volume_db}dB`), co umożliwia testowanie różnic loudness / true peak w `TASK-005`.
   - **Bez audio (`include_audio=False`):** plik wideo całkowicie pozbawiony strumienia audio (`-an`).

3. **Plik z celowo wstrzykniętymi wrażliwymi metadanymi/tagami (`create_video_with_sensitive_metadata` lub parametr `metadata: Optional[Mapping[str, str]]`):**
   - Wstrzykiwanie dowolnych tagów kontenera (np. `comment`, `title`, `artist`, `encoder` lub dedykowanych tagów NLE zawierających fikcyjną ścieżkę projektu `/Users/editor/Projects/SecretClient_2026/master.prproj` i nazwę klienta) przy użyciu flag `-metadata key=value` oraz `-movflags use_metadata_tags` (dla MP4/MOV), tak aby surowy `ffprobe` faktycznie zwracał te tagi w `format.tags` (pod testy redakcji w `TASK-005`).

4. **Uszkodzone pliki do testów fail-closed (`create_corrupt_video_file`):**
   - Tryby uszkodzenia (np. `mode: Literal["random_bytes", "truncated_mp4", "empty"]` lub stałe stringi dla Pythona 3.9):
     - `"random_bytes"`: deterministyczny ciąg pseudolosowych/śmieciowych bajtów (stały seed `random.Random(seed)`) zapisany z rozszerzeniem `.mp4`,
     - `"truncated_mp4"`: wygenerowany poprawny MP4 ucięty do początkowego fragmentu (np. pierwsze `N` bajtów / ułamek rozmiaru bez atomu `moov`),
     - `"empty"`: pusty plik `0` bajtów z rozszerzeniem `.mp4`.

5. **Walidacja błędów (fail-closed):**
   - Wyraźny wyjątek (np. `VideoFactoryError` / `ValueError`) dla: `width <= 0`, `height <= 0`, nieparzystych wymiarów przy `yuv420p` (albo jawnego odrzucenia nieparzystych wymiarów przy `libx264`/`yuv420p`), `duration_s <= 0`, nieobsługiwanego kontenera, pustego/niepoprawnego/niedodatniego `fps`, `timeout <= 0`, niefinitycznych wartości `float`, lub błędów uruchomienia `ffmpeg`.

6. **`tests/fixtures/__init__.py`:**
   - Eksport publicznego API z `tests.fixtures.video_factory`.

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `tests/fixtures/__init__.py`
- `tests/fixtures/video_factory.py`
- `tests/test_video_factory.py`

**Bezwzględny zakaz** edycji `engine/`, `domains/`, `profiles/`, dokumentacji (`docs/`) oraz wykonywania commitów na `main`.

---

## 3. Odniesienia do kontraktów i architektury

- `docs/ARCHITECTURE.md`:
  - Sekcja 2.2 (`domains/video/`, użycie lokalnego `ffmpeg`/`ffprobe`).
  - Sekcja 3 (100% offline, deterministyczność, fail-closed, Python 3.9+, użycie `.venv/bin/python`, `.venv/bin/pytest`, `.venv/bin/pyflakes`).

---

## 4. Kryteria akceptacji i przypadki brzegowe do przetestowania (`tests/test_video_factory.py`)

Testy w `tests/test_video_factory.py` weryfikują wygenerowane pliki za pomocą lokalnego `.venv/bin/ffprobe` (`-v error -print_format json -show_format -show_streams`, `shell=False`, `timeout`):

1. **Kontenery i geometria wideo:**
   - Poprawne pliki `.mp4` oraz `.mov` przechodzą `ffprobe` z kodem `0`.
   - Rozdzielczości `1080x1920` (pionowe 9:16) oraz `1920x1080` (poziome 16:9) dokładnie zgadzają się w `streams` (`width`, `height`, `codec_name == "h264"`).
   - Klatkaż `"25/1"` oraz `"30000/1001"` zgadza się w `r_frame_rate` / `avg_frame_rate` z dokładnością `fractions.Fraction`.
   - Czas trwania zbliżony do zadanego `duration_s`.
2. **Warianty audio:**
   - Plik z audio zawiera strumień `audio` (`codec_name == "aac"`, `sample_rate == "48000"`, `channels == 2`).
   - Weryfikacja różnicy poziomu sygnału między wariantem cichym (np. `-40.0` dB) a głośnym (np. `-6.0` dB) — np. poprzez krótki odczyt `volumedetect` z `.venv/bin/ffmpeg` lub sprawdzenie strumienia.
   - Plik bez audio (`include_audio=False`) ma dokładnie `0` strumieni audio w `ffprobe`.
3. **Wrażliwe metadane kontenera:**
   - Plik utworzony przez helper z wrażliwymi metadanymi faktycznie zawiera w surowym JSON z `ffprobe` (`format.tags`) wstrzyknięte wartości `comment`, `title`, `artist` (w tym fikcyjną ścieżkę `/Users/...` i nazwę klienta), aby umożliwić testy redakcji w `TASK-005`.
4. **Pliki uszkodzone i walidacja fail-closed:**
   - `"random_bytes"`, `"truncated_mp4"` i `"empty"` powstają deterministycznie w `tmp_path` i powodują błąd `ffprobe` (niezerowy `returncode`).
   - Błędne parametry (`width=0`, `height=-10`, `duration_s=0`, `fps="0/1"`, `fps="abc"`, `container="avi"`, nazwa pliku `"../evil.mp4"`, brakujące binarium `ffmpeg`) podnoszą jawny błąd przed lub bez zostawiania śmieci poza `tmp_path`.
5. **Offline, determinizm i wydajność:**
   - Wywołanie z zablokowanym `socket.socket` działa bezbłędnie (100% offline).
   - Cały plik `tests/test_video_factory.py` wykonuje się szybko (bez generowania długich materiałów) i nie zostawia żadnych plików w repozytorium.

---

## 5. Komendy weryfikacyjne

Wszystkie komendy muszą zakończyć się kodem wyjścia `0`:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine tests
git diff --check
```
