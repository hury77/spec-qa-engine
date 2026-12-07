# TASK-002: Ewaluator reguł i resolver wariantów (`engine/evaluator.py`)

- **Gałąź robocza:** `feat/task-002`
- **Rola wykonawcza:** Implementer (Koder)

---

## 1. Cel i zakres

Dostarczenie deterministycznego, działającego w 100% offline modułu ewaluacji reguł profilu oraz rozwiązywania warunkowych wariantów (`engine/evaluator.py`) na bazie modeli kontraktowych z `engine/schema.py`.

### 1.1. `engine/evaluator.py`
Zaimplementować kod kompatybilny z **Python 3.9+** (`from __future__ import annotations`), bez żadnych wywołań I/O, sieciowych ani zewnętrznych procesów (`ffprobe`/`ffmpeg`), oraz bez wycieku ścieżek systemowych czy nazw plików w komunikatach `CheckResult.message`.

- **Struktura wynikowa:**
  - `EvaluationResult` (zamrożony `@dataclass(frozen=True)`):
    - `checks: List[CheckResult]` (posortowane deterministycznie po `rule_id`),
    - `flags: List[Flag]` (zdeduplikowane i posortowane leksykograficznie po `flag.value`).

- **Resolver wariantów (`resolve_rules`):**
  - Sygnatura: `resolve_rules(profile: Profile, fact_set: FactSet, order_context: Optional[OrderContext] = None) -> Tuple[Dict[str, RuleSpec], List[Flag]]`
  - Dopasowanie `variant.when`:
    - Dla każdego klucza w `when` wartość wejściowa pochodzi z `fact_set.facts` (z fallbackiem do `order_context.values`, jeśli klucz nie występuje w `fact_set.facts` lub ma wartość `None`, a `order_context` został przekazany).
    - Wszystkie klucze `when` muszą być spełnione (logiczne AND).
    - Wartość w `when` może być skalarem (`ScalarValue`) lub listą skalarów (`List[ScalarValue]` — spełnione, gdy wartość wejściowa pasuje do co najmniej jednego elementu listy).
    - Porównanie wartości używa tej samej deterministycznej semantyki porównań (brak utożsamiania `bool` z `int`/`float`, kanoniczne porównywanie ułamków FPS i par rozdzielczości `WxH`).
  - Rozwiązanie dopasowań:
    - `0` dopasowanych wariantów -> zwraca kopię `profile.rules` i brak flag.
    - `1` dopasowany wariant -> zwraca kopię `profile.rules`, w której każdy klucz z `variant.rules` **wymienia cały obiekt `RuleSpec`** (brak deep-merge; pola bazowe takie jak `tol`, `tol_frames`, `measurement_margin`, `strength`, `on_missing` nie są dziedziczone z reguły bazowej; klucze nieistniejące w bazie są dodawane).
    - `>1` dopasowanych wariantów -> nie wykonuje łączenia wariantów (fail-closed), zwraca bazowe `profile.rules` wraz z flagą `Flag.PROFILE_CONFLICT`.

