"""Task 3 review: audit rows live in the transaction; audit LOG lines appear only after commit."""

import logging

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from support_v2.db.models import AuditLog
from support_v2.domain.audit import record


async def test_log_line_only_after_commit(
    domain_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="support_v2.audit")
    async with domain_factory() as s:
        async with s.begin():
            record(s, "test.event", order_id="o-1", result="ok")
            await s.flush()
            assert "test.event" not in caplog.text  # flushed, not committed yet
        assert "audit test.event" in caplog.text


async def test_rollback_writes_no_row_and_no_log(
    domain_factory: async_sessionmaker[AsyncSession], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="support_v2.audit")
    with pytest.raises(RuntimeError):
        async with domain_factory() as s, s.begin():
            record(s, "test.rolled_back", result="ok")
            await s.flush()
            raise RuntimeError("boom")
    async with domain_factory() as s:
        assert (await s.execute(select(func.count()).select_from(AuditLog))).scalar_one() == 0
    assert "test.rolled_back" not in caplog.text
