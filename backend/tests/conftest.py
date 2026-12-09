"""Shared fixtures. Postgres and Redis must be running; if not, tests FAIL (never skip).

Isolation between concurrent pytest runs (e.g. a Stop hook and a reviewer at the same time):
- every run creates its OWN database `p2v2_test_<epoch>_<pid>_<rand6>` on the P2V2_TEST_DATABASE_URL server,
  migrates it with `alembic upgrade head`, and drops it WITH (FORCE) at session end;
- Redis is shared (DB 15), so every run uses its own key prefix and deletes only its own keys (never FLUSHDB).
`clean_db` empties all tables of this run's database per test (DELETE + sequence reset).
"""

import asyncio
import atexit
import os
import secrets
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import redis.asyncio as aioredis
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from support_v2.db.models import Base, Customer, DeliverySlot, Order

# Paid-run bookkeeping: no test may write the real data/spend/ledger.json or SPEND.md (PLAN-EXT E1).
_SPEND_DIR = Path(tempfile.mkdtemp(prefix="p2v2-test-spend-"))
os.environ["P2V2_SPEND_LEDGER_FILE"] = str(_SPEND_DIR / "ledger.json")
os.environ["P2V2_SPEND_REPORT_FILE"] = str(_SPEND_DIR / "SPEND.md")
atexit.register(shutil.rmtree, _SPEND_DIR, True)  # no temp folder left behind per run (review M9)


def _init_test_ledger() -> None:
    from support_v2.spend.ledger import SpendLedger

    SpendLedger(_SPEND_DIR / "ledger.json", _SPEND_DIR / "SPEND.md").init()  # a missing ledger refuses (I3)


_init_test_ledger()

# Local-only dev credentials (compose postgres on 127.0.0.1), not a secret.
_DEFAULT_TEST_DB = "postgresql+asyncpg://p2v2:p2v2@127.0.0.1:55432/p2v2_test"  # pragma: allowlist secret
BASE_TEST_DATABASE_URL = os.environ.get("P2V2_TEST_DATABASE_URL", _DEFAULT_TEST_DB)
TEST_REDIS_URL = os.environ.get("P2V2_TEST_REDIS_URL", "redis://127.0.0.1:56379/15")
START_HINT = "start it: docker compose -f docker-compose.yml up -d postgres redis"

RUN_ID = f"{int(time.time())}_{os.getpid()}_{secrets.token_hex(3)}"
RUN_DB_PREFIX = "p2v2_test_"
RUN_DB_NAME = f"{RUN_DB_PREFIX}{RUN_ID}"
STALE_AFTER_S = 3600
_base_url = make_url(BASE_TEST_DATABASE_URL)
TEST_DATABASE_URL = _base_url.set(database=RUN_DB_NAME).render_as_string(hide_password=False)
MAINTENANCE_URL = _base_url.set(database="postgres").render_as_string(hide_password=False)
REDIS_PREFIX = f"p2v2test:{RUN_ID}:"


def _is_stale(name: str, now: float) -> bool:
    """`p2v2_test_<epoch>_...` older than an hour; the plain `p2v2_test` DB (no epoch) is never touched."""
    epoch = name.removeprefix(RUN_DB_PREFIX).split("_", 1)[0]
    return epoch.isdigit() and now - int(epoch) > STALE_AFTER_S


async def _admin(statements: list[str]) -> list[str]:
    """Run statements on the maintenance DB with AUTOCOMMIT (CREATE/DROP DATABASE cannot run in a transaction)."""
    engine = create_async_engine(MAINTENANCE_URL, isolation_level="AUTOCOMMIT", connect_args={"timeout": 5})
    try:
        async with engine.connect() as conn:
            names = await conn.execute(
                text("SELECT datname FROM pg_database WHERE datname LIKE :p"), {"p": RUN_DB_PREFIX + "%"}
            )
            existing = [r[0] for r in names]
            for stmt in statements:
                await conn.execute(text(stmt))
        return existing
    finally:
        await engine.dispose()


async def _drop_stale_databases() -> None:
    """Best effort: drop run databases left behind by crashed runs (older than 1 hour)."""
    try:
        now = time.time()
        stale = [n for n in await _admin([]) if _is_stale(n, now)]
        await _admin([f'DROP DATABASE IF EXISTS "{n}" WITH (FORCE)' for n in stale])
    except Exception:  # cleanup is best effort and must never fail the run
        pass


