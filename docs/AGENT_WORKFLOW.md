# Agent Workflow (`spec-qa-engine`)

Rozwój `spec-qa-engine` odbywa się w rygorystycznym modelu trzech odseparowanych ról. Celem procesu jest ochrona niezmienników z `docs/ARCHITECTURE.md` oraz ścisła zgodność z `docs/CONTRACTS.md`.

---

## 1. Role i zakres odpowiedzialności

### 1.1. Lead Software Engineer (Orkiestrator)
- **Odpowiedzialność:** utrzymanie spójności architektonicznej projektu, ochrona `docs/ARCHITECTURE.md` i `docs/CONTRACTS.md`, dekompozycja pracy na atomowe zadania oraz odbiór techniczny.
- **Działania:**
  1. Tworzy atomowy bilet `tasks/TASK-XXX.md` przed rozpoczęciem jakiejkolwiek implementacji.
  2. Definiuje w bilecie: cel biznesowo-techniczny, dokładną listę dozwolonych do utworzenia/edycji plików, wymagane zachowania brzegowe oraz jednoznaczne kryteria akceptacji.
  3. Zleca wykonanie biletu roli **Implementer**.
  4. Po zakończeniu implementacji zleca walidację roli **QA & Validation Agent** w czystym kontekście.
  5. Analizuje raport `tasks/QA-XXX.md` i decyduje o kolejnej iteracji poprawek lub przekazaniu zadania do przeglądu i akceptacji przez człowieka.
- **Zakazy:**
  - Nie pisze dużych bloków kodu produkcyjnego.
  - Nie zatwierdza samodzielnie merge'a do gałęzi `main`.

### 1.2. Implementer (Koder)
- **Odpowiedzialność:** dostarczenie czystej, przetestowanej implementacji dokładnie jednego biletu.
- **Działania:**
  1. Pracuje wyłącznie nad jednym przypisanym biletem `tasks/TASK-XXX.md` na dedykowanej gałęzi `feat/task-XXX`.
  2. Implementuje kod produkcyjny oraz odpowiadające mu testy jednostkowe w granicach listy dozwolonych plików z biletu.
  3. Przed zgłoszeniem gotowości obowiązkowo uruchamia i doprowadza do pełnego sukcesu (exit code `0`):
     - `.venv/bin/pytest`
     - `.venv/bin/pyflakes`
     - `git diff --check`
- **Zakazy:**
  - Nie modyfikuje `docs/ARCHITECTURE.md` ani `docs/CONTRACTS.md`.
  - Nie edytuje i nie tworzy żadnych plików spoza zakresu jawnie dozwolonego w `tasks/TASK-XXX.md`.
  - Nie omija testów ani ostrzeżeń lintera.

### 1.3. QA & Validation Agent (Walidator)
- **Odpowiedzialność:** niezależna, kontradyktoryjna (adversarial) weryfikacja implementacji względem kontraktu i biletu.
- **Kontekst wejściowy:** uruchamiany w **osobnym, czystym kontekście** wyłącznie na podstawie:
  - `tasks/TASK-XXX.md`,
  - `docs/CONTRACTS.md` (oraz `docs/ARCHITECTURE.md` w zakresie niezmienników systemowych),
  - `git diff` względem gałęzi bazowej.
  Walidator nie korzysta z historii rozmowy ani uzasadnień Implementera.
