"""Task 2: the Alembic migration creates the schema and the ledger idempotency constraint holds."""

from datetime import UTC, datetime

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from support_v2.db.models import Base, Customer, Order, RefundLedger

TABLES = {
    "customers", "orders", "delivery_slots", "refund_ledger", "approval_tokens", "messages", "audit_log",
    "webhook_events",
}  # fmt: skip


def _table_names(sync_conn) -> set[str]:  # type: ignore[no-untyped-def]
    return set(inspect(sync_conn).get_table_names()) - {"alembic_version"}


async def test_downgrade_then_upgrade_creates_eight_tables(db_engine: AsyncEngine, run_alembic) -> None:  # type: ignore[no-untyped-def]
    await run_alembic("downgrade", "base")
    try:
        async with db_engine.connect() as conn:
            assert await conn.run_sync(_table_names) == set()
            types = await conn.execute(text("SELECT typname FROM pg_type WHERE typname = 'refund_status'"))
            assert types.all() == []
    finally:
        await run_alembic("upgrade", "head")
        # The enum type was recreated with a new OID; pooled connections cache the old one
        # ("cache lookup failed for type"), so drop them and let the pool reconnect.
        await db_engine.dispose()
    async with db_engine.connect() as conn:
        assert await conn.run_sync(_table_names) == TABLES
        uniques = await conn.run_sync(lambda c: inspect(c).get_unique_constraints("refund_ledger"))
    assert any(set(u["column_names"]) == {"order_id", "idempotency_key"} for u in uniques)


async def test_duplicate_ledger_key_raises(clean_db: AsyncEngine) -> None:
    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    async with factory() as s:
        s.add(Customer(id="c-1", email="a@example.org", phone="+49 1", tier="standard"))
        s.add(Order(id="1", customer_id="c-1", status="delivered", amount_cents=1000, delivered_at=None))
        await s.commit()
    await _add_refund(factory)
    with pytest.raises(IntegrityError):
        await _add_refund(factory)


async def _add_refund(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as s:
        s.add(RefundLedger(order_id="1", idempotency_key="k1", amount_cents=500, status="approved"))
        await s.commit()


async def test_created_at_defaults_to_now(clean_db: AsyncEngine) -> None:
    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    async with factory() as s:
        s.add(Customer(id="c-1", email="a@example.org", phone="+49 1", tier="standard"))
        s.add(Order(id="1", customer_id="c-1", status="delivered", amount_cents=1000, delivered_at=None))
        await s.commit()
    await _add_refund(factory)
    async with factory() as s:
        ts = (await s.execute(text("SELECT created_at FROM refund_ledger"))).scalar_one()
    assert abs((datetime.now(UTC) - ts).total_seconds()) < 60


async def test_migration_matches_models(migrated_engine: AsyncEngine) -> None:
    def diff(sync_conn):  # type: ignore[no-untyped-def]
        return compare_metadata(MigrationContext.configure(sync_conn), Base.metadata)

    async with migrated_engine.connect() as conn:
        assert await conn.run_sync(diff) == []
