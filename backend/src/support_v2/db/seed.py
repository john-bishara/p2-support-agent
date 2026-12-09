"""Seed the v2 database from the v1 fixtures plus synthetic delivery slots (all data is synthetic).

Idempotent: every insert is ON CONFLICT DO NOTHING; the report counts only rows that were newly inserted.
Run: python -m support_v2.db.seed
"""

import asyncio
import hashlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Table, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.core.config import REPO_ROOT
from support_v2.db.models import Customer, DeliverySlot, Order
from support_v2.db.session import make_engine, session_factory

log = logging.getLogger("support_v2.seed")

SLOT_FIRST_DAY = date(2026, 12, 2)
SLOT_DAYS = 3
SLOT_HOURS = (9, 11, 14, 16)  # UTC


@dataclass(frozen=True)
class SeedReport:
    customers: int
    orders: int
    slots: int


def customer_id_for(email: str) -> str:
    return "c-" + hashlib.sha256(email.encode()).hexdigest()[:10]


def customer_rows(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for o in orders:
        c = o["customer"]
        by_id.setdefault(
            customer_id_for(c["email"]),
            {
                "email": c["email"],
                "phone": c.get("phone"),
                "tier": "b2b" if o["is_b2b"] else "standard",
                "name": c.get("name"),
            },
        )
    return [{"id": cid, **row} for cid, row in by_id.items()]


def order_rows(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": o["order_id"],
            "customer_id": customer_id_for(o["customer"]["email"]),
            "status": o["status"],
            "amount_cents": round(o["total_eur"] * 100),
            "delivered_at": date.fromisoformat(o["delivered_at"]) if o.get("delivered_at") else None,
        }
        for o in orders
    ]


def slot_rows() -> list[dict[str, Any]]:
    starts = [
        datetime.combine(SLOT_FIRST_DAY + timedelta(days=d), time(h), tzinfo=UTC)
        for d in range(SLOT_DAYS)
        for h in SLOT_HOURS
    ]
    return [{"starts_at": s, "is_booked": False} for s in starts]


async def _insert_ignore(
    session: AsyncSession, model: type, rows: list[dict[str, Any]], conflict_column: str = "id"
) -> int:
    table: Table = model.__table__  # type: ignore[attr-defined]
    stmt = insert(table).values(rows).on_conflict_do_nothing(index_elements=[conflict_column]).returning(table.c.id)
    return len((await session.execute(stmt)).all())


async def _fill_missing_names(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """A database seeded before migration 0005 has no names: fill them in (only where NULL)."""
    for row in rows:
        if row.get("name"):
            stmt = update(Customer).where(Customer.id == row["id"], Customer.name.is_(None)).values(name=row["name"])
            await session.execute(stmt)


async def seed(session: AsyncSession, fixtures_dir: Path) -> SeedReport:
    orders = json.loads((Path(fixtures_dir) / "orders.json").read_text(encoding="utf-8"))
    report = SeedReport(
        customers=await _insert_ignore(session, Customer, customer_rows(orders)),
        orders=await _insert_ignore(session, Order, order_rows(orders)),
        slots=await _insert_ignore(session, DeliverySlot, slot_rows(), "starts_at"),
    )
    await _fill_missing_names(session, customer_rows(orders))
    await session.commit()
    log.info("seed done: %s", report)
    return report


async def _main() -> None:
    url = os.environ.get("P2V2_DATABASE_URL")
    if not url:
        raise SystemExit("Set P2V2_DATABASE_URL (same variable alembic uses) before seeding.")
    fixtures = Path(os.environ.get("P2V2_V1_FIXTURES_DIR") or REPO_ROOT / "fixtures")
    engine = make_engine(url)
    try:
        async with session_factory(engine)() as session:
            print(await seed(session, fixtures))
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_main())
