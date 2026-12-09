"""Admin API (a named approver token, fails closed like the approvals API): reject a pending refund, reissue a lost
approval token, review or reverse a refund the rules approved on their own (SA-19), and read the SIMULATED approval
outbox (one hash-only JSON notice per refund in
`P2V2_APPROVAL_OUTBOX_DIR`). Every action records the approver (SA-03).

A reissued token goes only to the notifier (the simulated admin e-mail), never into the HTTP response.
"""

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.agent.notifier import ApprovalNotifier
from support_v2.api.deps import get_notifier, get_session_factory, get_settings
from support_v2.api.v1.approvals import Approver, require_approver
from support_v2.channels.push import publish_decision
from support_v2.core.config import Settings
from support_v2.domain.audit import record
from support_v2.domain.refund_admin import (
    AdminResult,
    mark_reviewed,
    reissue_token,
    reject_refund,
    reverse_refund,
    review_queue,
)
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])
log = logging.getLogger("support_v2.admin")

MAX_OUTBOX_NOTICES = 200
NOTIFY_TIMEOUT_S = 10.0


_CONFLICTS = {
    "not_pending": "refund is not pending approval",
    "not_automatic": "only a refund the rules approved on their own can be reviewed or reversed",
    "already_reviewed": "refund already reviewed",
    "already_reversed": "refund already reversed",
}


def _raise_for(result: AdminResult) -> None:
    if result.status == "not_found":
        raise HTTPException(404, "refund not found")
    if result.status in _CONFLICTS:
        raise HTTPException(409, _CONFLICTS[result.status])


async def _guarded(call: Any) -> AdminResult:
    try:
        result: AdminResult = await call
    except OutcomeUnknownError:
        raise HTTPException(503, "outcome unknown: check the refund state before retrying") from None
    except DatabaseBusyError:
        raise HTTPException(503, "database busy: retry in a moment", headers={"Retry-After": "2"}) from None
    _raise_for(result)
    return result


@router.post("/refunds/{refund_id}/reject")
async def reject(
    refund_id: int,
    request: Request,
    approver: Annotated[Approver, Depends(require_approver)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, object]:
    result = await _guarded(reject_refund(factory, refund_id, datetime.now(UTC), approver.approver_id))
    await publish_decision(request, result.session_id, result.refund_id, result.order_id, "rejected")
    return {"status": "rejected", "refund_id": result.refund_id}


@router.get("/refunds/review")
async def refunds_to_review(
    approver: Annotated[Approver, Depends(require_approver)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> list[dict[str, object]]:
    """SA-19: refunds the rules approved on their own, waiting for a human to confirm them."""
    try:
        return await review_queue(factory)
    except (OutcomeUnknownError, DatabaseBusyError):
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None


@router.post("/refunds/{refund_id}/reviewed")
async def reviewed(
    refund_id: int,
    approver: Annotated[Approver, Depends(require_approver)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, object]:
    result = await _guarded(mark_reviewed(factory, refund_id, datetime.now(UTC), approver.approver_id))
    return {"status": "reviewed", "refund_id": result.refund_id}


@router.post("/refunds/{refund_id}/reverse")
async def reverse(
    refund_id: int,
    approver: Annotated[Approver, Depends(require_approver)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> dict[str, object]:
    """SA-19: reverse a refund the rules approved on their own (409 for any other refund). Audited with the approver.
    No live push: the chat that was told "Refund recorded" is not notified (docs/v2/SIDE-EFFECTS.md)."""
    result = await _guarded(reverse_refund(factory, refund_id, datetime.now(UTC), approver.approver_id))
    return {"status": "reversed", "refund_id": result.refund_id}


@router.post("/refunds/{refund_id}/reissue")
async def reissue(
    refund_id: int,
    approver: Annotated[Approver, Depends(require_approver)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
    notifier: Annotated[ApprovalNotifier, Depends(get_notifier)],
) -> dict[str, object]:
    # Real UTC time: token lifetimes never use the business clock.
    result = await _guarded(reissue_token(factory, refund_id, datetime.now(UTC), approver.approver_id))
    if not (result.token and result.order_id is not None and result.amount_cents is not None and result.expires_at):
        raise RuntimeError("reissue returned no token")  # unreachable: "reissued" always carries them
    try:
        await asyncio.wait_for(
            notifier.notify(result.refund_id, result.order_id, result.amount_cents, result.token), NOTIFY_TIMEOUT_S
        )
    except Exception as exc:  # the old tokens are spent; a second reissue sends a fresh one
        log.error("reissue refund=%s: notice failed: %s", refund_id, type(exc).__name__)
        raise HTTPException(503, "token reissued but the notice failed: reissue again") from None
    return {"status": "reissued", "refund_id": result.refund_id, "expires_at": result.expires_at.isoformat()}


@router.get("/outbox")
async def outbox(
    approver: Annotated[Approver, Depends(require_approver)],
    settings: Annotated[Settings, Depends(get_settings)],
    factory: Annotated[SessionFactory, Depends(get_session_factory)],
) -> list[dict[str, Any]]:
    """The simulated notices: order, amount and the token's SHA-256 only (SA-03; the plaintext token is in the
    approver's mailbox, which no endpoint serves). Every read is audited with the reader (count only)."""
    notices = await asyncio.to_thread(_read_outbox, settings.approval_outbox_dir)

    async def audit(session: AsyncSession) -> None:
        record(session, "admin.outbox_read", count=len(notices), actor=approver.approver_id)

    try:
        await run_in_transaction(factory, audit)
    except (OutcomeUnknownError, DatabaseBusyError):  # an unaudited read is refused, not served
        raise HTTPException(503, "database unavailable: retry in a moment", headers={"Retry-After": "2"}) from None
    return notices


def _read_outbox(directory: Path) -> list[dict[str, Any]]:
    """Every readable `<ledger_id>.json` notice, by ledger id. Other or broken files are skipped."""
    if not directory.is_dir():
        return []
    notices = []
    for path in sorted(directory.glob("*.json"))[:MAX_OUTBOX_NOTICES]:
        try:
            notice = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(notice, dict) and isinstance(notice.get("ledger_id"), int):
            notice.pop("token", None)  # a notice written before SA-03 still holds a live token: never served
            notices.append(notice)
    return sorted(notices, key=lambda n: n["ledger_id"])
