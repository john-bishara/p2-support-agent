"""Audit trail for automated actions: event name, ids and result. Never PII, never token plaintext.

The audit ROW is part of the caller's transaction (it commits or rolls back with the action). The LOG LINE is
written only after that transaction commits, so logs never claim an action that was rolled back.
"""

import logging
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from support_v2.db.models import AuditLog

log = logging.getLogger("support_v2.audit")

AuditValue = str | int | None | dict[str, int]  # dict: counts by kind (chat.turn guardrails, tools)
_PENDING = "audit_pending_log_lines"


def record(session: AsyncSession, event_name: str, **detail: AuditValue) -> None:
    """Add an audit row to the caller's transaction; log it once the transaction has committed."""
    session.add(AuditLog(event=event_name, detail=dict(detail)))
    info = session.sync_session.info
    if _PENDING not in info:
        info[_PENDING] = []
        event.listen(session.sync_session, "after_commit", _flush_logs)
        event.listen(session.sync_session, "after_rollback", _drop_logs)
    info[_PENDING].append((event_name, detail))


def _flush_logs(sync_session: Session) -> None:
    pending: list[tuple[str, dict[str, Any]]] = sync_session.info.get(_PENDING, [])
    for event_name, detail in pending:
        log.info("audit %s %s", event_name, detail)
    pending.clear()


def _drop_logs(sync_session: Session) -> None:
    sync_session.info.get(_PENDING, []).clear()
