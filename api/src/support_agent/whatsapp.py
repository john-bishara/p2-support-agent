"""WhatsApp Business Cloud API (Meta) channel adapter: inbound webhook -> the existing pipeline -> an approved reply.

Offline and mocked: no Meta account, no access token, no network call. What it does:
- GET handshake (hub.mode / hub.verify_token / hub.challenge) for webhook registration.
- POST: verifies X-Hub-Signature-256 (HMAC-SHA256 of the RAW body with the app secret, constant-time compare) and
  fails closed when no secret is configured.
- Idempotency: Meta retries deliveries, so every WhatsApp message is stored once in the jobs table (jobs.py, key =
  the wamid) before processing; a repeat delivery is acknowledged and not stored or processed again.
- Sender resolution: the WhatsApp number is matched against the shop's customer phone numbers. Only a matched
  customer gets order data (the pipeline's ownership check); the number itself never reaches the model.
- Status callbacks are ignored; non-text messages (images, audio, locations ...) go to a human.
- Outbound: nothing is sent. An approved reply gets the Cloud API request body it WOULD send, but only inside
  WhatsApp's 24-hour customer-service window; outside it a pre-approved template is required, so no free-form payload
  is produced (fail closed).
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

SIGNATURE_HEADER = "X-Hub-Signature-256"
CUSTOMER_SERVICE_WINDOW = timedelta(hours=24)
MAX_BODY_BYTES = 256 * 1024
_NAME_UNSAFE = re.compile(r"[\r\n<>@{}\[\]€%$0-9]")
_DE_WORDS = {"ich", "und", "nicht", "meine", "meiner", "mein", "bestellung", "bitte", "hallo", "danke", "wann",
             "wo", "ist", "der", "die", "das", "sie", "ihr", "mit", "zurück", "zurueck", "kommt", "paket", "gibt",
             "können", "koennen", "habe", "wie", "lange", "garantie", "rücksendung", "versand"}
_EN_WORDS = {"i", "and", "not", "my", "order", "please", "hello", "hi", "thanks", "when", "where", "is", "the",
             "you", "your", "with", "return", "parcel", "can", "have", "how", "long", "warranty", "shipping"}


def verify_signature(raw_body: bytes, header_value: str | None, app_secret: str) -> bool:
    """True only for a well-formed `sha256=<hex>` header that matches HMAC-SHA256(app_secret, raw_body)."""
    if not app_secret or not header_value or not header_value.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header_value.removeprefix("sha256=").strip().lower())


def sign(raw_body: bytes, app_secret: str) -> str:
    """The header value Meta would send (used by the local simulator and the tests)."""
    return "sha256=" + hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def internal_id(wamid: str) -> str:
    """Deterministic internal message id for a WhatsApp message id (recordings are keyed by it)."""
    return "wa-" + hashlib.sha256(wamid.encode("utf-8")).hexdigest()[:12]


def digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def detect_language(text: str) -> str:
    """WhatsApp carries no language field: a small DE/EN stop-word vote (ties and unknown -> de, the shop's
    default). Umlauts count for German."""
    words = re.findall(r"[a-zäöüß]+", text.lower())
    de = sum(w in _DE_WORDS for w in words) + 2 * len(re.findall(r"[äöüß]", text.lower()))
    en = sum(w in _EN_WORDS for w in words)
    return "en" if en > de else "de"


def safe_display_name(name: str) -> str:
    """The WhatsApp profile name is chosen by the sender: strip what the outbox/send path must never carry."""
    cleaned = _NAME_UNSAFE.sub("", name or "").strip()[:120]
    return cleaned or "WhatsApp customer"


@dataclass(frozen=True)
class InboundMessage:
    wamid: str
    wa_id: str
    profile_name: str
    timestamp: datetime
    type: str
    text: str


def parse_webhook(payload: Any) -> tuple[list[InboundMessage], int]:
    """Extract inbound messages from a Cloud API webhook body. Returns (messages, ignored_status_updates).
    Anything that is not the documented `whatsapp_business_account` shape yields no messages."""
    out: list[InboundMessage] = []
    statuses = 0
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return out, statuses
    for entry in payload.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            value = (change or {}).get("value") or {}
            if not isinstance(value, dict):
                continue
            statuses += len(value.get("statuses") or [])
            names = {str(c.get("wa_id", "")): str((c.get("profile") or {}).get("name", ""))
                     for c in value.get("contacts") or [] if isinstance(c, dict)}
            for m in value.get("messages") or []:
                if not isinstance(m, dict) or not m.get("id") or not m.get("from"):
                    continue
                try:
                    ts = datetime.fromtimestamp(int(m.get("timestamp", 0)), tz=UTC)
                except (TypeError, ValueError, OverflowError, OSError):
                    ts = datetime.fromtimestamp(0, tz=UTC)
                mtype = str(m.get("type", "unknown"))
                text = str((m.get("text") or {}).get("body", "")) if mtype == "text" else ""
                out.append(InboundMessage(str(m["id"])[:200], digits(str(m["from"]))[:20],
                                          names.get(str(m["from"]), ""), ts, mtype, text[:4096]))
    return out, statuses


def to_pipeline_message(msg: InboundMessage, customers_by_phone: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Map an inbound WhatsApp message to the pipeline's message dict. A number that matches a shop customer gets
    that customer's name and email (so the ownership check can pass); an unknown number gets no email, so any
    order lookup is withheld and the message goes to a human."""
    customer = customers_by_phone.get(msg.wa_id)
    return {
        "id": internal_id(msg.wamid),
        "received_at": msg.timestamp.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "channel": "whatsapp",
        "language": detect_language(msg.text),
        "from_name": customer["name"] if customer else safe_display_name(msg.profile_name),
        "from_email": customer["email"] if customer else "",
        "subject": "WhatsApp-Nachricht" if detect_language(msg.text) == "de" else "WhatsApp message",
        "body": msg.text,
        "channel_meta": {"channel": "whatsapp", "wamid": msg.wamid, "wa_id": msg.wa_id,
                         "sender_verified": customer is not None},
    }


def window_open(received_at: str | None, now: datetime | None = None) -> bool:
    """WhatsApp's customer-service window: free-form replies only within 24 h of the customer's last message."""
    if not received_at:
        return False
    try:
        ts = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - ts <= CUSTOMER_SERVICE_WINDOW


def outbound_payload(record: dict[str, Any], reply_text: str, now: datetime | None = None) -> dict[str, Any]:
    """The Cloud API request body an external sender would POST for an APPROVED reply (nothing is sent here).
    Outside the 24-hour window no free-form payload is produced."""
    meta = record.get("channel_meta") or {}
    if not window_open(record.get("received_at"), now):
        return {"allowed": False, "reason": "outside the WhatsApp 24-hour customer-service window: a pre-approved "
                                            "message template is required (not implemented); send manually"}
    return {"allowed": True, "request": {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": meta.get("wa_id", ""),
        "context": {"message_id": meta.get("wamid", "")},
        "type": "text", "text": {"preview_url": False, "body": reply_text[:4096]}}}
