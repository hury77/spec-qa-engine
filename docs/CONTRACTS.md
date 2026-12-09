# Contracts (`spec-qa-engine`)

Dokument definiuje ścisłe kontrakty danych pomiędzy warstwami `profiles/`, `domains/` oraz `engine/`. Każde odstępstwo od poniższych struktur traktowane jest jako błąd walidacji (fail-closed).

---

## 1. Kontrakt `Profile` (YAML)

Plik YAML definiujący wymagania techniczne specyfikacji wydawcy/nadawcy.

### 1.1. Struktura główna

| Pole | Typ | Wymagane | Opis |
| :--- | :--- | :--- | :--- |
| `profile_id` | `str` | Tak | Kanoniczny identyfikator w notacji kropkowej (np. `meta.ig.stories_9x16`, `xr.es.tvc_hd`, `custom.<nazwa>`). |
| `domain` | `"video" \| "html5"` | Tak | Domena ekstraktora obsługującego profil. |
| `version` | `str` | Tak | Wersja definicji profilu (np. `"1.0.0"`). |
| `description` | `str` | Tak | Zwięzły opis techniczny przeznaczenia profilu. |
| `source` | `SourceSpec` | Tak | Metadane dokumentacji źródłowej specyfikacji. |
| `review` | `ReviewSpec` | Tak | Metadane weryfikacji profilu i okresu ważności. |
| `rules` | `dict[str, RuleSpec]` | Tak | Słownik bazowych reguł walidacji (`klucz_faktu -> reguła`). |
| `variants` | `list[VariantSpec]` | Nie | Lista warunkowych nadpisań reguł (domyślnie `[]`). |
| `safe_zones` | `list[SafeZoneSpec]` | Nie | Definicje stref bezpieczeństwa obrazu i wykluczeń UI (domyślnie `[]`). |

#### `source` (`SourceSpec`)
```yaml
source:
  url: "https://example.com/publisher-spec" # wyłącznie dokumentacyjnie (brak zapytań sieciowych)
  files:
    - name: "spec_2026_v2.pdf"
      sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
```
- `url`: `str` (może być pusty lub `null` dla profili czysto lokalnych, ale klucz jest jawny).
- `files`: lista obiektów `{name: str, sha256: str (64 znaki hex)}`.
- Silnik `engine/` **nigdy** sam nie szuka plików PDF/specyfikacji na dysku. Wywołujący może opcjonalnie przekazać `runtime_spec_context` (`observed_url`, `observed_file_hashes`):
  - jeśli `runtime_spec_context` zawiera `observed_url` lub `observed_file_hashes` niezgodne z `profile.source` -> ustawiana jest flaga blokująca `PROFILE_STALE`;
  - jeśli profil definiuje `source.url` lub `source.files`, a wywołujący nie przekazał `runtime_spec_context` -> ustawiana jest informacyjna flaga `SPEC_HASH_UNVERIFIED` (nie blokuje `PASS`).

#### `review` (`ReviewSpec`)
```yaml
review:
  reviewed_by: "qa-team"
  reviewed_on: "2026-11-15" # ISO-8601 YYYY-MM-DD
  valid_months: 6           # int > 0
```
- Przekroczenie `reviewed_on + valid_months < evaluation_date` ustawia flagę blokującą `PROFILE_EXPIRED`.
- `PROFILE_STALE` **nie** jest ostrzeżeniem czasowym — dotyczy wyłącznie niezgodności źródła specyfikacji w `runtime_spec_context`.

### 1.2. `rules` (`dict[str, RuleSpec]`)

Kluczem słownika jest identyfikator faktu/reguły (np. `"container.format"`, `"video.codec"`, `"video.resolution"`, `"video.fps"`, `"video.duration_s"`, `"audio.loudness.integrated"`).

#### Operatory i modyfikatory reguły

