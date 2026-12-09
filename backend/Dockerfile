# Build from the repo root: docker build -f backend/Dockerfile .
# The root context is needed because backend depends on ../api (support-agent, v1).
# Two stages: `build` has uv and the build cache; the runtime image gets only /repo (app + virtualenv), so uv, its
# cache and pip never ship (audit SA-02, SA-18). The base image is pinned by digest (SA-17): refresh the digest on a
# schedule with `docker buildx imagetools inspect python:3.12-slim`, and rebuild with `--pull`.

# --- build ---------------------------------------------------------------------------------------------------------
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build

COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /usr/local/bin/uv

# UV_PYTHON_DOWNLOADS=never: the virtualenv must point at the image's own /usr/local/bin/python, which the runtime has too.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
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

# --- runtime -------------------------------------------------------------------------------------------------------
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# OS security fixes released after the pinned base image was built (OpenSSL, zstd and others; SA-02). Then remove the
# package installers the running app never uses: pip, setuptools, wheel, and the wheels ensurepip carries.
RUN apt-get update \
    && apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.12/ensurepip /usr/local/bin/pip* /usr/local/bin/wheel* \
       /usr/local/lib/python3.12/site-packages/pip* /usr/local/lib/python3.12/site-packages/setuptools* \
       /usr/local/lib/python3.12/site-packages/pkg_resources /usr/local/lib/python3.12/site-packages/wheel*

RUN useradd --create-home --uid 1000 app
WORKDIR /repo
COPY --from=build /repo /repo

# Writable state for the app user: the SIMULATED approval outbox, the live spend meter and fastembed's model cache
# (all volumes in compose). The code and the virtualenv stay root-owned and read-only to the app user.
RUN mkdir -p /repo/data/approval_outbox /repo/data/spend /home/app/.cache/fastembed /home/app/.cache/wolf-verify \
    && chown -R app:app /repo/data /home/app/.cache

USER app
ENV PATH="/repo/backend/.venv/bin:$PATH"
# No bytecode is written at run time (it was compiled at build): the compose service runs with a read-only root.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENV P2V2_V1_FIXTURES_DIR=/repo/fixtures \
    P2V2_APPROVAL_OUTBOX_DIR=/repo/data/approval_outbox \
    P2V2_LIVE_SPEND_FILE=/repo/data/spend/v2_chat_live_spend.json \
    P2V2_SPEND_LEDGER_FILE=/repo/data/spend/ledger.json \
    P2V2_SPEND_REPORT_FILE=/repo/SPEND.md \
    FASTEMBED_CACHE_PATH=/home/app/.cache/fastembed
EXPOSE 8022
HEALTHCHECK --interval=5s --timeout=4s --start-period=900s --retries=12 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8022/api/health', timeout=3)"]
# Migrate, seed (idempotent, synthetic data), then serve. The factory reads settings at start-up, not on import.
CMD ["sh", "-c", "alembic -c backend/alembic.ini upgrade head && python -m support_v2.db.seed && exec uvicorn support_v2.app:create_app --factory --host 0.0.0.0 --port 8022 --ws-max-size 16384 --timeout-graceful-shutdown 20"]
