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

Tests that need PostgreSQL 18 run when `VAGENT_TEST_DATABASE_URL` points at a superuser
connection (e.g. `postgresql+psycopg://postgres@/postgres?host=/run/postgresql`); each run
creates and drops its own database, set up like a server's (`deploy/postgres-setup.sql`,
roles `vagent_migrate` and `vagent`, created if missing). Without it they are skipped.

Without `VAGENT_DATABASE__URL` the service keeps state in process memory (development only).
With it, migrate first as the owner role, then start the service as `vagent`:

```bash
VAGENT_DATABASE__URL='postgresql+psycopg://vagent_migrate@/vagent?host=/run/postgresql' uv run alembic upgrade head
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
# a visitor token for one site, as the widget gets on page load:
TOKEN=$(curl -s localhost:8000/api/v1/widget/bootstrap -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume"}' | jq -r .token)
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"message": "عندكم عود؟"}' | jq .
# continue the same conversation with the session_id from the reply:
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"session_id": "<session_id>", "message": "والمسك؟"}' | jq .
```

A minimal chat page for manual testing lives in `clients/chat/` (separate from the backend; the server holds the conversation; the page sends the session id and the new message):

```bash
VAGENT_HTTP__CORS_ORIGINS='["http://localhost:8080"]' uv run uvicorn vagent.main:create_app --factory --port 8000
python -m http.server 8080 -d clients/chat   # then open http://localhost:8080
```

### Tools and the widget
With a model that can call tools (`VAGENT_MODEL__TOOLS=true`), turns on the demo electronics shop use its catalog, policies and cart. The service serves the embeddable widget at `/widget/`; the test host page shows it on a small shop over the catalog fixture:

```bash
VAGENT_HTTP__CORS_ORIGINS='["http://localhost:8080"]' uv run uvicorn vagent.main:create_app --factory --port 8000
python -m http.server 8080   # then open http://localhost:8080/web/test-host/?api=http://localhost:8000
```

A site embeds the widget with one module script and implements a small page API (`docs/HOST-CONTRACT.md`). Browser flows run with `uv run pytest tests/test_browser_e2e.py` and need an installed Google Chrome.

## Run on a server
`deploy/` holds a generic release: a systemd unit template (`vagent.service`, non-root, sandboxed, writes only to its state folder), a daily timer that deletes turn records past the retention period (`vagent-prune.timer`, `VAGENT_OBSERVABILITY__RETENTION_DAYS`, default 30), the settings it needs (`vagent.env.example`, names only), `install.sh` and `release.sh`. A release is one commit, exported into its own folder:

```bash
git archive <commit> | tar -x -C /opt/vagent/releases/<commit>
deploy/release.sh /opt/vagent/releases/<commit>     # install, switch, restart, wait for ready; else roll back
```

`release.sh` installs the release (`install.sh`: `uv sync --frozen --no-dev`, uv-managed Python), installs the units, points `current` at it, restarts the service and waits for `/health/ready` (503 names what is still loading). A start that crashes is a failed release at once: `current` goes back to the previous release. `--drill-fail` makes the start fail on purpose, to time a rollback.

Run one worker (`WEB_CONCURRENCY=1`): sessions and carts live in process memory. uvicorn takes its address from `UVICORN_HOST` and `UVICORN_PORT`. Turns are limited per client IP, per site and per day (`VAGENT_LIMITS__*`; over a limit: 429 with `Retry-After`, and the widget says so); behind a proxy, the client IP comes from its header only when the request arrives from one of `VAGENT_HTTP__TRUSTED_PROXIES`. `VAGENT_HTTP__SITE_DIR` serves a static host page (such as a demo store) at `/` on the same origin as the API and widget. The `Dockerfile` builds the same service as a container image.

## Evaluation
The golden cases in `evals/text/` run through the service with the configured model ([Promptfoo](https://www.promptfoo.dev/), Node 22+):

```bash
PROMPTFOO_PYTHON=.venv/bin/python npx promptfoo@0.123.1 eval -c evals/promptfooconfig.yaml
```

The tool cases (`evals/tools/`) run with `evals/promptfooconfig_tools.yaml` and the model's tools on; `evals/tools/summarize.py` prints the metric matrix. See `docs/EVALUATION.md` for the rubric and the rules.

Retrieval runs a profile over the retrieval sets and scores the run: `uv run python evals/retrieval/run.py --set evals/retrieval/dev.jsonl --products products-lexical --policies policies-lexical --out run.jsonl`, then `uv run python -m evals.retrieval.score --set evals/retrieval/dev.jsonl --run run.jsonl`. Profiles live in `src/vagent/retrieval.toml`; the default is lexical only (no key). See `docs/RETRIEVAL.md`.

## Docs
- `docs/00_BRIEF.md`: purpose, goals, non-goals.
- `docs/ARCHITECTURE.md`: accepted architecture principles.
- `docs/AUTHORITY.md`: what the agent may do, and who decides.
- `docs/PRIVACY.md`: what is kept about a visitor, for how long, and how it is deleted.
- `docs/HOST-CONTRACT.md`: embedding the widget in a site.
- `docs/RETRIEVAL.md`, `docs/DATA-CARD.md`: how search works, the evidence behind it, and the catalog data.
- `docs/ENVIRONMENTS.md`: lifecycle and branches.
- `docs/TCO.md`: what a turn and a deployment cost.
- `docs/DECISIONS.md`, `docs/LESSONS.md`, `docs/adr/`: decisions and lessons.
- `docs/phases/`: phase contracts.

## Branches
`main` (development, one `phase/*` branch per phase) → `staging` → tagged production releases, every few phases.