| Pole | Typ | Opis |
| :--- | :--- | :--- |
| `equals` | `str \| int \| float \| bool` | Wartość zmierzona musi być dokładnie równa podanej wartości (z uwzględnieniem ewentualnego `tol` / `tol_frames`). |
| `allowed` | `list[str \| int \| float \| bool]` | Wartość zmierzona musi należeć do niepustego zbioru dozwolonych wartości. |
| `min` | `int \| float` | Wartość zmierzona musi spełniać `measured >= min`. |
| `max` | `int \| float` | Wartość zmierzona musi spełniać `measured <= max`. |
| `target` | `int \| float` | Wartość docelowa używana łącznie z polem `tol` (`abs(measured - target) <= tol`). |
| `tol` | `int \| float` | Nieujemna tolerancja liczbowa dla `target` (lub `equals` liczbowego / `from_order`). Wymagana, gdy użyto `target`. |
| `tol_frames` | `int` | Nieujemna tolerancja wyrażona w klatkach wideo (np. dla czasu trwania: przeliczana przez `video.fps` jako `tol_frames / fps`). |
| `measure` | `str` | Metoda/standard pomiaru (dla reguł `loudness`, np. `"ebu_r128"` lub `"itu_bs1770"`). |
| `measurement_margin` | `float` | Opcjonalny parametr liczbowy (domyślnie `0.0` / wyłączony do czasu kalibracji), definiujący pas niepewności pomiaru narzędzi poza twardym limitem ze specki (np. dla `audio.loudness` / `audio.true_peak_db`). |
| `from_order` | `bool` | Gdy `true`, wartość wymagana (`equals` / `target`) pochodzi z zewnętrznego kontekstu zlecenia (`order_context`), a nie ze stałej w profilu. |
| `strength` | `"required" \| "review" \| "info"` | Siła reguły. Domyślnie `"required"`. |
| `on_missing` | `"review" \| "fail"` | Zachowanie, gdy wymagany fakt nie istnieje w `FactSet` (lub brak wartości `from_order` w zleceniu). Domyślnie `"review"`. |

**Zasady walidacji reguły:**
- Reguła musi definiować co najmniej jeden warunek ewaluacji (`equals`, `allowed`, `min`, `max`, `target`, lub `from_order: true`).
- `equals`, `allowed` oraz `target` wykluczają się wzajemnie w obrębie jednej reguły (chyba że `from_order: true` dostarcza wartość dynamiczną z modyfikatorem `tol` / `tol_frames`).
- `min` i `max` mogą występować razem (`min <= max`).
- Gdy wynik narusza limit ze specki, ale mieści się w pasie `measurement_margin` (> `0.0`), check otrzymuje `status: "REVIEW"` oraz `source: "measurement_margin"` (zamiast twardego `FAIL`). Gdy reguła ma `strength: "review"`, status checka przyjmuje maksymalnie `REVIEW` (dla `strength: "required"` poza tolerancją i poza `measurement_margin` -> `FAIL`; dla `strength: "info"` -> zawsze `INFO`).
- Dla reguł z `from_order: true` silnik przyjmuje opcjonalny obiekt `order_context` ze sparsowanymi wartościami (np. `{"video.duration_s": 15.0, "video.resolution": "1080x1920", "video.aspect_ratio": "9:16"}`) oraz opcjonalną flagą `dimensions_unparseable: bool` (parsowanie surowego tekstu należy do warstwy adaptera, nie do rdzenia):
  - jeśli `dimensions_unparseable: true` -> ustawiana jest flaga blokująca `ORDER_DIMENSIONS_UNPARSEABLE`, a reguły z `from_order: true` dostają `status: "REVIEW"` (`source: "order"`);
  - jeśli `dimensions_unparseable: false`, a w `order_context` brakuje wartości dla reguły z `from_order: true` -> check dostaje `status: "NOT_SPECIFIED"` (bez zgadywania).

### 1.3. `variants` (`list[VariantSpec]`)

