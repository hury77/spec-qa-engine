# AGENTS (`spec-qa-engine`)

Punkt wejścia dla wszystkich agentów pracujących w tym repozytorium.

## Dokumenty nadrzędne
1. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — warstwy (`engine/`, `domains/`, `profiles/`), kierunki zależności i twarde niezmienniki.
2. [docs/CONTRACTS.md](docs/CONTRACTS.md) — ścisłe kontrakty `Profile`, `FactSet`, `Verdict` i zasady agregacji.
3. [docs/AGENT_WORKFLOW.md](docs/AGENT_WORKFLOW.md) — role (`Lead Software Engineer`, `Implementer`, `QA & Validation Agent`), izolacja zadań i limity iteracji.

## Twarde komendy środowiska
Wszystkie operacje wykonuj wyłącznie przez lokalne `.venv`:
- `.venv/bin/python`
- `.venv/bin/pytest`
- `.venv/bin/pyflakes`
- `ffmpeg` i `ffprobe` są dostępne bezpośrednio w `.venv/bin/` (lokalne binaria, bez wywołań sieciowych).

## Niezmienniki
- **100% offline:** zero zapytań sieciowych w kodzie i testach.
- **Python 3.9+:** zachowuj kompatybilność składni i typowania z Python 3.9.
- **Zero wycieku danych:** brak ścieżek systemowych, nazw plików i wrażliwych tagów w `FactSet`, `Verdict` oraz komunikatach błędów.
- **Bezpieczeństwo gałęzi:** brak commitów na `main` bez wyraźnej zgody człowieka.
