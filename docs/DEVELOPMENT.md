# Development

## Running locally

You need [uv](https://docs.astral.sh/uv/). It installs the Python version pinned in `.python-version` (3.14).

```bash
uv sync --locked              # create .venv from uv.lock
uv run pytest -q              # run the tests
```

Start the service. Without a database it keeps state in memory, and without a model key it uses a fake model that echoes the message:

```bash
uv run uvicorn vagent.main:create_app --factory --port 8000 2>&1 | jq .   # JSON logs on stderr
curl localhost:8000/health/ready
```

Talk to it the way the widget does:

```bash
TOKEN=$(curl -s localhost:8000/api/v1/widget/bootstrap -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume"}' | jq -r .token)
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"message": "عندكم عود؟"}' | jq .
# continue the same conversation with the session_id from the reply:
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"session_id": "<session_id>", "message": "والمسك؟"}' | jq .
```

To see the widget on a small shop, turn on a model with tools (`VAGENT_MODEL__TOOLS=true`):

```bash
VAGENT_HTTP__CORS_ORIGINS='["http://localhost:8080"]' uv run uvicorn vagent.main:create_app --factory --port 8000
python -m http.server 8080   # then open http://localhost:8080/web/test-host/?api=http://localhost:8000
```

`clients/chat/` holds a minimal chat page for manual testing (`python -m http.server 8080 -d clients/chat`).

**With PostgreSQL**, set `VAGENT_DATABASE__URL`. Migrate as the owner role first, then start the service as `vagent`. The setup and roles are in `deploy/postgres-setup.sql`.

```bash
VAGENT_DATABASE__URL='postgresql+psycopg://vagent_migrate@/vagent?host=/run/postgresql' uv run alembic upgrade head
```

**Embedding the widget on a site** takes one module script and a small page API that the host implements. See [HOST-CONTRACT.md](HOST-CONTRACT.md).

**Evaluations:**

```bash
PROMPTFOO_PYTHON=.venv/bin/python npx promptfoo@0.123.1 eval -c evals/promptfooconfig.yaml   # golden text cases (Node 22+)
uv run python evals/retrieval/run.py --set evals/retrieval/dev.jsonl --products products-lexical --policies policies-lexical --out run.jsonl
uv run python -m evals.retrieval.score --set evals/retrieval/dev.jsonl --run run.jsonl
uv run python scripts/resource_snapshot.py                                                  # startup time, memory, CPU
```

## Quality gate

Every commit has to pass the same gate, locally and in CI:

| Check | Command |
| --- | --- |
| Lint | `uv run ruff check .` |
| Format | `uv run ruff format --check .` |
| Types | `uv run mypy` (strict, over `src`, `tests`, `scripts`, `evals`, `migrations`) |
| Tests | `uv run pytest -q` (tests that need PostgreSQL, Chrome or a hosted store are skipped without it) |
| Lockfile | `uv lock --check` |

- **PostgreSQL tests** run against PostgreSQL 18 when `VAGENT_TEST_DATABASE_URL` is set. Each run creates its own database with the same roles as a server.
- **Browser end-to-end tests** (`tests/test_browser_e2e.py`) drive the real widget on the test host in headless Google Chrome: text turns, cards, page actions, cart confirm, phone and desktop layouts.
- **Architecture tests** check that domain and application never import adapters, settings or HTTP libraries.
- **Model contract tests** run the same promises over every model adapter.
- **Evaluations** live outside the unit tests:
  - golden text and tool cases (Promptfoo);
  - retrieval sets with a scorer;
  - voice clips measured for word error, entity and number accuracy, and latency per stage;
  - a frozen 30-task suite on a real shop.

  The rubric and the rules are in [EVALUATION.md](EVALUATION.md).

## Repository structure

```text
voice-agent-v2/
├── src/vagent/
│   ├── domain/                 # sites, profiles, value objects (no I/O)
│   ├── application/            # use cases: turns, voice and cascade sessions, cart, memory
│   │   ├── tools/              # tool specs, ToolRunner, shop/docs/memory tools
│   │   ├── retrieval/          # lexical, dense, fusion, profiles
│   │   └── services/           # catalog and docs services
│   ├── adapters/
│   │   ├── inbound/http/       # FastAPI routes: widget, turns, voice, LiveKit, webhooks, health
│   │   └── outbound/           # llm, voice (Gemini Live), speech (STT/TTS), commerce, postgres, docs, embeddings, OTLP
│   ├── config/                 # typed settings (VAGENT_*)
│   ├── observability/          # logging, turn ledger, tracing
│   ├── prompts/                # versioned system prompts: text, voice, help site, summaries
│   ├── fixtures/               # demo shops used by tests and evals
│   └── main.py                 # composition root: picks the adapters
├── web/
│   ├── widget/                 # the embeddable widget (JS module, CSS, voice worklet)
│   ├── test-host/              # a small shop page for local testing
│   └── docs-site/              # an Arabic/English help website (second site profile)
├── clients/                    # minimal chat page; WooCommerce companion plugin
├── migrations/                 # Alembic migrations (PostgreSQL)
├── deploy/                     # systemd units, install and release scripts, settings template
├── evals/                      # text, tools, retrieval, voice and end-to-end evaluation
├── benchmarks/                 # resource and turn ledgers
├── scripts/                    # fixture builder, load smoke, resource snapshot
├── tests/                      # unit, contract, PostgreSQL and browser tests
├── docs/                       # brief, architecture, authority, privacy, decisions, phases
└── Dockerfile
```
