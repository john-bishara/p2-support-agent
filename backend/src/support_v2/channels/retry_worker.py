"""Webhook event state machine and retry worker.

An event row is stored BEFORE processing (`received`, due now). One attempt claims it atomically (a conditional
UPDATE, so the request's background task and the worker can never both run it), runs the channel's handler and ends:
- `processed`: the reply is stored and the message text/phone are dropped from the stored payload;
- `failed`: retried after 1, 4, 16, 64 s (the delay after attempt n is 4**(n-1) s);
- `dead` after attempt 5 (MAX_ATTEMPTS): kept for a human, with the text PII-masked and the sender as a hash only.
A claimed row gets a lease (`next_attempt_at` = now + LEASE_S): if the process dies mid-attempt, the worker picks the
row up again when the lease runs out. A claim never starts a sixth attempt: a row whose last attempt died is buried as
`dead` ("attempt_lost"). The final write is fenced on (status 'processing', attempts = n), so an attempt that outlived
its lease cannot overwrite a newer one ("superseded"). Delivery is at-least-once: if the final write fails after the
handler ran, the turn runs again after the lease. Retry timing uses real time, not the business clock.
"""

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.channels.turns import ChannelDeps
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.pii_masker import mask_text
from support_v2.db.models import WebhookEvent
from support_v2.domain.audit import record
from support_v2.domain.tx import SessionFactory, run_in_transaction

log = logging.getLogger("support_v2.retry_worker")

RETRY_DELAYS_S = (1, 4, 16, 64)  # after attempts 1..4
MAX_ATTEMPTS = 5
LEASE_S = 300
POLL_INTERVAL_S = 1.0
BATCH = 20
ACTIVE = ("received", "failed", "processing")


@dataclass(frozen=True)
class HandlerResult:
    reply: str | None
    error: str | None = None  # a short code, never message text
    retry: bool = False  # True: transient failure, try again later


Handler = Callable[[ChannelDeps, dict[str, Any]], Awaitable[HandlerResult]]
HANDLERS: dict[str, Handler] = {}  # channel -> handler; channels register themselves on import


def register(channel: str, handler: Handler) -> None:
    HANDLERS[channel] = handler


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(UTC)


async def attempt(deps: ChannelDeps, event_id: int, now: datetime | None = None) -> str:
    """Run one attempt for a due event. Returns its new status, or "skipped" if it was not due or already taken."""
    factory = deps.session_factory
    claimed = await run_in_transaction(factory, lambda s: _claim(s, event_id, _now(now)))
    if claimed is None:
        buried = await run_in_transaction(factory, lambda s: _bury(s, event_id, _now(now)))
        return "dead" if buried else "skipped"
    channel, payload, attempts = claimed
    handler = HANDLERS.get(channel)
    try:
        if handler is None:
            raise LookupError(f"no handler for channel {channel!r}")
        result = await handler(deps, payload)
    except Exception as exc:  # any crash is a transient failure: retried, then dead
        log.error("webhook event=%s attempt %d crashed: %s", event_id, attempts, type(exc).__name__)
        result = HandlerResult(None, type(exc).__name__, retry=True)
    return await run_in_transaction(factory, lambda s: _finish(s, event_id, attempts, payload, result, _now(now)))


async def _claim(session: AsyncSession, event_id: int, now: datetime) -> tuple[str, dict[str, Any], int] | None:
    stmt = (
        update(WebhookEvent)
        .where(WebhookEvent.id == event_id, WebhookEvent.status.in_(ACTIVE), WebhookEvent.next_attempt_at <= now)
        .where(WebhookEvent.attempts < MAX_ATTEMPTS)  # never a sixth attempt (see _bury)
        .values(status="processing", attempts=WebhookEvent.attempts + 1)
        .values(next_attempt_at=now + timedelta(seconds=LEASE_S))  # the lease
        .returning(WebhookEvent.channel, WebhookEvent.payload, WebhookEvent.attempts)
    )
    row = (await session.execute(stmt)).one_or_none()
    return None if row is None else (row[0], row[1], row[2])