Mechanizm warunkowego nadpisywania reguł (np. inne wymagania bitrate lub rozdzielczości w zależności od proporcji ekranu lub czasu trwania).

```yaml
variants:
  - when:
      video.aspect_ratio: "9:16"
    rules:
      video.resolution:
        equals: "1080x1920"
        strength: "required"
```

- `when`: niepusty słownik warunków dopasowania (`klucz -> oczekiwana_wartość` lub lista wartości dopasowywana względem `FactSet` / `order_context`). Wszystkie klucze w `when` muszą być spełnione (logiczne AND).
- **Wyłączność dopasowania:** w pojedynczym przebiegu ewaluacji może pasować **0 lub 1** wariant. Dopasowanie **więcej niż 1 wariantu (`>1`)** jest błędem konfiguracji/wejścia: silnik ustawia flagę `PROFILE_CONFLICT` i nie wykonuje niejednoznacznego łączenia.
- **Zasada nadpisywania (brak deep-merge):** dopasowany wariant **wymienia cały obiekt reguły** pod danym kluczem w `rules`. Pola z bazowej reguły (np. bazowe `tol`, `strength` czy `on_missing`) **nie są dziedziczone** — nadpisujący wpis musi być kompletną definicją `RuleSpec`. Klucze `rules` niewymienione w wariancie pozostają bez zmian.

### 1.4. `safe_zones` (`list[SafeZoneSpec]`, opcjonalne)

Lista definicji stref ochronnych wyrażonych procentowo względem wymiarów klatki (`0.0` – `100.0`). Obsługiwane są dwa warianty wpisów:

1. **Marginesy krawędziowe (`margin`):**
   ```yaml
   safe_zones:
     - name: "title_safe"
       top_pct: 10.0
       bottom_pct: 15.0
       left_pct: 5.0
       right_pct: 5.0
   ```
2. **Prostokąty wykluczeń UI (`rect`):**
   ```yaml
   safe_zones:
     - name: "cta_overlay"
       x_pct: 0.0
       y_pct: 80.0
       w_pct: 100.0
       h_pct: 20.0
   ```
   Warunki poprawności: wartości w przedziale `[0, 100]`, `left_pct + right_pct < 100`, `top_pct + bottom_pct < 100`, `x_pct + w_pct <= 100`, `y_pct + h_pct <= 100`.

---

## 2. Kontrakt `FactSet` (JSON z `DomainExtractor`)

Struktura zwracana przez każdy ekstraktor domenowy (`domains/video/`, docelowo `domains/html5/`).

### 2.1. Schemat

```json
{
  "schema_version": "1.0",
  "domain": "video",
  "file_extension": ".mp4",
  "file_size_bytes": 15482910,
  "facts": {
    "container.format": "mov,mp4,m4a,3gp,3g2,mj2",
    "video.codec": "h264",
    "video.resolution": "1080x1920",
    "video.width": 1080,
    "video.height": 1920,
    "video.fps": "25/1",
    "video.duration_s": 15.0,
    "audio.codec": "aac",
    "audio.sample_rate_hz": 48000,
    "audio.channels": 2,
    "audio.loudness.integrated": -23.1
  },
  "raw_probe": {
    "format": {
      "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
      "duration": "15.000000",
      "bit_rate": "8257552"
    },
    "streams": []
  },
  "extraction_errors": []
}
```

### 2.2. Reguły pól `FactSet`

