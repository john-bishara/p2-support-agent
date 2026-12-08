# Build from the repo root: docker build -f backend/Dockerfile .
# The root context is needed because backend depends on ../api (support-agent, v1).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 1000 app
WORKDIR /repo

COPY api/pyproject.toml api/
COPY api/src api/src
COPY backend/pyproject.toml backend/uv.lock backend/
COPY backend/src backend/src
RUN uv sync --project backend --frozen --no-dev --no-editable
COPY backend/alembic backend/alembic
COPY backend/alembic.ini backend/alembic.ini
COPY fixtures fixtures
COPY config config

# Writable state for the app user: the SIMULATED approval outbox, the live spend meter and fastembed's model cache
# (all volumes in compose).
RUN mkdir -p /repo/data/approval_outbox /repo/data/spend /home/app/.cache/fastembed \
    && chown -R app:app /repo/data /home/app/.cache

USER app
ENV PATH="/repo/backend/.venv/bin:$PATH"
ENV P2V2_V1_FIXTURES_DIR=/repo/fixtures \
    P2V2_APPROVAL_OUTBOX_DIR=/repo/data/approval_outbox \
    P2V2_LIVE_SPEND_FILE=/repo/data/spend/v2_chat_live_spend.json \
    P2V2_SPEND_LEDGER_FILE=/repo/data/spend/ledger.json \
    P2V2_SPEND_REPORT_FILE=/repo/SPEND.md \
    FASTEMBED_CACHE_PATH=/home/app/.cache/fastembed
EXPOSE 8022
HEALTHCHECK --interval=5s --timeout=4s --start-period=60s --retries=12 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8022/api/health', timeout=3)"]
# Migrate, seed (idempotent, synthetic data), then serve. The factory reads settings at start-up, not on import.
CMD ["sh", "-c", "alembic -c backend/alembic.ini upgrade head && python -m support_v2.db.seed && exec uvicorn support_v2.app:create_app --factory --host 0.0.0.0 --port 8022"]
