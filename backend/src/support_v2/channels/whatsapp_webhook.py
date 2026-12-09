"""SIMULATED WhatsApp channel: `POST /api/v1/webhooks/whatsapp` (Meta Cloud API webhook shape). Nothing is sent.

- Signature: `X-Hub-Signature-256` must be `sha256=` + HMAC-SHA256(P2V2_WHATSAPP_APP_SECRET, raw body), compared with
  `hmac.compare_digest`. No secret configured -> 503 (fail closed); bad or missing signature -> 401.
- Each message is stored as a `webhook_events` row BEFORE processing; the unique (channel, external_id) makes a
  repeated delivery a no-op ("duplicates"). Processing runs after the response; failures go to the retry worker.
- At receipt (SA-12) the sender's digits are matched against the seeded customer phones and the row stores only the
  customer id, the sender as a keyed HMAC (`sender_id`, SA-11) and the text PII-masked (names of that customer
  included): never the phone number or the raw text. Unknown sender, non-text message or a too-long text get a fixed
  reply and no graph run. The reply is stored on the event (masked), never sent.
- Storing fails closed: a database error, or the customer's name not readable for the masker, gives 503 (nothing is
  stored unmasked; Meta delivers again), and the log holds the exception type only (its text holds the SQL parameters).
- Session: one per sender per UTC day of receipt (`session_id_for`, a keyed HMAC). A retried delivery replaces its own
  stored turn (messages.turn_ref), so the history never holds a message twice.
- `POST /api/v1/webhooks/whatsapp/simulate` (P2V2_DEMO_LOGIN=1 only): the demo UI's simulator; it builds the message
  for a synthetic customer server-side and runs it through the same store-and-process path.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.agent.replies import error_text, guess_lang, reply_text
from support_v2.api.deps import limit_demo_address
from support_v2.channels.retry_worker import HandlerResult, attempt, register
from support_v2.channels.turns import ChannelDeps, NamesUnavailable, customer_names, run_channel_turn
from support_v2.core.config import Settings
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.pii_masker import mask_text
from support_v2.core.text_normalize import clean_text
from support_v2.db.models import Customer, WebhookEvent
from support_v2.domain.tx import DatabaseBusyError, OutcomeUnknownError, SessionFactory, run_in_transaction

router = APIRouter(prefix="/api/v1/webhooks/whatsapp", tags=["whatsapp (simulated)"])
log = logging.getLogger("support_v2.whatsapp")

CHANNEL = "whatsapp"
SIGNATURE_PREFIX = "sha256="
MAX_BODY_BYTES = 256 * 1024
MAX_EXTERNAL_ID = 128  # webhook_events.external_id
# Storing failed: nothing was stored (or the outcome is unknown), so 503 and Meta delivers again. A DB error's text
# holds the SQL parameters (the sender's digits), so only its type is logged.
_STORE_ERRORS = (SQLAlchemyError, DatabaseBusyError, OutcomeUnknownError, NamesUnavailable, OSError)


def signature_for(raw_body: bytes, secret: str) -> str:
    return SIGNATURE_PREFIX + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()


def verify_signature(raw_body: bytes, header: str | None, secret: str) -> bool:
    if not secret or not header or not header.startswith(SIGNATURE_PREFIX):
        return False
    return hmac.compare_digest(signature_for(raw_body, secret).encode(), header.strip().lower().encode())


def digits(phone: str) -> str:
    return re.sub(r"\D", "", phone)


def whatsapp_key(settings: Settings) -> bytes:
    """The HMAC key for sender and session ids (SA-11), derived from the server secret: stable across restarts, and
    without the secret nobody can test which phone number a stored id belongs to."""
    return hmac.new(settings.jwt_secret.encode(), b"p2v2 whatsapp sender v1", hashlib.sha256).digest()


def sender_id(phone_digits: str, key: bytes) -> str:
    return hmac.new(key, phone_digits.encode(), hashlib.sha256).hexdigest()[:32]


def session_id_for(sender: str, day: str, key: bytes) -> str:
    """One chat session per sender per UTC day (`day` = the ISO date the message was received), so the 24 h token
    budget and its latch never bind a phone for longer than a day. `sender` is `sender_id` (never the number)."""
    return "wa-" + hmac.new(key, f"{sender}:{day}".encode(), hashlib.sha256).hexdigest()[:32]


def parse_messages(payload: Any) -> list[dict[str, Any]]:
    """Inbound messages of a `whatsapp_business_account` webhook as `{id, from, type, text}`. Status callbacks and
    anything malformed are ignored. Text is not truncated (an over-long text is refused later, never cut)."""
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return []
    out = []
    for entry in _items(payload, "entry"):
        for change in _items(entry, "changes"):
            value = change.get("value") if isinstance(change, dict) else None
            out += [m for m in map(_message, _items(value, "messages")) if m is not None]
    return out


def _items(parent: Any, key: str) -> list[Any]:
    items = parent.get(key) if isinstance(parent, dict) else None
    return items if isinstance(items, list) else []


def _message(m: Any) -> dict[str, Any] | None:
    if not isinstance(m, dict) or not m.get("id") or not m.get("from"):
        return None
    if len(str(m["id"])) > MAX_EXTERNAL_ID:
        log.warning("whatsapp message skipped: id longer than %d characters", MAX_EXTERNAL_ID)
        return None
    kind = str(m.get("type", "unknown"))
    body = m.get("text")
    text = body.get("body", "") if kind == "text" and isinstance(body, dict) else ""
    return {"id": str(m["id"]), "from": digits(str(m["from"])), "type": kind, "text": str(text)}


# --- storing ---------------------------------------------------------------------------------------------------------
async def at_receipt(factory: SessionFactory, message: dict[str, Any], key: bytes) -> dict[str, Any]:
    """What is stored for one inbound message (SA-12): no phone number, no raw text."""
    phone = str(message.get("from", ""))
    customer_id = await customer_for_phone(factory, phone)
    text, too_long = str(message.get("text", "")), False
    if message.get("type") != "text":
        text = ""
    elif len(text) > MAX_INPUT_CHARS or len(clean_text(text)) > MAX_INPUT_CHARS:  # NFKC can grow a text
        text, too_long = "", True
    else:
        names = list(await customer_names(factory, customer_id)) if customer_id else []
        text = mask_text(clean_text(text), names).text
    return {"id": message["id"], "type": message.get("type"), "text": text, "too_long": too_long,
            "customer_id": customer_id, "sender": sender_id(phone, key)}  # fmt: skip


async def store_messages(factory: SessionFactory, messages: list[dict[str, Any]], key: bytes) -> list[int]:
    """Insert one row per message (ON CONFLICT DO NOTHING). Returns the ids of the NEW rows only."""
    if not messages:
        return []
    now = datetime.now(UTC)
    prepared = [await at_receipt(factory, m, key) for m in messages]

    async def write(session: AsyncSession) -> list[int]:
        day = now.date().isoformat()  # fixed at receipt: a retry after midnight stays in the same session
        rows = [
            {"channel": CHANNEL, "external_id": m["id"], "payload": {**m, "day": day}, "status": "received",
             "next_attempt_at": now}
            for m in prepared
        ]  # fmt: skip
        stmt = insert(WebhookEvent).values(rows).on_conflict_do_nothing().returning(WebhookEvent.id)
        return list((await session.execute(stmt)).scalars())

    return await run_in_transaction(factory, write)


async def process_new(deps: ChannelDeps, event_ids: list[int]) -> None:
    """First attempt for freshly stored events (runs after the HTTP response)."""
    for event_id in event_ids:
        try:
            await attempt(deps, event_id)
        except Exception as exc:  # the row stays due; the retry worker picks it up
            log.error("whatsapp event=%s first attempt not run: %s", event_id, type(exc).__name__)


# --- one attempt (registered with the retry worker) -------------------------------------------------------------------
async def handle_message(deps: ChannelDeps, message: dict[str, Any]) -> HandlerResult:
    text = str(message.get("text", ""))  # masked at receipt
    if message.get("type") != "text":
        return HandlerResult(reply_text("whatsapp_unsupported", guess_lang(text)), "unsupported_type")
    if message.get("too_long"):
        return HandlerResult(error_text("input_too_long"), "input_too_long")
    customer_id = message.get("customer_id")
    if not isinstance(customer_id, str) or not customer_id:
        return HandlerResult(reply_text("whatsapp_unknown_sender", guess_lang(text)), "unknown_sender")
    day = str(message.get("day") or datetime.now(UTC).date().isoformat())
    session_id = session_id_for(str(message.get("sender", "")), day, whatsapp_key(deps.settings))
    turn_ref = f"{CHANNEL}:{message.get('id', '')}"  # a retry of this delivery replaces its stored rows
    summary = await run_channel_turn(deps, CHANNEL, customer_id, session_id, text, turn_ref=turn_ref)
    if summary.status == "error":  # model/Redis/DB trouble: try again later
        return HandlerResult(None, f"turn_error:{summary.error_code or 'internal'}", retry=True)
    if summary.status == "refused" or not summary.reply:  # rate limit, token budget: no reply text, the refusal is it
        code = summary.error_code or "internal"
        return HandlerResult(error_text(code), code)
    return HandlerResult(summary.reply, None)


register(CHANNEL, handle_message)


async def customer_for_phone(factory: SessionFactory, phone_digits: str) -> str | None:
    """The customer whose seeded phone has exactly these digits; None if none or ambiguous."""
    if not phone_digits:
        return None

    async def query(session: AsyncSession) -> list[str]:
        stmt = select(Customer.id).where(func.regexp_replace(Customer.phone, "[^0-9]", "", "g") == phone_digits)
        return list((await session.execute(stmt.limit(2))).scalars())

    ids = await run_in_transaction(factory, query)
    return ids[0] if len(ids) == 1 else None


# --- HTTP ------------------------------------------------------------------------------------------------------------
def _deps(request: Request) -> ChannelDeps:
    deps: ChannelDeps = request.app.state.channel
    return deps


async def _store_or_503(deps: ChannelDeps, messages: list[dict[str, Any]]) -> list[int]:
    try:
        return await store_messages(deps.session_factory, messages, whatsapp_key(deps.settings))
    except _STORE_ERRORS as exc:
        log.error("whatsapp messages not stored: %s", type(exc).__name__)
        raise HTTPException(503, "temporarily unavailable, try again later") from None


async def _read_body(request: Request) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(413, "body too large")
    return body


@router.post("")
async def receive(
    request: Request,
    background: BackgroundTasks,
    deps: Annotated[ChannelDeps, Depends(_deps)],
    x_hub_signature_256: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    secret = deps.settings.whatsapp_app_secret
    if not secret:
        raise HTTPException(503, "whatsapp webhook disabled: set P2V2_WHATSAPP_APP_SECRET")
    body = await _read_body(request)
    if not verify_signature(body, x_hub_signature_256, secret):
        raise HTTPException(401, "invalid signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "body is not JSON") from None
    messages = parse_messages(payload)
    new_ids = await _store_or_503(deps, messages)
    if new_ids:
        background.add_task(process_new, deps, new_ids)
    duplicates = len(messages) - len(new_ids)
    return {"received": len(messages), "new": len(new_ids), "duplicates": duplicates, "simulated": True}


class SimulatedMessage(BaseModel):
    customer_id: str = Field(min_length=1, max_length=32)
    text: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)  # SA-20


@router.post("/simulate")
async def simulate(
    message: SimulatedMessage, request: Request, deps: Annotated[ChannelDeps, Depends(_deps)]
) -> dict[str, Any]:
    if not deps.settings.demo_login:
        raise HTTPException(404, "not found")
    await limit_demo_address(request)  # SA-20 (after the 404: no Redis write for a disabled route)
    phone = await _phone_of(deps.session_factory, message.customer_id)
    if phone is None:
        raise HTTPException(404, "unknown demo customer or no phone on file")
    wamid = "wamid.sim-" + secrets.token_hex(8)
    [event_id] = await _store_or_503(deps, [{"id": wamid, "from": digits(phone), "type": "text", "text": message.text}])
    status = await attempt(deps, event_id)
    reply = await _reply_of(deps.session_factory, event_id)
    return {"simulated": True, "event_id": event_id, "status": status, "reply": reply}


async def _phone_of(factory: SessionFactory, customer_id: str) -> str | None:
    async def query(session: AsyncSession) -> str | None:
        return (await session.execute(select(Customer.phone).where(Customer.id == customer_id))).scalar_one_or_none()

    return await run_in_transaction(factory, query)


async def _reply_of(factory: SessionFactory, event_id: int) -> str | None:
    async def query(session: AsyncSession) -> str | None:
        stmt = select(WebhookEvent.reply_masked).where(WebhookEvent.id == event_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    return await run_in_transaction(factory, query)
