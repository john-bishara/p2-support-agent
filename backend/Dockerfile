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
COPY fixtures fixtures
COPY config config

USER app
ENV PATH="/repo/backend/.venv/bin:$PATH"
ENV P2V2_V1_FIXTURES_DIR=/repo/fixtures
EXPOSE 8022
# Task 10 sets the real command (uvicorn support_v2.app:app --host 0.0.0.0 --port 8022).
