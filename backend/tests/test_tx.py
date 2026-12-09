"""Task 3 review: run_in_transaction retries only deadlock / lock timeout / serialization failure."""

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, run_in_transaction


class FakeOrig(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__(f"fake sqlstate {sqlstate}")
        self.sqlstate = sqlstate


def db_error(sqlstate: str | None, *, invalidated: bool = False) -> DBAPIError:
    return DBAPIError("SELECT 1", None, FakeOrig(sqlstate), connection_invalidated=invalidated)


def failing(errors: list[DBAPIError], calls: list[int]):  # type: ignore[no-untyped-def]
    async def work(session: AsyncSession) -> str:
        calls.append(1)
        if errors:
            raise errors.pop(0)
        return "ok"

    return work


@pytest.mark.parametrize("sqlstate", ["40P01", "55P03", "40001"])
async def test_retryable_errors_are_retried(
    db_session_factory: async_sessionmaker[AsyncSession], sqlstate: str
) -> None:
    calls: list[int] = []
    work = failing([db_error(sqlstate), db_error(sqlstate)], calls)
    assert await run_in_transaction(db_session_factory, work) == "ok"
    assert len(calls) == 3


async def test_busy_after_all_attempts(db_session_factory: async_sessionmaker[AsyncSession]) -> None:
    calls: list[int] = []
    with pytest.raises(DatabaseBusyError, match="nothing was written"):
        await run_in_transaction(db_session_factory, failing([db_error("40P01")] * 3, calls))
    assert len(calls) == 3


async def test_lost_connection_is_outcome_unknown_not_retried(
    db_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    calls: list[int] = []
    with pytest.raises(OutcomeUnknownError, match="may or may not have committed"):
        await run_in_transaction(db_session_factory, failing([db_error(None, invalidated=True)], calls))
    assert len(calls) == 1


async def test_other_errors_are_not_retried(db_session_factory: async_sessionmaker[AsyncSession]) -> None:
    calls: list[int] = []
    with pytest.raises(DBAPIError):
        await run_in_transaction(db_session_factory, failing([db_error("23505")], calls))
    assert len(calls) == 1
