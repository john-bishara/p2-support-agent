"""P-1 / O-I6: the app's engine never puts SQL parameters into an error text (they reach logs), and every connection
has the same statement and lock timeouts as domain/tx.py, also for reads outside run_in_transaction."""

import pytest
from conftest import TEST_DATABASE_URL
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from support_v2.db.session import make_engine, session_factory
from support_v2.domain.tx import run_in_transaction

SECRET_DIGITS = "4915199998888"


async def test_a_failing_statement_does_not_show_its_parameters(migrated_engine) -> None:  # type: ignore[no-untyped-def]
    engine = make_engine(TEST_DATABASE_URL)
    try:
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError) as caught:  # division by zero: the driver text has no parameter value
                await conn.execute(text("SELECT length(:phone) / 0"), {"phone": SECRET_DIGITS})
    finally:
        await engine.dispose()
    assert SECRET_DIGITS not in str(caught.value)


async def test_every_connection_has_the_statement_and_lock_timeouts(migrated_engine) -> None:  # type: ignore[no-untyped-def]
    engine = make_engine(TEST_DATABASE_URL)
    try:
        async with engine.connect() as conn:  # no transaction helper: a plain read
            statement = (await conn.execute(text("SHOW statement_timeout"))).scalar_one()
            lock = (await conn.execute(text("SHOW lock_timeout"))).scalar_one()

        async def show(session):  # type: ignore[no-untyped-def]
            return (await session.execute(text("SHOW lock_timeout"))).scalar_one()

        in_tx = await run_in_transaction(session_factory(engine), show)  # SET LOCAL still applies inside
    finally:
        await engine.dispose()
    assert (statement, lock, in_tx) == ("20s", "10s", "10s")
