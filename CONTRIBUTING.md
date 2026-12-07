# Contributing

Issues and pull requests are welcome. For anything larger than a small fix, open an issue first so the approach can be agreed before the work.

## Set up

[Development](docs/DEVELOPMENT.md) shows how to install, run and test the service. No database or model key is needed to start.

## Before a pull request

Branch from `main` and run the same checks as CI:

```bash
uv lock --check
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
```

The PostgreSQL tests run when `VAGENT_TEST_DATABASE_URL` is set, and the browser tests when Google Chrome is installed; otherwise they are skipped. CI runs both.

## What a change should look like

- One understandable change per pull request, with tests for its behaviour and its failure paths.
- Domain and application code never import adapters; a test checks this.
- A new tool or effect follows [Authority](docs/AUTHORITY.md): the model proposes, deterministic code decides.
- A change to prompts, retrieval or models comes with results on the frozen sets ([Evaluation](docs/EVALUATION.md)).
- No keys, real store addresses or visitor data in code, tests, fixtures or logs.

Contributions are accepted under the [MIT license](LICENSE).
