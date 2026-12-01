# API image: python:3.12-slim + uv. Built from the repo root (see compose.yaml). No secrets are copied:
# fixtures and config are mounted read-only at runtime; the API key (live mode only) comes from the environment.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app/api
COPY api/pyproject.toml api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY api/src ./src
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data /outbox /app/fixtures /app/config \
    && chown app:app /data /outbox

ENV PATH=/opt/venv/bin:$PATH \
    SUPPORT_AGENT_MODE=offline \
    SUPPORT_AGENT_FIXTURES_DIR=/app/fixtures \
    SUPPORT_AGENT_POLICY_FILE=/app/config/policy.yaml \
    SUPPORT_AGENT_DATA_DIR=/data \
    SUPPORT_AGENT_OUTBOX_DIR=/outbox

USER app
EXPOSE 8002
CMD ["uvicorn", "support_agent.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8002"]
