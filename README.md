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

Run the service (settings come from `VAGENT_*` variables or `.env`, see `.env.example`). Logs are JSON lines on stderr; pipe them through `jq` to read them:

```bash
uv run uvicorn vagent.main:create_app --factory --port 8000 2>&1 | jq .
curl localhost:8000/health/ready
```

Measure startup time, idle memory and CPU (appends one record to `benchmarks/resources.jsonl`):

```bash
uv run python scripts/resource_snapshot.py
```

## Docs
- `docs/00_BRIEF.md`: purpose, goals, non-goals.
- `docs/ARCHITECTURE.md`: accepted architecture principles.
- `docs/ENVIRONMENTS.md`: lifecycle and branches.
- `docs/DECISIONS.md`, `docs/LESSONS.md`, `docs/adr/`: decisions and lessons.
- `docs/phases/`: phase contracts.

## Branches
`main` (development, one `phase/*` branch per phase) → `staging` → tagged production releases, every few phases.
