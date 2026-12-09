"""Task 2: the seed loads the v1 fixtures plus synthetic slots, and is idempotent."""

import json
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from support_v2.core.config import REPO_ROOT
from support_v2.db.models import Customer, DeliverySlot, Order
from support_v2.db.seed import customer_id_for, seed

FIXTURES = REPO_ROOT / "fixtures"
ORDERS = json.loads((FIXTURES / "orders.json").read_text(encoding="utf-8"))


async def test_seed_twice_gives_same_counts(clean_db: AsyncEngine) -> None:
    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    expected_customers = len({o["customer"]["email"] for o in ORDERS})
    async with factory() as s:
        first = await seed(s, FIXTURES)
        second = await seed(s, FIXTURES)
        counts = {
            m.__tablename__: (await s.execute(select(func.count()).select_from(m))).scalar_one()
            for m in (Customer, Order, DeliverySlot)
        }
    assert (first.customers, first.orders, first.slots) == (expected_customers, 60, 12)
    assert (second.customers, second.orders, second.slots) == (0, 0, 0)  # nothing new inserted
    assert counts == {"customers": expected_customers, "orders": 60, "delivery_slots": 12}


async def test_seed_values(clean_db: AsyncEngine) -> None:
    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    async with factory() as s:
        await seed(s, FIXTURES)
        first = ORDERS[0]
        order = await s.get(Order, first["order_id"])
        cust = await s.get(Customer, customer_id_for(first["customer"]["email"]))
        slots = (await s.execute(select(DeliverySlot).order_by(DeliverySlot.starts_at))).scalars().all()
    assert order is not None and cust is not None
    assert order.amount_cents == round(first["total_eur"] * 100)
    assert order.delivered_at is not None and order.delivered_at.isoformat() == first["delivered_at"]
    assert cust.phone == first["customer"]["phone"] and cust.id.startswith("c-") and len(cust.id) == 12
    assert slots[0].starts_at == datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    assert not any(sl.is_booked for sl in slots)
    assert slots[-1].starts_at.date().isoformat() == "2026-12-04"


async def test_b2b_tier_and_missing_delivery(clean_db: AsyncEngine) -> None:
    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    async with factory() as s:
        await seed(s, FIXTURES)
        b2b_emails = {o["customer"]["email"] for o in ORDERS if o["is_b2b"]}
        tiers = {c.email: c.tier for c in (await s.execute(select(Customer))).scalars()}
        undelivered = (await s.execute(select(func.count()).where(Order.delivered_at.is_(None)))).scalar_one()
    assert {e for e, t in tiers.items() if t == "b2b"} == b2b_emails
    assert undelivered == sum(1 for o in ORDERS if not o.get("delivered_at"))


async def test_slot_insert_without_id_after_seed(clean_db: AsyncEngine) -> None:
    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    async with factory() as s:
        await seed(s, FIXTURES)
        s.add(DeliverySlot(starts_at=datetime(2026, 12, 9, 9, 0, tzinfo=UTC)))
        await s.commit()
        total = (await s.execute(select(func.count()).select_from(DeliverySlot))).scalar_one()
    assert total == 13


async def test_seed_stores_customer_names_also_on_an_older_database(clean_db: AsyncEngine) -> None:
    """SA-10: the masker masks the signed-in customer's name, so the seed stores it; a database seeded before
    migration 0005 (names NULL) gets them on the next seed run."""
    from sqlalchemy import update

    factory = async_sessionmaker(clean_db, expire_on_commit=False)
    orders = json.loads((REPO_ROOT / "fixtures" / "orders.json").read_text(encoding="utf-8"))
    first = orders[0]["customer"]
    async with factory() as s:
        await seed(s, REPO_ROOT / "fixtures")
        await s.execute(update(Customer).values(name=None))
        await s.commit()
        await seed(s, REPO_ROOT / "fixtures")
        name = (await s.execute(select(Customer.name).where(Customer.id == customer_id_for(first["email"])))).scalar()
    assert name == first["name"]
