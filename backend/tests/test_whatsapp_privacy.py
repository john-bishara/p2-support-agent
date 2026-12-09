"""SA-11 and SA-12 (WhatsApp, simulated). At receipt the webhook looks up the customer and stores only:
the customer id, a keyed HMAC of the sender (never the phone number), and the text PII-masked. Session ids are a keyed
HMAC too, so nobody without the server secret can map a phone number to its session or its event rows."""

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from support_v2.channels.retry_worker import for_a_human
from support_v2.channels.whatsapp_webhook import sender_id, session_id_for, store_messages, whatsapp_key
from support_v2.core.config import Settings
from support_v2.db.models import Customer, WebhookEvent

A = "c-alice"
PHONE = "+49 151 1111 2222"
DIGITS = "4915111112222"
KEY = whatsapp_key(Settings(jwt_secret="whatsapp-privacy-test-secret-" + "x" * 16))  # pragma: allowlist secret


@pytest.fixture
async def alice(domain_factory) -> None:  # type: ignore[no-untyped-def]
    async with domain_factory() as s, s.begin():
        s.add(Customer(id=A, email="alice@example.test", phone=PHONE, name="Alice Example"))


async def _rows(factory) -> list[WebhookEvent]:  # type: ignore[no-untyped-def]
    async with factory() as s:
        return list((await s.execute(select(WebhookEvent).order_by(WebhookEvent.id))).scalars())


async def test_receipt_stores_customer_id_sender_hmac_and_masked_text_only(domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    text = "Hi, Alice Example here. Order 1001? Mail alice@example.test or call +49 151 1111 2222."
    await store_messages(domain_factory, [{"id": "wamid.p1", "from": DIGITS, "type": "text", "text": text}], KEY)
    [row] = await _rows(domain_factory)
    dumped = json.dumps(row.payload)
    for secret in (DIGITS, PHONE, "alice@example.test", "Alice Example", "Alice"):
        assert secret not in dumped, secret
    assert row.payload["customer_id"] == A and row.payload["sender"] == sender_id(DIGITS, KEY)
    assert "Order 1001?" in row.payload["text"] and "[EMAIL]" in row.payload["text"]
    assert "from" not in row.payload


async def test_an_unknown_sender_is_stored_without_a_customer(domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    await store_messages(domain_factory, [{"id": "wamid.p2", "from": "4900000000", "type": "text", "text": "hi"}], KEY)
    [row] = await _rows(domain_factory)
    assert row.payload["customer_id"] is None and "4900000000" not in json.dumps(row.payload)


async def test_a_too_long_text_is_not_stored(domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    await store_messages(domain_factory, [{"id": "wamid.p3", "from": DIGITS, "type": "text", "text": "x" * 4001}], KEY)
    [row] = await _rows(domain_factory)
    assert row.payload["too_long"] is True and row.payload["text"] == ""


def test_ids_are_keyed_hmacs() -> None:
    other = whatsapp_key(Settings(jwt_secret="another-server-secret-of-enough-length-x"))  # pragma: allowlist secret
    assert sender_id(DIGITS, KEY) != sender_id(DIGITS, other) and DIGITS not in sender_id(DIGITS, KEY)
    day = datetime.now(UTC).date().isoformat()
    session = session_id_for(sender_id(DIGITS, KEY), day, KEY)
    assert session.startswith("wa-") and session != session_id_for(sender_id(DIGITS, other), day, other)
    assert len(session) <= 64


def test_a_dead_event_keeps_the_keyed_sender_only() -> None:
    out = for_a_human({"id": "w", "type": "text", "text": "masked already", "sender": "abc", "customer_id": A})
    assert out == {"id": "w", "type": "text", "text": "masked already", "sender": "abc", "customer_id": A}


async def test_a_text_that_grows_past_the_cap_under_nfkc_is_stored_as_too_long(domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    await store_messages(
        domain_factory, [{"id": "wamid.p4", "from": DIGITS, "type": "text", "text": chr(0xFDFA) * 500}], KEY
    )
    [row] = await _rows(domain_factory)
    assert row.payload["too_long"] is True and row.payload["text"] == ""