- `schema_version` (`str`): wersja schematu kontraktu (np. `"1.0"`).
- `domain` (`"video" | "html5"`): identyfikator domeny.
- `file_extension` (`str`): rozszerzenie pliku z małych liter z wiodącą kropką (np. `".mp4"`, `".mov"`, `".zip"`) lub `""` w przypadku braku. Nigdy nie zawiera nazwy bazowej pliku ani katalogu.
- `file_size_bytes` (`int`): rozmiar pliku w bajtach (`>= 0`).
- `facts` (`dict[str, str | int | float | bool | None]`): **płaski** słownik (`klucz -> wartość prymitywna`). Zagnieżdżone słowniki lub listy wewnątrz `facts` są zabronione; hierarchię wyraża notacja kropkowa w kluczach (np. `"video.resolution"`, `"video.fps"`, `"audio.loudness.integrated"`). Ułamki klatkażu zapisywane są kanonicznie jako string `"N/D"` (np. `"25/1"`, `"30000/1001"`).
- `raw_probe` (`dict[str, Any]`): zredagowana migawka surowych danych technicznych z narzędzia inspekcji (np. `ffprobe`).
  - **Zakaz wycieku danych:** pole `filename`, ścieżki systemowe oraz słowniki `tags` zawierające dane nietechniczne/osobowe/ścieżki projektu muszą zostać usunięte na etapie ekstrakcji przed utworzeniem `FactSet`.
- `extraction_errors` (`list[str]`): lista czytelnych kodów/komunikatów błędów napotkanych podczas ekstrakcji (np. timeout pomiaru loudness, uszkodzony strumień). **Bezwzględny zakaz umieszczania ścieżek i nazw plików w komunikatach.**

---

## 3. Kontrakt `Verdict` (JSON z `engine`)

Wynik ewaluacji `FactSet` względem wybranego `Profile` (oraz opcjonalnego `order_context`).

### 3.1. Schemat

```json
{
  "verdict": "REVIEW",
  "flags": [
    "PROFILE_STALE"
  ],
  "profile_id": "xr.es.tvc_hd",
  "profile_sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
  "checks": [
    {
      "rule_id": "video.resolution",
      "status": "PASS",
      "strength": "required",
      "source": "spec",
      "measured": "1920x1080",
      "required": "1920x1080",
      "message": "Resolution matches specification."
    }
  ]
}
```

### 3.2. Dozwolone wartości i pola

#### `verdict` (dokładnie jedna wartość)
- `PASS` — wszystkie aktywne reguły przeszły pomyślnie i nie wystąpiła żadna flaga blokująca.
- `FAIL` — co najmniej jeden check zakończył się statusem `FAIL`.
- `REVIEW` — brak checków `FAIL`, ale co najmniej jeden check ma status `REVIEW` **lub** aktywna jest co najmniej jedna flaga blokująca.
- `NOT_APPLICABLE` — domena pliku (`FactSet.domain`) nie zgadza się z domeną profilu lub zasób nie podlega walidacji tym profilem.
- `NO_PROFILE` — nie znaleziono wskazanego profilu lub nie przekazano profilu do walidacji.
- `ERROR` — błąd wykonania uniemożliwiający rzetelną ocenę (np. krytyczny błąd ekstrakcji pliku, niepoprawny schemat YAML profilu).

#### `flags` (`list[str]`, osobno od `verdict`)
Zbiór unikalnych, posortowanych deterministycznie tagów metadanych/ostrzeżeń systemowych:
- `PROFILE_STALE` — niezgodność źródła specyfikacji w runtime (`runtime_spec_context` zawiera `observed_url` lub `observed_file_hashes` różne od `profile.source`). Nie jest to ostrzeżenie czasowe.
- `PROFILE_EXPIRED` — przekroczona data ważności przeglądu (`reviewed_on + valid_months < evaluation_date`).
- `PROFILE_CONFLICT` — więcej niż jeden wariant w `variants` pasuje jednocześnie do danych wejściowych.
- `ORDER_DIMENSIONS_UNPARSEABLE` — `order_context` przekazał `dimensions_unparseable: true`.
- `SPEC_HASH_UNVERIFIED` — profil definiuje `source.url` lub `source.files`, a wywołujący nie przekazał `runtime_spec_context` (flaga czysto informacyjna, nie blokuje `PASS`).