- **Ewaluator reguł (`evaluate_profile`):**
  - Sygnatura: `evaluate_profile(profile: Profile, fact_set: FactSet, order_context: Optional[OrderContext] = None) -> EvaluationResult`
  - Wywołuje `resolve_rules(profile, fact_set, order_context)` i ewaluuje wynikowy słownik reguł w deterministycznej kolejności posortowanej po `rule_id`.
  - **Obsługa `from_order: true` i `OrderContext`:**
    - Jeśli `order_context` ma `dimensions_unparseable=True`:
      - dodaje flagę `Flag.ORDER_DIMENSIONS_UNPARSEABLE`,
      - każda reguła z `from_order=True` dostaje `source=CheckSource.ORDER`, `required=None` oraz `status=CheckStatus.INFO` (gdy `strength == INFO`) albo `CheckStatus.REVIEW` (w przeciwnym razie), bez zgadywania wartości.
    - Jeśli `dimensions_unparseable=False` (lub `order_context is None`) i brakuje `rule_id` w `order_context.values`:
      - check dostaje `status=CheckStatus.NOT_SPECIFIED`, `source=CheckSource.ORDER`, `required=None` (niezależnie od `on_missing`, zgodnie z `docs/CONTRACTS.md` §1.2).
    - Jeśli `order_context.values` zawiera wartość dla `rule_id`:
      - jest ona używana jako wymagana wartość docelowa (`source=CheckSource.ORDER`), z zastosowaniem ewentualnych modyfikatorów reguły (`tol`, `tol_frames`, `measurement_margin`).
  - **Obsługa brakujących faktów (`on_missing`):**
    - Gdy `fact_set.facts` nie zawiera `rule_id` lub ma wartość `None` (i reguła nie zakończyła się wcześniej na `NOT_SPECIFIED` ani `ORDER_DIMENSIONS_UNPARSEABLE`):
      - dla `strength == RuleStrength.INFO` -> `status=CheckStatus.INFO`,
      - dla `strength == RuleStrength.REQUIRED` i `on_missing == OnMissing.FAIL` -> `status=CheckStatus.FAIL`,
      - w pozostałych przypadkach (`on_missing == OnMissing.REVIEW` lub `strength == RuleStrength.REVIEW`) -> `status=CheckStatus.REVIEW`.
  - **Obsługa wszystkich operatorów z `docs/CONTRACTS.md` §1.2:**
    - `equals`, `allowed`, `min`, `max`, `target` + `tol`,
    - `tol_frames`: przeliczana bez błędów zmiennoprzecinkowych przez `fractions.Fraction` względem `fact_set.facts.get("video.fps")` jako `Fraction(tol_frames) / fps_fraction`. Jeśli `tol_frames` jest ustawione, a `"video.fps"` brakuje, jest nieparsowalne lub `<= 0`, nie wolno użyć niedokładnego fallbacku — reguła działa fail-closed (np. `REVIEW` lub `FAIL` zgodnie z `strength`/`on_missing`). Gdy podano jednocześnie `tol` i `tol_frames`, tolerancja całkowita wynosi `Fraction(str(tol)) + Fraction(tol_frames) / fps_fraction`.
    - `measurement_margin` (`> 0.0`): definiuje dodatkowy pas niepewności pomiaru poza twardym limitem ze specki/zlecenia (dla porównań liczbowych `min`, `max`, `target`+`tol` oraz liczbowego `equals` z `tol`/`tol_frames`). Jeśli wartość zmierzona narusza twardy limit, ale mieści się w granicach rozszerzonych o `measurement_margin` (`abs(violation) <= measurement_margin`), check (gdy `strength != RuleStrength.INFO`) otrzymuje `status=CheckStatus.REVIEW` i `source=CheckSource.MEASUREMENT_MARGIN`. Gdy `measurement_margin == 0.0`, pas niepewności jest wyłączony.
    - `strength`:
      - `RuleStrength.INFO` -> zawsze `status=CheckStatus.INFO` (nawet przy naruszeniu limitu lub braku faktu; wyjątek: brak wartości w `order_context` dla `from_order=True` przy `dimensions_unparseable=False` daje `NOT_SPECIFIED`),
      - `RuleStrength.REVIEW` -> przy naruszeniu lub braku faktu maksymalnie `CheckStatus.REVIEW` (nigdy `FAIL`),
      - `RuleStrength.REQUIRED` -> przy naruszeniu poza `measurement_margin` daje `CheckStatus.FAIL`.
  - **Deterministyczne porównywanie wartości (bez błędów float):**
    - **Rozróżnienie `bool` vs liczby:** `True` nie jest równe `1`/`1.0`, a `False` nie jest równe `0`/`0.0`.
    - **Ułamki FPS:** wartości FPS (np. `"25/1"`, `"25"`, `25`, `25.0`, `"30000/1001"`) są parsowane do `fractions.Fraction` (przez `str(...)` dla `float`, z odrzuceniem niefinitycznych wartości, dzielenia przez `0` oraz wartości niedodatnich). `"25/1" == "25" == 25 == 25.0`, natomiast `"30000/1001" != "30/1"`.
    - **Pary rozdzielczości (`WxH`):** np. `"1920x1080"` i `"1920X1080"` są parsowane jako para dodatnich liczb całkowitych `(1920, 1080)` (z pominięciem białych znaków wokół, bez zezwalania na formaty `0x1080`, `-10x20`, `1920x`).
    - **Arytmetyka dokładna (`fractions.Fraction`):** porównania liczbowe w `min`, `max`, `target ± tol`, `tol_frames` i `measurement_margin` wykonywane są w `Fraction` (konwersja `Fraction(str(x))` dla `float` oraz `Fraction(x)` dla `int`), aby uniknąć błędów reprezentacji binarnej (np. `0.3 ± 0.1` vs `0.2`/`0.4`).
    - **Niezgodność typów:** jeśli reguła wymaga porównania liczbowego (`min`, `max`, `target`), a zmierzony fakt ma typ nieliczbowy (np. `str`, `bool`), ewaluator **nie rzuca** nieobsłużonego `TypeError`/`ValueError`, tylko zwraca czytelny check porażki (`FAIL` dla `REQUIRED`, `REVIEW` dla `REVIEW`, `INFO` dla `INFO`).

### 1.2. `engine/__init__.py`
Eksport publicznych symboli modułu ewaluatora (`EvaluationResult`, `evaluate_profile`, `resolve_rules`) obok istniejących eksportów z `TASK-001`.

---

## 2. Zamknięta lista dozwolonych plików

Implementer może tworzyć i modyfikować **wyłącznie** następujące pliki:
- `engine/__init__.py`
- `engine/evaluator.py`
- `tests/test_evaluator.py`

Zakaz edycji `engine/schema.py`, `engine/registry.py`, dokumentacji (`docs/`), innych pakietów (`domains/`, `profiles/`) oraz wykonywania commitów na `main`.

---

## 3. Odniesienia do kontraktów i architektury

