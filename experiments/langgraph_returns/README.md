# The return workflow on LangGraph

An optional backend, measured against the service's return workflow
(`src/vagent/adapters/outbound/postgres/returns_workflow.py`, a PostgreSQL state machine). It
runs the same business steps (`src/vagent/application/returns.py`) behind the same port and
passes the same scenarios. The service runs the plain one, the default for simple workflows;
this one is kept for flows complex enough to justify it. Comparison and scope:
[ADR 0014](../../docs/adr/0014-orchestration.md).

LangGraph is in the `experiments` dependency group only, so neither a deployment
(`uv sync --no-dev`) nor a plain development install gets it.

```sh
export VAGENT_TEST_DATABASE_URL=postgresql+psycopg://...   # a PostgreSQL the tests may use
uv run --group experiments pytest -q experiments/langgraph_returns               # the scenarios
uv run --group experiments pytest -q -s experiments/langgraph_returns/measure.py # rows, bytes, time
```
