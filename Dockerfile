# Container image of the service: an alternative to deploy/ (systemd) for hosts that run
# containers. Same process, same settings (VAGENT_* variables), one worker. It serves no site
# until one is configured: VAGENT_SITES__EXTRA_FILE (a mounted file). The demo shops are opt-in:
# VAGENT_SITES__DEMO=true with VAGENT_SITES__ONLY='["demo-perfume","demo-electronics"]'; the demo
# help site also needs its pages mounted and VAGENT_HTTP__DOCS_DIR.
# Bases are pinned by digest; update them on purpose, together with the tag in the comment.

# python:3.14-slim
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS build
# uv 0.13.7
COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
RUN useradd --system --no-create-home --shell /usr/sbin/nologin vagent \
    && mkdir -p /var/lib/vagent && chown vagent:vagent /var/lib/vagent
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY web/widget ./web/widget
# Migrations ship with the image; the operator runs them (`alembic upgrade head`), not the service.
COPY alembic.ini ./
COPY migrations ./migrations
ENV PATH=/app/.venv/bin:$PATH \
    VAGENT_OBSERVABILITY__TURN_LEDGER_PATH=/var/lib/vagent/turns.jsonl \
    VAGENT_OBSERVABILITY__RESOURCE_LEDGER_PATH=/var/lib/vagent/resources.jsonl \
    VAGENT_RETRIEVAL__VECTOR_DIR=/var/lib/vagent/vectors \
    VAGENT_SITES__DEMO=false \
    UVICORN_HOST=0.0.0.0 UVICORN_PORT=8000
USER vagent
VOLUME /var/lib/vagent
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health/ready', timeout=2)"]
CMD ["uvicorn", "vagent.main:create_app", "--factory", \
     "--no-proxy-headers", "--no-server-header", "--timeout-graceful-shutdown", "20"]