- `docs/CONTRACTS.md`:
  - Sekcja 1.2 (`rules`, operatory, `tol_frames`, `measurement_margin`, `from_order`, `strength`, `on_missing`).
  - Sekcja 1.3 (`variants`, wyłączność dopasowania, `PROFILE_CONFLICT`, wymiana całego klucza bez deep-merge).
  - Sekcja 2.1–2.2 (`FactSet.facts`, formaty wartości FPS/rozdzielczości).
  - Sekcja 3.2–3.3 (`CheckResult`, `CheckStatus`, `CheckSource`, `Flag`, zasady statusów).
- `docs/ARCHITECTURE.md`:
  - Sekcja 2.1, 2.4 (`engine/` bez I/O, bez zależności od `domains/`).
  - Sekcja 3 (100% offline, deterministyczność, fail-closed, brak wycieku ścieżek, Python 3.9+).

---

## 4. Kryteria akceptacji i przypadki brzegowe do przetestowania (`tests/test_evaluator.py`)

1. **Warianty (`variants`):**
   - `0` dopasowań -> stosowane bazowe `profile.rules`, brak flagi `PROFILE_CONFLICT`.
   - `1` dopasowanie -> całkowita wymiana obiektu `RuleSpec` pod nadpisywanym kluczem (**brak deep-merge**: np. baza ma `tol: 0.5, strength: "review"`, wariant ustawia wyłącznie `equals: 25` -> wynikowa reguła ma `tol=None` i domyślne `strength="required"`).
   - `2+` dopasowania -> zwracana flaga `PROFILE_CONFLICT`, reguły nie są łączone.
   - Dopasowanie `when` zarówno po kluczach z `FactSet.facts`, jak i po `OrderContext.values`, obsługa wartości listowych w `when` oraz reguły nie-równościowe dla `bool` vs `int`.
2. **Operatory i dokładność arytmetyczna (`fractions.Fraction`):**
   - `equals`, `allowed`, `min`, `max`, `target` + `tol` — testy graniczne dokładnie na progu i tuż poza progiem.
   - Brak błędów float (np. `target=0.3, tol=0.1` dla `measured=0.2` i `0.4` -> `PASS`; `video.duration_s=15.04` przy `video.fps="25/1"` i `tol_frames=1` -> `PASS`, a `15.0401` -> `FAIL`).
   - `tol_frames` dla klatkażu nietotalnego `"30000/1001"` oraz zachowanie fail-closed przy braku `"video.fps"`, `video.fps="0/1"` lub śmieciowym `"bad_fps"`.
3. **Margines pomiaru (`measurement_margin`):**
   - Naruszenie limitu w granicach `measurement_margin > 0.0` (w tym dokładnie na granicy) -> `status=REVIEW`, `source="measurement_margin"`.
   - Naruszenie poza `measurement_margin` -> `status=FAIL`, `source="spec"` (lub `"order"` dla `from_order`).
   - `measurement_margin=0.0` -> wyłączony (nawet minimalne przekroczenie daje `FAIL`).
4. **Kontekst zlecenia (`from_order` i `OrderContext`):**
   - Wartość obecna w `order_context.values` -> ewaluacja względem tej wartości z `source="order"` (także z `tol` / `tol_frames` / `measurement_margin`).
   - Brak wartości w `order_context.values` przy `dimensions_unparseable=False` -> `status=NOT_SPECIFIED`, `source="order"`.
   - `dimensions_unparseable=True` -> flaga `ORDER_DIMENSIONS_UNPARSEABLE` + `status=REVIEW` (`source="order"`) dla reguł `from_order=True` (lub `INFO`, jeśli `strength="info"`).
5. **Siła reguły (`strength`), braki faktów (`on_missing`) i porównania specjalne:**
   - `strength="info"` -> zawsze `INFO` (zarówno przy przejściu, jak i naruszeniu czy braku faktu).
   - `strength="review"` -> przy naruszeniu lub braku faktu maksymalnie `REVIEW` (nigdy `FAIL`).
   - `on_missing="fail"` vs `on_missing="review"` dla `strength="required"`.
   - `bool` vs `int` (`RuleSpec(equals=1)` vs `facts={"x": True}` -> `FAIL`; `RuleSpec(equals=True)` vs `facts={"x": 1}` -> `FAIL`).
   - Kanoniczne porównywanie FPS (`"25/1" == "25" == 25 == 25.0`, `"30000/1001" != "30/1"`) i rozdzielczości (`"1080x1920" == "1080X1920"`, `"1080x1920" != "1920x1080"`).
   - Niezgodny typ zmierzonej wartości (np. `"abc"` dla reguły `min`/`max`) -> `FAIL` / `REVIEW` bez crasha.
6. **Deterministyczność, izolacja i czystość komunikatów:**
   - Kolejność `checks` niezależna od kolejności kluczy w słownikach wejściowych.
   - Zero wywołań sieciowych i brak wycieku ścieżek w `CheckResult.message`.

---

## 5. Komendy weryfikacyjne

Wszystkie komendy muszą zakończyć się kodem wyjścia `0`:
```bash
.venv/bin/pytest
.venv/bin/pyflakes engine tests
git diff --check
```
