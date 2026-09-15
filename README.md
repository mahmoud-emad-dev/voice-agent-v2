# Voice Agent V2

A real-time AI website agent with voice as a first-class channel (Saudi and Egyptian Arabic, plus English), built on Gemini Live. Commerce is the first site profile; the core is general.

## Development
Requires [uv](https://docs.astral.sh/uv/). uv installs the Python version pinned in `.python-version` (3.14).

```bash
uv sync --locked              # create .venv from uv.lock
uv run ruff check .           # lint
uv run ruff format --check .  # formatting
uv run mypy                   # strict type check
uv run pytest -q              # tests
```

## Docs
- `docs/00_BRIEF.md`: purpose, goals, non-goals.
- `docs/ARCHITECTURE.md`: accepted architecture principles.
- `docs/ENVIRONMENTS.md`: lifecycle and branches.
- `docs/DECISIONS.md`, `docs/LESSONS.md`: decision log and lessons.

## Branches
`main` (development, one `phase/*` branch per phase) → `staging` → tagged production releases, every few phases.
