"""Run one unit of work in ONE transaction, with bounded lock waits and a retry on transient errors.

Every domain write goes through here, so every Postgres call has a timeout (lock_timeout, statement_timeout,
plus the engine's connect/pool timeouts). Only deadlock, lock timeout and serialization failure are retried
(with backoff): Postgres guarantees the failed transaction was rolled back, so a retry cannot double-write.
A lost connection is NOT retried: the COMMIT may or may not have happened, so the outcome is unknown.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

log = logging.getLogger("support_v2.tx")

LOCK_TIMEOUT_MS = 10_000
STATEMENT_TIMEOUT_MS = 20_000
ATTEMPTS = 3
BASE_DELAY_S = 0.05
# serialization_failure, deadlock_detected, lock_not_available (lock_timeout)
RETRYABLE_SQLSTATES = frozenset({"40001", "40P01", "55P03"})

SessionFactory = async_sessionmaker[AsyncSession]


class DatabaseBusyError(RuntimeError):
    """The database stayed busy (locks/deadlocks) after all retries; nothing was written."""


class OutcomeUnknownError(RuntimeError):
    """The connection was lost mid-transaction; it may or may not have committed. Never retried automatically."""


def _is_retryable(exc: DBAPIError) -> bool:
    return getattr(exc.orig, "sqlstate", None) in RETRYABLE_SQLSTATES


async def run_in_transaction[T](
    factory: SessionFactory, work: Callable[[AsyncSession], Awaitable[T]], *, attempts: int = ATTEMPTS
) -> T:
    for attempt in range(1, attempts + 1):
        try:
            async with factory() as session, session.begin():
                await session.execute(text(f"SET LOCAL lock_timeout = {LOCK_TIMEOUT_MS}"))
                await session.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
                return await work(session)
        except DBAPIError as exc:
            if exc.connection_invalidated:
                raise OutcomeUnknownError(
                    "database connection lost during the transaction; it may or may not have committed. "
                    "Check the current state before trying again."
                ) from exc
            if not _is_retryable(exc):
                raise
            if attempt == attempts:
                raise DatabaseBusyError(
                    f"database busy after {attempts} attempts (lock timeout or deadlock); nothing was written"
                ) from exc
            log.warning("transient DB error (attempt %d/%d): %s", attempt, attempts, type(exc.orig).__name__)
            await asyncio.sleep(BASE_DELAY_S * 2 ** (attempt - 1))
    raise AssertionError("unreachable")  # pragma: no cover
