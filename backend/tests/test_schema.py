"""Task 2: the Alembic migration creates the schema and the ledger idempotency constraint holds."""

import json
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


async def test_migration_0004_builds_its_index_concurrently_and_valid(db_engine: AsyncEngine, run_alembic) -> None:  # type: ignore[no-untyped-def]
    """Review M8: the turn_ref index is built with CREATE INDEX CONCURRENTLY (no write lock on `messages`), which
    needs its own autocommit block; a concurrent build that failed would leave an INVALID index behind."""
    from support_v2.core.config import REPO_ROOT

    source = (REPO_ROOT / "backend" / "alembic" / "versions" / "0004_message_turn_ref.py").read_text(encoding="utf-8")
    assert source.count("postgresql_concurrently=True") == 3 and "autocommit_block()" in source
    await run_alembic("downgrade", "0003")
    try:
        async with db_engine.connect() as conn:
            gone = await conn.execute(text("SELECT 1 FROM pg_class WHERE relname = 'uq_messages_turn_ref_role'"))
            assert gone.all() == []
    finally:
        await run_alembic("upgrade", "head")
    async with db_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT i.indisvalid, i.indisunique, pg_get_expr(i.indpred, i.indrelid) FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'uq_messages_turn_ref_role'"
                )
            )
        ).one()
    assert row[0] is True and row[1] is True and "turn_ref IS NOT NULL" in row[2]


async def test_migration_0004_reruns_after_a_failed_concurrent_build(db_engine: AsyncEngine, run_alembic) -> None:  # type: ignore[no-untyped-def]
    """Fix round 2 (A-M1): a failed CONCURRENTLY build leaves the column committed and an index behind at revision
    0003. The api runs `alembic upgrade head` on every start, so the next upgrade must succeed without manual SQL."""
    await run_alembic("downgrade", "0003")
    try:
        async with db_engine.begin() as conn:  # the state a failed build leaves behind
            await conn.execute(text("ALTER TABLE messages ADD COLUMN turn_ref VARCHAR(160)"))
            await conn.execute(text("CREATE INDEX uq_messages_turn_ref_role ON messages (turn_ref)"))  # wrong shape
    finally:
        await run_alembic("upgrade", "head")
    async with db_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT i.indisvalid, i.indisunique, i.indnatts FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'uq_messages_turn_ref_role'"
                )
            )
        ).one()
    assert tuple(row) == (True, True, 2)


async def test_migration_0005_adds_the_hardening_columns(migrated_engine: AsyncEngine) -> None:
    """SA-03 (who approved), SA-10 (the customer's name, to mask it), SA-19 (human review of auto-approved refunds)
    and the order note (customer-controlled text: an indirect-injection carrier that the tools spotlight)."""
    from sqlalchemy import inspect

    async with migrated_engine.connect() as conn:
        cols = await conn.run_sync(
            lambda c: {
                t: {x["name"] for x in inspect(c).get_columns(t)} for t in ("customers", "orders", "refund_ledger")
            }
        )
    assert "name" in cols["customers"]
    assert "note" in cols["orders"]
    assert {"decided_by", "decided_at", "reviewed_by", "reviewed_at"} <= cols["refund_ledger"]


async def test_migration_0006_adds_the_reversed_refund_status(migrated_engine: AsyncEngine) -> None:
    """SA-19 (review #6): a reviewer can reverse an auto-approved refund, so the status enum has 'reversed'."""
    async with migrated_engine.connect() as conn:
        labels = await conn.execute(
            text(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'refund_status'"
            )
        )
    assert {"pending_approval", "approved", "rejected", "reversed"} == {r[0] for r in labels}