@pytest.fixture(scope="session")
async def db_engine() -> AsyncIterator[AsyncEngine]:
    try:
        # Test data is throwaway: skip the WAL flush on commit (much faster on Docker Desktop's slow fsync).
        await _admin(
            [f'CREATE DATABASE "{RUN_DB_NAME}"', f'ALTER DATABASE "{RUN_DB_NAME}" SET synchronous_commit = off']
        )
    except Exception as exc:
        pytest.fail(f"Postgres is not reachable at {MAINTENANCE_URL} ({exc!r}); {START_HINT}", pytrace=False)
    await _drop_stale_databases()
    # pool 10 + overflow 10: the concurrency tests open 10 sessions at once (one per coroutine).
    engine = create_async_engine(
        TEST_DATABASE_URL, pool_size=10, max_overflow=10, pool_timeout=10, connect_args={"timeout": 5}
    )
    try:
        yield engine
    finally:
        await engine.dispose()
        await _admin([f'DROP DATABASE IF EXISTS "{RUN_DB_NAME}" WITH (FORCE)'])


@pytest.fixture(scope="session")
async def db_session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture(scope="session")
def redis_prefix() -> str:
    """Key prefix unique to this pytest run. Redis code under test must accept a prefix/namespace argument."""
    return REDIS_PREFIX


async def _delete_prefixed(client: "aioredis.Redis", prefix: str) -> None:
    keys = [k async for k in client.scan_iter(match=prefix + "*", count=500)]
    if keys:
        await client.delete(*keys)


@pytest.fixture
async def redis_client(redis_prefix: str) -> AsyncIterator["aioredis.Redis"]:
    client = aioredis.from_url(TEST_REDIS_URL, socket_connect_timeout=5, socket_timeout=5, decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.fail(f"Redis is not reachable at {TEST_REDIS_URL} ({exc!r}); {START_HINT}", pytrace=False)
    await _delete_prefixed(client, redis_prefix)  # never FLUSHDB: other runs share this DB
    try:
        yield client
    finally:
        await _delete_prefixed(client, redis_prefix)
        await client.aclose()


BACKEND_DIR = Path(__file__).resolve().parents[1]


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"))
    return cfg


async def _run_alembic(action: str, revision: str) -> None:
    """Run an alembic command in a worker thread (env.py starts its own event loop)."""
    fn = command.upgrade if action == "upgrade" else command.downgrade
    await asyncio.to_thread(fn, alembic_config(), revision)


@pytest.fixture
def run_alembic():  # type: ignore[no-untyped-def]
    return _run_alembic


@pytest.fixture(scope="session")
async def migrated_engine(db_engine: AsyncEngine) -> AsyncEngine:
    await _run_alembic("upgrade", "head")
    return db_engine


@pytest.fixture
async def clean_db(migrated_engine: AsyncEngine) -> AsyncEngine:
    """Empty every table before the test, so tests never leak rows.

    DELETE in reverse FK order + sequence resets instead of TRUNCATE: TRUNCATE swaps every table's data files and
    fsyncs them, which takes seconds per test on Docker Desktop; DELETE on a few test rows takes milliseconds.
    """
    async with migrated_engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())
        await conn.execute(text("SELECT setval(c.oid::regclass, 1, false) FROM pg_class c WHERE c.relkind = 'S'"))
    return migrated_engine


