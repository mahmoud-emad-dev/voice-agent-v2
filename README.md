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

Talk to a real model by setting the `VAGENT_MODEL__*` variables (see `.env.example`); the default is a fake model that echoes the message:

```bash
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume", "message": "عندكم عود؟"}' | jq .
# continue the same conversation with the session_id from the reply:
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume", "session_id": "<session_id>", "message": "والمسك؟"}' | jq .
```

A minimal chat page for manual testing lives in `clients/chat/` (separate from the backend; the server holds the conversation; the page sends the session id and the new message):

```bash
VAGENT_HTTP__CORS_ORIGINS='["http://localhost:8080"]' uv run uvicorn vagent.main:create_app --factory --port 8000
python -m http.server 8080 -d clients/chat   # then open http://localhost:8080
```

## Evaluation
The golden cases in `evals/text/` run through the service with the configured model ([Promptfoo](https://www.promptfoo.dev/), Node 22+):

```bash
PROMPTFOO_PYTHON=.venv/bin/python npx promptfoo@0.123.1 eval -c evals/promptfooconfig.yaml
```

See `docs/EVALUATION.md` for the rubric and the rules.

## Docs
- `docs/00_BRIEF.md`: purpose, goals, non-goals.
- `docs/ARCHITECTURE.md`: accepted architecture principles.
- `docs/ENVIRONMENTS.md`: lifecycle and branches.
- `docs/DECISIONS.md`, `docs/LESSONS.md`, `docs/adr/`: decisions and lessons.
- `docs/phases/`: phase contracts.

## Branches
`main` (development, one `phase/*` branch per phase) → `staging` → tagged production releases, every few phases.