async def test_migration_0007_marks_only_structurally_automatic_refunds(clean_db: AsyncEngine, run_alembic) -> None:  # type: ignore[no-untyped-def]
    """Re-review Minor 10: rows approved before 0005 have no approver recorded, human-approved or not. Only a refund
    the rules approved on their own never had an approval token; a human approval always redeemed one. The backfill
    marks exactly those rows `auto_approved`; every other old row stays NULL and can never be reversed as automatic."""
    await run_alembic("downgrade", "0006")
    try:
        async with clean_db.begin() as conn:
            await conn.execute(
                text("INSERT INTO customers (id, email, tier) VALUES ('c-old', 'old@example.test', 'standard')")
            )
            for order in ("o-auto", "o-human", "o-pending"):
                await conn.execute(
                    text(
                        "INSERT INTO orders (id, customer_id, status, amount_cents) "
                        "VALUES (:o, 'c-old', 'delivered', 4000)"
                    ),
                    {"o": order},
                )
            await conn.execute(text(
                "INSERT INTO refund_ledger (id, order_id, idempotency_key, amount_cents, status) VALUES "
                "(901, 'o-auto', 'k-auto', 4000, 'approved'), (902, 'o-human', 'k-human', 4000, 'approved'), "
                "(903, 'o-pending', 'k-pending', 4000, 'pending_approval')"
            ))
            await conn.execute(text(
                "INSERT INTO approval_tokens (token_hash, refund_id, expires_at, used_at) VALUES "
                "('h-human', 902, now(), now()), ('h-pending', 903, now() + interval '15 minutes', NULL)"
            ))
    finally:
        await run_alembic("upgrade", "head")
    async with clean_db.connect() as conn:
        rows = (await conn.execute(text("SELECT id, auto_approved FROM refund_ledger ORDER BY id"))).all()
    assert [tuple(r) for r in rows] == [(901, True), (902, None), (903, None)]


async def test_migration_0008_moves_the_reverser_out_of_reviewed_by(clean_db: AsyncEngine, run_alembic) -> None:  # type: ignore[no-untyped-def]
    """Re-review 2, Minor 3: under 0006 a reversal wrote the reverser into `reviewed_by`/`reviewed_at`, and 0007 did
    not move it. 0008 takes the reverser from the `approval.reverse` audit row (the reviewer, if any, from the last
    `approval.review` row); without an audit row, `reviewed_by` is the best guess for `reversed_by` and is left as
    is. A row reversed under 0007 is not touched."""
    t1, t2 = "2026-12-01 10:00:00+00", "2026-12-02 11:00:00+00"
    await run_alembic("downgrade", "0007")
    try:
        async with clean_db.begin() as conn:
            await conn.execute(
                text("INSERT INTO customers (id, email, tier) VALUES ('c-old', 'old@example.test', 'standard')")
            )
            for i in range(911, 915):
                await conn.execute(
                    text(
                        "INSERT INTO orders (id, customer_id, status, amount_cents) "
                        "VALUES (:o, 'c-old', 'delivered', 4000)"
                    ),
                    {"o": f"o-{i}"},
                )
            await conn.execute(text(
                "INSERT INTO refund_ledger (id, order_id, idempotency_key, amount_cents, status, auto_approved, "
                "reviewed_by, reviewed_at, reversed_by, reversed_at) VALUES "
                f"(911, 'o-911', 'k-911', 4000, 'reversed', TRUE, 'op-b', '{t2}', NULL, NULL), "
                f"(912, 'o-912', 'k-912', 4000, 'reversed', TRUE, 'op-c', '{t2}', NULL, NULL), "
                f"(913, 'o-913', 'k-913', 4000, 'reversed', TRUE, 'op-d', '{t2}', NULL, NULL), "
                f"(914, 'o-914', 'k-914', 4000, 'reversed', TRUE, 'op-a', '{t1}', 'op-e', '{t2}')"
            ))
            audit = [
                (t1, "approval.review", 911, "reviewed", "op-a"),
                (t2, "approval.reverse", 911, "reversed", "op-b"),
                (t1, "approval.reverse", 912, "not_found", "op-x"),
                (t2, "approval.reverse", 912, "reversed", "op-c"),
            ]
            for ts, event, refund_id, result, actor in audit:
                detail = json.dumps({"refund_id": refund_id, "result": result, "actor": actor})
                await conn.execute(
                    text("INSERT INTO audit_log (ts, event, detail) VALUES (:ts, :e, CAST(:d AS jsonb))"),
                    {"ts": datetime.fromisoformat(ts + ":00"), "e": event, "d": detail},
                )
    finally:
        await run_alembic("upgrade", "head")
    async with clean_db.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT id, reviewed_by, to_char(reviewed_at AT TIME ZONE 'UTC', 'DD HH24'), reversed_by, "
            "to_char(reversed_at AT TIME ZONE 'UTC', 'DD HH24') FROM refund_ledger ORDER BY id"
        ))).all()
    assert [tuple(r) for r in rows] == [
        (911, "op-a", "01 10", "op-b", "02 11"),
        (912, None, None, "op-c", "02 11"),
        (913, "op-d", "02 11", "op-d", "02 11"),
        (914, "op-a", "01 10", "op-e", "02 11"),
    ]
