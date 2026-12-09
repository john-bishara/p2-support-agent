"""Async engine and session factory. Connect timeout 5 s; pool_pre_ping drops dead connections.

SQL parameters never appear in an error's text (they can hold a phone number and reach a log), and every connection
starts with the same statement and lock timeouts as domain/tx.py, so reads outside a transaction are bounded too
(run_in_transaction's SET LOCAL still applies inside it).
"""

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from support_v2.domain.tx import LOCK_TIMEOUT_MS, STATEMENT_TIMEOUT_MS

_TIMEOUTS = {"statement_timeout": str(STATEMENT_TIMEOUT_MS), "lock_timeout": str(LOCK_TIMEOUT_MS)}


def make_engine(url: str) -> AsyncEngine:
    connect_args = {"timeout": 5, "server_settings": _TIMEOUTS}
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True, connect_args=connect_args)


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