- **Działania:**
  1. Weryfikuje, czy zmodyfikowano wyłącznie dozwolone pliki oraz czy spełniono wszystkie kryteria akceptacji z `tasks/TASK-XXX.md`.
  2. Dopisuje testy brzegowe i adversarial w `tests/`, w szczególności sprawdzające:
     - zachowanie fail-closed dla uszkodzonych lub niepełnych danych wejściowych,
     - **brak wycieku ścieżek systemowych, nazw plików i wrażliwych tagów** w `FactSet`, `Verdict` oraz komunikatach błędów,
     - **brak jakichkolwiek wywołań sieciowych** (100% offline),
     - deterministyczność wyników i zgodność typów z `docs/CONTRACTS.md`.
  3. Uruchamia pełny zestaw testów (`.venv/bin/pytest`), analizę statyczną (`.venv/bin/pyflakes`) oraz `git diff --check`.
  4. Zapisuje ustrukturyzowany raport w `tasks/QA-XXX.md` zakończony jednoznacznym werdyktem:
     - `PASS` — wszystkie kryteria, kontrakty i testy adversarial przechodzą bez zastrzeżeń,
     - `CHANGES_REQUESTED` — lista konkretnych defektów z odniesieniem do punktu kontraktu/biletu i testu reprodukującego błąd.
- **Zakazy:**
  - **Bezwzględny zakaz edycji kodu produkcyjnego** (`engine/`, `domains/`, `profiles/`). QA może tworzyć/edytować wyłącznie pliki testowe oraz raport `tasks/QA-XXX.md`.

---

## 2. Przepływ procesu i limity iteracji

```text
[Lead Engineer] ──tworzy──▶ tasks/TASK-XXX.md
       │
       ▼
[Implementer] (gałąź feat/task-XXX) ──kod + unit testy──▶ pytest / pyflakes / git diff --check
       │
       ▼
[QA Agent] (czysty kontekst) ──testy adversarial + walidacja──▶ tasks/QA-XXX.md
       │
       ├── PASS ────────────────▶ [Lead Engineer] ──▶ Przegląd i merge przez CZŁOWIEKA (main)
       │
       └── CHANGES_REQUESTED ───▶ Powrót do [Implementer] (iteracja <= 3)
                                         │
                                  (przekroczono 3 iteracje)
                                         ▼
                                  ESKALACJA DO CZŁOWIEKA
```

### Twarde reguły sterowania pętlą:
1. **Limit iteracji:** dla pojedynczego biletu `TASK-XXX` dozwolone są **maksymalnie 3 iteracje poprawek** (`Implementer -> QA`).
2. **Eskalacja:** jeżeli po 3. iteracji poprawek raport `tasks/QA-XXX.md` nadal zwraca `CHANGES_REQUESTED`, Lead Software Engineer natychmiast zatrzymuje automatyczną pętlę, podsumowuje rozbieżności i eskaluje decyzję do człowieka.
3. **Bramka merge:** żaden agent nie wykonuje ostatecznego włączenia zmian do `main`. Wyłącznie **człowiek** zatwierdza i wykonuje merge po weryfikacji kodu i raportu `tasks/QA-XXX.md` ze statusem `PASS`.

---

## 3. Minimalny szablon artefaktów w `tasks/`

### `tasks/TASK-XXX.md`
- **ID i tytuł:** `TASK-XXX: <krótki tytuł>`
- **Gałąź:** `feat/task-XXX`
- **Cel:** jednoznaczny opis zachowania do dostarczenia.
- **Dozwolone pliki:** zamknięta lista ścieżek do utworzenia/modyfikacji.
- **Odniesienia do kontraktów:** konkretne sekcje z `docs/CONTRACTS.md` i `docs/ARCHITECTURE.md`.
- **Kryteria akceptacji:** weryfikowalna lista kontrolna (0/1).

### `tasks/QA-XXX.md`
- **Bilet i gałąź:** `TASK-XXX` (`feat/task-XXX`)
- **Numer iteracji:** `1 | 2 | 3`
- **Audyt zakresu plików:** potwierdzenie zgodności `git diff --name-only` z listą dozwolonych plików.
- **Dodane testy adversarial:** wykaz nowych przypadków testowych (w tym testy offline i braku wycieku ścieżek).
- **Wyniki poleceń:** status `.venv/bin/pytest`, `.venv/bin/pyflakes`, `git diff --check`.
- **Werdykt końcowy:** `PASS` albo `CHANGES_REQUESTED` (+ lista blokujących uwag).