@pytest.fixture
def domain_factory(clean_db: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory on an emptied DB, for domain tests (one session per coroutine)."""
    return async_sessionmaker(clean_db, expire_on_commit=False)


@pytest.fixture
def make_order(domain_factory: async_sessionmaker[AsyncSession]):  # type: ignore[no-untyped-def]
    """Return an async helper that inserts a synthetic customer (if new) and one order."""

    async def _make(
        order_id: str,
        customer_id: str = "c-test-1",
        amount_cents: int = 4000,
        delivered_at: date | None = date(2026, 11, 20),
        status: str = "delivered",
    ) -> None:
        async with domain_factory() as s, s.begin():
            if await s.get(Customer, customer_id) is None:
                s.add(Customer(id=customer_id, email=f"{customer_id}@example.test"))
                await s.flush()
            s.add(
                Order(
                    id=order_id,
                    customer_id=customer_id,
                    status=status,
                    amount_cents=amount_cents,
                    delivered_at=delivered_at,
                )
            )

    return _make


@pytest.fixture
def make_slots(domain_factory: async_sessionmaker[AsyncSession]):  # type: ignore[no-untyped-def]
    """Return an async helper that inserts n free synthetic delivery slots with ids 1..n."""

    async def _make(n: int) -> list[int]:
        start = datetime(2026, 12, 2, 9, tzinfo=UTC)
        async with domain_factory() as s, s.begin():
            s.add_all([DeliverySlot(id=i + 1, starts_at=start + timedelta(hours=i)) for i in range(n)])
        return list(range(1, n + 1))

    return _make


# --- the FastAPI app (Task 10) ---------------------------------------------------------------------------------
APP_JWT_SECRET = "app-test-jwt-secret-" + "x" * 24  # >= 32 bytes, throwaway  # pragma: allowlist secret
APP_WHATSAPP_SECRET = "whatsapp-test-app-secret-" + "w" * 8  # throwaway  # pragma: allowlist secret
APP_ADMIN_TOKEN = "admin-test-token-" + "a" * 16  # pragma: allowlist secret
APP_APPROVER_KEY = "approver-test-signing-key-" + "k" * 16  # throwaway  # pragma: allowlist secret


def approver_auth(approver_id: str = "alice") -> dict[str, str]:
    """Headers for the approvals and admin APIs: a named approver's token (SA-03)."""
    from support_v2.core.approver_auth import issue_approver_token

    return {"Authorization": f"Bearer {issue_approver_token(approver_id, APP_APPROVER_KEY)}"}


@pytest.fixture
def make_app(clean_db, redis_client, redis_prefix, tmp_path):  # type: ignore[no-untyped-def]
    """Return a factory for the real app on this run's database and Redis prefix.

    The app builds its OWN engine and Redis client in its lifespan (TestClient runs it on another thread and event
    loop). Offline template model by default; the retry worker loop is off (tests call `run_due`).
    """
    from support_v2.app import AppOverrides, create_app
    from support_v2.core.config import Settings

    def _make(chat_model=None, run_retry_worker: bool = False, learned_guard=None, guard_mode=None, **settings_kw):  # type: ignore[no-untyped-def]
        # The learned injection layer is ON in production (Wolf small, ~600 MB, not in CI). Tests never load it, and
        # arbitrary test text is not in its replay recording, so it is off here unless a test passes a scorer
        # (test_redteam passes the recorded real-model scores; test_wolf_guard passes fakes).
        values = {
            "learned_guard": guard_mode or (learned_guard is not None),  # guard_mode: "replay" (CI/E2E)
            "jwt_secret": APP_JWT_SECRET,
            "database_url": TEST_DATABASE_URL,
            "redis_url": TEST_REDIS_URL,
            "reference_date": date(2026, 12, 1),
            "approval_outbox_dir": tmp_path / "outbox",
            "whatsapp_app_secret": APP_WHATSAPP_SECRET,
            "admin_token": APP_ADMIN_TOKEN,
            "demo_login": True,
            "demo": True,  # a local demo: dev DB password, frozen date and demo login are allowed only so
            "listen_host": "127.0.0.1",
            "approver_signing_key": APP_APPROVER_KEY,
            "approver_ids": "alice,bob",
            "ws_max_connections_per_address": 1000,  # TestClient: every socket comes from one address
            "langfuse_public_key": None,
            "langfuse_secret_key": None,
        } | settings_kw
        overrides = AppOverrides(
            chat_model=chat_model,
            learned_guard=learned_guard,
            redis_prefix=redis_prefix,
            run_retry_worker=run_retry_worker,
        )
        return create_app(Settings(**values), overrides=overrides)

    return _make


# --- WebSocket chat helpers (2026-12-08: the token travels in the first frame, never in the URL) ----------------
from collections.abc import Iterator  # noqa: E402
from contextlib import contextmanager  # noqa: E402
from typing import Any  # noqa: E402


@contextmanager
def chat_socket(client: Any, session_id: str, token: str) -> Iterator[Any]:
    """Open `/ws/v1/chat/{session_id}`, authenticate with a `{"token": ...}` frame and wait for `ready`."""
    with client.websocket_connect(f"/ws/v1/chat/{session_id}") as ws:
        ws.send_json({"token": token})
        ready = ws.receive_json()
        assert ready["type"] == "ready", ready
        yield ws