async def _bury(session: AsyncSession, event_id: int, now: datetime) -> bool:
    """A due row that already used every attempt (its last attempt died with the process and the lease ran out)
    becomes `dead` without running again, so a message that kills the process cannot loop forever."""
    stmt = (
        update(WebhookEvent)
        .where(WebhookEvent.id == event_id, WebhookEvent.status.in_(ACTIVE), WebhookEvent.next_attempt_at <= now)
        .where(WebhookEvent.attempts >= MAX_ATTEMPTS)
        .values(status="dead", next_attempt_at=None, last_error=func.coalesce(WebhookEvent.last_error, "attempt_lost"))
        .returning(WebhookEvent.attempts, WebhookEvent.payload)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return False
    attempts, payload = row
    await session.execute(update(WebhookEvent).where(WebhookEvent.id == event_id).values(payload=for_a_human(payload)))
    record(session, "webhook.attempt", event_id=event_id, attempt=attempts, result="dead", error="attempt_lost")
    return True


async def _finish(
    session: AsyncSession, event_id: int, attempts: int, payload: dict[str, Any], result: HandlerResult, now: datetime
) -> str:
    values: dict[str, Any] = {"next_attempt_at": None}
    if not result.retry:
        status = "processed"
        values |= {"reply_masked": result.reply, "payload": _redacted(payload)}
    elif attempts >= MAX_ATTEMPTS:
        status = "dead"
        values["payload"] = for_a_human(payload)
    else:
        status = "failed"
        values["next_attempt_at"] = now + timedelta(seconds=RETRY_DELAYS_S[attempts - 1])
    # Fenced: only the claim that is still current may write (an attempt that outlived its lease and was re-claimed
    # must not overwrite the newer attempt's result).
    fence = (WebhookEvent.id == event_id, WebhookEvent.status == "processing", WebhookEvent.attempts == attempts)
    stmt = update(WebhookEvent).where(*fence).values(status=status, last_error=result.error, **values)
    if (await session.execute(stmt.returning(WebhookEvent.id))).scalar_one_or_none() is None:
        log.warning("webhook event=%s attempt %d superseded by a newer claim; result dropped", event_id, attempts)
        return "superseded"
    record(session, "webhook.attempt", event_id=event_id, attempt=attempts, result=status, error=result.error)
    return status


def for_a_human(payload: dict[str, Any]) -> dict[str, Any]:
    """A dead event is kept so a person can follow up, but not as raw personal data: the text is PII-masked (as in
    `messages`) and the sender's number is replaced by a hash prefix (enough to match repeated failures)."""
    out = {k: v for k, v in payload.items() if k not in ("from", "text")}
    if "text" in payload:
        out["text"] = mask_text(str(payload["text"])[:MAX_INPUT_CHARS], []).text
    if "from" in payload:
        out["sender_hash"] = hashlib.sha256(str(payload["from"]).encode()).hexdigest()[:20]
    return out


def _redacted(payload: dict[str, Any]) -> dict[str, Any]:
    """After processing, keep only what is needed to recognise the event: no phone number, no text."""
    return {"redacted": True, "type": payload.get("type")}


async def due_ids(factory: SessionFactory, now: datetime, limit: int = BATCH) -> list[int]:
    async def query(session: AsyncSession) -> list[int]:
        stmt = (
            select(WebhookEvent.id)
            .where(WebhookEvent.status.in_(ACTIVE), WebhookEvent.next_attempt_at <= now)
            .order_by(WebhookEvent.next_attempt_at, WebhookEvent.id)
            .limit(limit)
        )
        return list((await session.execute(stmt)).scalars())

    return await run_in_transaction(factory, query)


async def run_due(deps: ChannelDeps, now: datetime | None = None) -> list[tuple[int, str]]:
    """One worker pass: attempt every due event once. Returns (event id, new status) for events it ran."""
    at = _now(now)
    results = []
    for event_id in await due_ids(deps.session_factory, at):
        status = await attempt(deps, event_id, now)
        if status != "skipped":
            results.append((event_id, status))
    return results


async def run_forever(deps: ChannelDeps, interval_s: float = POLL_INTERVAL_S) -> None:
    """The lifespan's background task. A failing pass is logged and the loop goes on (cancelled at shutdown)."""
    while True:
        try:
            await run_due(deps)
        except Exception as exc:
            log.error("retry worker pass failed: %s", type(exc).__name__)
        await asyncio.sleep(interval_s)
