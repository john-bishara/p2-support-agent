"""Intercom webhook receiver: TO BE WRITTEN BY HAND (John). The failing tests in tests/test_intercom_webhook.py
(marker `handwritten`) describe exactly what it must do. Run them with:
    uv run --project api python -m pytest api/tests/test_intercom_webhook.py -m handwritten

The endpoint POST /api/channels/intercom/webhook (app.py) already checks that INTERCOM_CLIENT_SECRET is set and the
body is at most MAX_BODY_BYTES, then calls handle() below in a worker thread and returns its (status, body) as JSON.
A NotImplementedError becomes "501 not written yet".

What handle() must do, in this order:

1. VERIFY THE SIGNATURE (before reading anything else).
   Intercom sends the header X-Hub-Signature: "sha1=" + hex(HMAC-SHA1(key=client secret, msg=raw body)).
   - Compute the HMAC over the RAW bytes (not re-encoded JSON), compare with hmac.compare_digest.
   - Missing / malformed / wrong signature: audit "intercom_signature_rejected" {"bytes": len(raw_body)} and return
     (401, {"detail": "invalid signature"}). Store nothing.
   Example to compare with: whatsapp.verify_signature (same idea, SHA-256). intercom.sign() makes valid headers.

2. RECEIVE (parse).
   - Not valid JSON: (400, {"detail": "invalid JSON"}).
   - Only topic "conversation.user.created" is handled. Any other topic (e.g. "ping"): audit "intercom_webhook"
     {"topic": ..., "ignored": True} and return (200, {"ignored": topic}). Intercom must get a 200 or it retries.
   - The conversation is payload["data"]["item"]: id = item["id"]; the customer text is item["source"]["body"]
     (HTML: strip the tags, unescape entities, keep paragraphs as line breaks); the author is
     item["source"]["author"] (name, email); item["source"]["subject"] may be empty.

3. STORE (once).
   - Build the pipeline message dict:
       {"id": "ic-<conversation id>", "received_at": <item created_at as ISO-8601 UTC, e.g. "2026-12-01T10:00:00Z">,
        "channel": "intercom", "language": whatsapp.detect_language(text), "from_name": ..., "from_email": ...,
        "subject": subject or "Intercom conversation", "body": text,
        "channel_meta": {"channel": "intercom", "conversation_id": <id as string>, "sender_verified": False}}
     sender_verified stays False: Intercom passes on whatever e-mail the visitor typed. CAUTION: the order-ownership
     check matches on this e-mail only, so a visitor who types another customer's address could get that customer's
     order details into a draft (a person still reviews it, and the note is internal). Before going live, turn on
     Intercom identity verification or withhold order data when sender_verified is False.
   - Intercom retries deliveries. Call pipeline.db.claim_channel_event("intercom", <conversation id>, <message id>);
     if it returns False the conversation was already handled: return (200, {"duplicate": True}).

4. CALL THE PIPELINE.
   - record = pipeline.ingest([message])[0]. This drafts a reply and holds it for a person to approve; nothing is
     written back to Intercom until a logged-in human approves (app.py write_back()).

5. LOG.
   - audit "intercom_webhook" {"conversation_id": ..., "message_id": ..., "status": record["status"]}. Never log the
     message text, name or e-mail (the audit log holds ids and outcomes only).
   - Return (200, {"message_id": record["id"], "status": record["status"]}).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .pipeline import Pipeline

MAX_BODY_BYTES = 256 * 1024
TOPIC = "conversation.user.created"


def handle(raw_body: bytes, signature: str | None, pipeline: Pipeline,
           client_secret: str) -> tuple[int, dict[str, Any]]:
    """Verify, parse, store once, run the pipeline, log. Returns (HTTP status, JSON body). See the module docstring."""
    raise NotImplementedError("written by hand: see the comment block at the top of this file")