#### `profile_id` oraz `profile_sha256`
- `profile_id` (`str | None`): identyfikator użytego profilu (`null` wyłącznie dla `NO_PROFILE` gdy brak ID).
- `profile_sha256` (`str | None`): skrót SHA-256 (64 znaki hex) surowej zawartości użytego pliku YAML profilu (`null` gdy profil nie został załadowany).

#### `checks` (`list[CheckResult]`)
Każdy element listy musi zawierać:
- `rule_id` (`str`): klucz ewaluowanej reguły (np. `"video.fps"`).
- `status`: dokładnie jedna wartość z `PASS | FAIL | REVIEW | INFO | NOT_SPECIFIED`.
- `strength`: `"required" | "review" | "info"`.
- `source`: dokładnie jedna wartość z `"spec" | "order" | "measurement_margin"`:
  - `"spec"` — próg pochodzi bezpośrednio z profilu YAML,
  - `"order"` — próg pochodzi z parametrów zlecenia (`from_order: true`),
  - `"measurement_margin"` — wynik wynika z zastosowania marginesu tolerancji pomiarowej.
- `measured`: wartość odczytana z `FactSet.facts` (`null`, jeśli brak faktu).
- `required`: kanoniczna reprezentacja wymogu (np. `"1080x1920"`, `{ "min": -24.0, "max": -22.0 }`, `["h264"]`).
- `message` (`str`): zwięzły, techniczny opis wyniku **bez ścieżek i nazw plików**.

### 3.3. Zasady agregacji `Verdict`

1. **Stany nadrzędne wejścia/wykonania:**
   - Brak profilu -> `NO_PROFILE`.
   - Niezgodność domeny -> `NOT_APPLICABLE`.
   - Uszkodzony profil / krytyczny błąd ekstraktora uniemożliwiający ewaluację -> `ERROR` (chyba że konkretny brak faktu jest obsłużony przez regułę z `on_missing: "fail"` -> `FAIL`).
2. **Hierarchia statusów `checks`:**
   - Priorytet: **`FAIL` > `REVIEW` > `PASS`**.
   - Statusy **`INFO`** oraz **`NOT_SPECIFIED`** **nigdy nie zmieniają** zagregowanego werdyktu (jeśli wszystkie pozostałe checki są `PASS` lub występują wyłącznie `INFO`/`NOT_SPECIFIED`, bazowy werdykt z checków to `PASS`).
   - Check dla reguły o `strength: "info"` zawsze emituje `status: "INFO"`, niezależnie od tego, czy wartość zmierzona mieści się w zakresie.
   - Check dla reguły o `strength: "review"` przy niespełnieniu warunku emituje maksymalnie `status: "REVIEW"` (nigdy `FAIL`).
3. **Wpływ flag na werdykt:**
   - **Flagi blokujące:** `PROFILE_STALE`, `PROFILE_EXPIRED`, `PROFILE_CONFLICT`, `ORDER_DIMENSIONS_UNPARSEABLE`.
     - **Nigdy nie obniżają `FAIL`** (jeśli z checków wynika `FAIL`, końcowy werdykt pozostaje `FAIL`).
     - **Podnoszą `PASS` do `REVIEW`** (jeśli z checków wynika `PASS`, obecność którejkolwiek flagi blokującej zmienia końcowy `verdict` na `REVIEW`; w przypadku `PROFILE_CONFLICT` gdy nie da się jednoznacznie wybrać wariantu reguł, ewaluacja nie może zakończyć się `PASS` — minimalny werdykt to `REVIEW`, o ile bazowe/bezsporne checki nie dały `FAIL` lub `ERROR`).
   - Flaga `SPEC_HASH_UNVERIFIED` jest raportowana w `flags` informacyjnie/audytowo i sama w sobie nie należy do czterech flag blokujących powyżej (chyba że tryb ścisły audytu zostanie jawnie zażądany poza standardową agregacją).
