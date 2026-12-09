"""Task 10: SIMULATED WhatsApp webhook. Signature check, store-before-process, dedupe, retry with backoff, dead letter.

The reply is stored on the webhook event (masked), never sent. Real Postgres and Redis; offline template model.
"""

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import APP_JWT_SECRET, APP_WHATSAPP_SECRET
from fastapi.testclient import TestClient
from sqlalchemy import select

from support_v2.agent.replies import error_text, reply_text
from support_v2.agent.template_model import TemplateChatModel
from support_v2.channels.retry_worker import MAX_ATTEMPTS, RETRY_DELAYS_S, run_due
from support_v2.channels.whatsapp_webhook import whatsapp_key
from support_v2.core.config import Settings
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.db.models import AuditLog, Customer, Message, Order, WebhookEvent

URL = "/api/v1/webhooks/whatsapp"
A = "c-alice"
PHONE = "+49 151 1111 2222"
DIGITS = "4915111112222"
KEY = whatsapp_key(Settings(jwt_secret=APP_JWT_SECRET))  # the app's key for sender and session ids (SA-11)


class FailingModel(TemplateChatModel):
    """Fails the first `failures` model calls (a transient outage), then answers like the template model."""

    def __init__(self, failures: int) -> None:
        self.failures = failures

    async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("model temporarily down")
        async for event in super().stream(*args, **kwargs):
            yield event


def message(
    wamid: str, sender: str = DIGITS, text: str = "Where is my order 1001?", kind: str = "text"
) -> dict[str, Any]:
    msg: dict[str, Any] = {"from": sender, "id": wamid, "timestamp": "1764583200", "type": kind}
    if kind == "text":
        msg["text"] = {"body": text}
    return msg


def payload(*messages: dict[str, Any], statuses: int = 0) -> dict[str, Any]:
    value: dict[str, Any] = {"messaging_product": "whatsapp", "messages": list(messages)}
    if statuses:
        value["statuses"] = [{"id": f"st-{i}", "status": "delivered"} for i in range(statuses)]
    changes = [{"field": "messages", "value": value}]
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": changes}]}


def sign(body: bytes, secret: str = APP_WHATSAPP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post(client: TestClient, data: dict[str, Any] | bytes, signature: str | None = None) -> Any:
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": signature or sign(body)}
    return client.post(URL, content=body, headers=headers)


@pytest.fixture
async def alice(domain_factory) -> None:  # type: ignore[no-untyped-def]
    async with domain_factory() as s, s.begin():
        s.add(Customer(id=A, email="alice@example.test", phone=PHONE))
        await s.flush()
        s.add(Order(id="1001", customer_id=A, status="shipped", amount_cents=4250, delivered_at=None))


async def events(factory) -> list[WebhookEvent]:  # type: ignore[no-untyped-def]
    async with factory() as s:
        return list((await s.execute(select(WebhookEvent).order_by(WebhookEvent.id))).scalars())


async def messages(factory) -> list[Message]:  # type: ignore[no-untyped-def]
    async with factory() as s:
        return list((await s.execute(select(Message).order_by(Message.id))).scalars())


# --- signature -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("signature", ["sha256=" + "0" * 64, "sha256=", "md5=abc", "garbage"])
async def test_bad_signature_is_401_and_nothing_is_stored(make_app, domain_factory, alice, signature: str) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert post(client, payload(message("wamid.1")), signature=signature).status_code == 401
    assert await events(domain_factory) == []


async def test_signature_with_another_secret_is_401(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    body = json.dumps(payload(message("wamid.1"))).encode()
    with TestClient(make_app()) as client:
        assert post(client, body, signature=sign(body, "not-the-app-secret")).status_code == 401
        missing = client.post(URL, content=body, headers={"Content-Type": "application/json"})
        assert missing.status_code == 401
    assert await events(domain_factory) == []


async def test_secret_unset_is_503(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(whatsapp_app_secret=None)) as client:
        assert post(client, payload(message("wamid.1"))).status_code == 503


async def test_signed_invalid_json_is_400(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        assert post(client, b"{not json").status_code == 400


# --- processing ----------------------------------------------------------------------------------------------------


async def test_message_is_answered_and_the_reply_stored_not_sent(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        resp = post(client, payload(message("wamid.1"), statuses=2))
    assert resp.status_code == 200
    assert resp.json() == {"received": 1, "new": 1, "duplicates": 0, "simulated": True}
    [event] = await events(domain_factory)
    assert (event.channel, event.external_id, event.status, event.attempts) == ("whatsapp", "wamid.1", "processed", 1)
    assert event.reply_masked and "1001" in event.reply_masked and "EUR 42.50" in event.reply_masked
    assert DIGITS not in json.dumps(event.payload) and "Where is my order" not in json.dumps(event.payload)
    stored = await messages(domain_factory)
    assert [(m.customer_id, m.role) for m in stored] == [(A, "user"), (A, "assistant")]
    assert stored[0].session_id.startswith("wa-") and DIGITS not in stored[0].session_id
    async with domain_factory() as s:
        turn = (await s.execute(select(AuditLog).where(AuditLog.event == "chat.turn"))).scalar_one()
    assert turn.detail["channel"] == "whatsapp"


async def test_duplicate_delivery_is_processed_once(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        first = post(client, payload(message("wamid.dup")))
        again = post(client, payload(message("wamid.dup")))
    assert first.json()["new"] == 1
    assert again.status_code == 200 and again.json() == {"received": 1, "new": 0, "duplicates": 1, "simulated": True}
    [event] = await events(domain_factory)
    assert (event.status, event.attempts) == ("processed", 1)
    assert len(await messages(domain_factory)) == 2  # one user + one assistant row: the graph ran once


async def test_handler_failure_is_retried_then_processed(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    app = make_app(chat_model=FailingModel(failures=1))
    with TestClient(app) as client:
        before = datetime.now(UTC)
        post(client, payload(message("wamid.retry")))
        after = datetime.now(UTC)
        [event] = await events(domain_factory)
        assert (event.status, event.attempts) == ("failed", 1)
        assert event.last_error and event.reply_masked is None
        assert event.next_attempt_at is not None
        assert before + timedelta(seconds=RETRY_DELAYS_S[0]) <= event.next_attempt_at
        assert event.next_attempt_at <= after + timedelta(seconds=RETRY_DELAYS_S[0])
        assert client.portal is not None
        assert client.portal.call(run_due, app.state.channel, event.next_attempt_at - timedelta(seconds=0.5)) == []
        done = client.portal.call(run_due, app.state.channel, event.next_attempt_at + timedelta(seconds=0.1))
    assert done == [(event.id, "processed")]
    [event] = await events(domain_factory)
    assert (event.status, event.attempts, event.last_error) == ("processed", 2, None)
    assert event.reply_masked and "1001" in event.reply_masked


async def test_retries_back_off_then_the_event_is_dead(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    app = make_app(chat_model=FailingModel(failures=99))
    with TestClient(app) as client:
        post(client, payload(message("wamid.dead")))
        assert client.portal is not None
        delays = []
        for _ in range(MAX_ATTEMPTS - 1):
            [event] = await events(domain_factory)
            now = event.next_attempt_at + timedelta(seconds=0.1)
            client.portal.call(run_due, app.state.channel, now)
            [event] = await events(domain_factory)
            if event.next_attempt_at is not None and event.status == "failed":
                delays.append(round((event.next_attempt_at - now).total_seconds()))
        # Nothing is picked up any more.
        assert client.portal.call(run_due, app.state.channel, datetime.now(UTC) + timedelta(days=1)) == []
    [event] = await events(domain_factory)
    assert (event.status, event.attempts) == ("dead", MAX_ATTEMPTS)
    assert delays == list(RETRY_DELAYS_S[1:])  # after attempts 2, 3, 4 (attempt 1's delay is checked above)
    assert event.payload["text"] == "Where is my order 1001?"  # a dead event keeps its message for a human
    assert event.reply_masked is None and event.last_error


async def test_unknown_sender_gets_a_stored_handoff_and_no_graph_run(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        post(client, payload(message("wamid.unknown", sender="4900000000")))
    [event] = await events(domain_factory)
    assert (event.status, event.attempts, event.last_error) == ("processed", 1, "unknown_sender")
    assert event.reply_masked == reply_text("whatsapp_unknown_sender", "en")
    assert await messages(domain_factory) == []


async def test_too_long_message_gets_a_stored_failure_reply(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        resp = post(client, payload(message("wamid.long", text="x" * (MAX_INPUT_CHARS + 1))))
    assert resp.status_code == 200
    [event] = await events(domain_factory)
    assert (event.status, event.attempts, event.last_error) == ("processed", 1, "input_too_long")
    assert event.reply_masked == error_text("input_too_long")
    assert await messages(domain_factory) == []


async def test_non_text_message_is_handed_to_a_human(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        post(client, payload(message("wamid.img", kind="image")))
    [event] = await events(domain_factory)
    assert (event.status, event.last_error) == ("processed", "unsupported_type")
    assert event.reply_masked == reply_text("whatsapp_unsupported", "de")


async def test_status_callbacks_only_store_nothing(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        resp = post(client, payload(statuses=3))
    assert resp.json() == {"received": 0, "new": 0, "duplicates": 0, "simulated": True}
    assert await events(domain_factory) == []


async def test_worker_picks_up_an_event_that_was_stored_but_never_processed(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """A crash between storing and processing: the row stays 'received' and the worker processes it."""
    async with domain_factory() as s, s.begin():
        s.add(WebhookEvent(channel="whatsapp", external_id="wamid.orphan", status="received",
                           payload={"id": "wamid.orphan", "from": DIGITS, "type": "text",
                                    "text": "Where is my order 1001?"},
                           next_attempt_at=datetime.now(UTC) - timedelta(seconds=1)))  # fmt: skip
    app = make_app()
    with TestClient(app) as client:
        assert client.portal is not None
        assert client.portal.call(run_due, app.state.channel, datetime.now(UTC)) == [(1, "processed")]


# --- demo simulator --------------------------------------------------------------------------------------------------


async def test_demo_simulator_signs_and_processes_through_the_same_path(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        resp = client.post(f"{URL}/simulate", json={"customer_id": A, "text": "Where is my order 1001?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["simulated"] is True and body["status"] == "processed" and "1001" in body["reply"]
    [event] = await events(domain_factory)
    assert event.status == "processed"


async def test_demo_simulator_is_off_without_demo_login(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(demo_login=False)) as client:
        resp = client.post(f"{URL}/simulate", json={"customer_id": A, "text": "hi"})
    assert resp.status_code == 404


async def test_refused_turn_stores_the_refusal_not_an_empty_reply(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(rpm_limit=1)) as client:
        post(client, payload(message("wamid.r1")))
        post(client, payload(message("wamid.r2")))  # same sender within the minute: rate limited
    first, second = await events(domain_factory)
    assert (first.status, first.last_error) == ("processed", None)
    assert (second.status, second.attempts, second.last_error) == ("processed", 1, "rate_limited")
    assert second.reply_masked == error_text("rate_limited")


async def test_background_worker_retries_after_the_real_delay(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """The lifespan's worker loop (not a direct run_due call) picks the failed event up after ~1 s."""
    import asyncio

    with TestClient(make_app(chat_model=FailingModel(failures=1), run_retry_worker=True)) as client:
        post(client, payload(message("wamid.worker")))
        deadline = asyncio.get_running_loop().time() + 15
        while (event := (await events(domain_factory))[0]).status != "processed":
            assert asyncio.get_running_loop().time() < deadline, f"still {event.status} after 15 s"
            await asyncio.sleep(0.2)
    assert event.attempts == 2 and event.reply_masked and "1001" in event.reply_masked


async def test_row_whose_attempts_keep_dying_becomes_dead_without_running(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """Fix round 1: an attempt that died with the process (row left 'processing', lease over) on the last attempt is
    buried as dead at the next claim instead of being run again without bound."""
    async with domain_factory() as s, s.begin():
        s.add(WebhookEvent(channel="whatsapp", external_id="wamid.poison", status="processing", attempts=MAX_ATTEMPTS,
                           payload={"id": "wamid.poison", "from": DIGITS, "type": "text", "text": "Where is 1001?"},
                           next_attempt_at=datetime.now(UTC) - timedelta(seconds=1)))  # fmt: skip
    app = make_app()
    with TestClient(app) as client:
        assert client.portal is not None
        assert client.portal.call(run_due, app.state.channel, datetime.now(UTC)) == [(1, "dead")]
    [event] = await events(domain_factory)
    assert (event.status, event.attempts, event.next_attempt_at) == ("dead", MAX_ATTEMPTS, None)
    assert event.last_error == "attempt_lost"
    assert await messages(domain_factory) == []  # the handler never ran


async def test_stale_attempt_cannot_overwrite_a_newer_claim(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """Fix round 1: _finish is fenced on (status='processing', attempts=n)."""
    from support_v2.channels.retry_worker import HandlerResult, _finish
    from support_v2.domain.tx import run_in_transaction

    async with domain_factory() as s, s.begin():
        s.add(WebhookEvent(channel="whatsapp", external_id="wamid.fence", status="processing", attempts=3,
                           payload={"id": "wamid.fence", "type": "text"},
                           next_attempt_at=datetime.now(UTC)))  # fmt: skip
    stale = HandlerResult("old reply")
    result = await run_in_transaction(
        domain_factory, lambda s: _finish(s, 1, 2, {"type": "text"}, stale, datetime.now(UTC))
    )  # attempt 2 finishing after attempt 3 was claimed
    assert result == "superseded"
    [event] = await events(domain_factory)
    assert (event.status, event.attempts, event.reply_masked) == ("processing", 3, None)


async def test_concurrent_duplicate_deliveries_store_one_event_processed_once(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """Fix round 1: two identical webhooks at the same moment (Meta retry racing the first delivery)."""
    import asyncio

    import httpx

    body = json.dumps(payload(message("wamid.race"))).encode()
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": sign(body)}
    app = make_app()

    async def both() -> list[dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            responses = await asyncio.gather(*(c.post(URL, content=body, headers=headers) for _ in range(2)))
        return [r.json() for r in responses]

    with TestClient(app) as client:
        assert client.portal is not None
        results = client.portal.call(both)
    assert sorted(r["new"] for r in results) == [0, 1] and all(r["received"] == 1 for r in results)
    [event] = await events(domain_factory)
    assert (event.status, event.attempts) == ("processed", 1)
    assert len(await messages(domain_factory)) == 2  # the graph ran once


# --- limitations sweep 2026-12-08 ---------------------------------------------------------------------------------


async def test_a_retried_turn_is_stored_once_in_the_history(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """T10 M2: the failed first attempt stored the user message (and an empty reply); the retry must replace those
    rows, not add a second copy that the model would see twice in its history."""
    app = make_app(chat_model=FailingModel(failures=1))
    with TestClient(app) as client:
        post(client, payload(message("wamid.once")))
        [event] = await events(domain_factory)
        assert client.portal is not None
        client.portal.call(run_due, app.state.channel, event.next_attempt_at + timedelta(seconds=0.1))
    [event] = await events(domain_factory)
    assert (event.status, event.attempts) == ("processed", 2)
    stored = await messages(domain_factory)
    assert [m.role for m in stored] == ["user", "assistant"]
    assert stored[0].content_masked == "Where is my order 1001?" and "1001" in stored[1].content_masked
    assert {m.turn_ref for m in stored} == {"whatsapp:wamid.once"}


async def test_a_web_turn_has_no_turn_ref_and_is_never_merged(domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    async with domain_factory() as s, s.begin():
        s.add_all([Message(session_id="s", customer_id=A, role="user", content_masked=t) for t in ("a", "a")])
    assert [m.turn_ref for m in await messages(domain_factory)] == [None, None]


def test_whatsapp_sessions_are_per_sender_and_utc_day() -> None:
    """T10 M8: one session per phone per UTC day (the token budget and its latch last 24 h), never a phone forever."""
    from support_v2.channels.whatsapp_webhook import sender_id, session_id_for

    key, me, other = KEY, sender_id(DIGITS, KEY), sender_id("4915100000000", KEY)
    today, tomorrow = session_id_for(me, "2026-12-08", key), session_id_for(me, "2026-12-09", key)
    assert today != tomorrow and today == session_id_for(me, "2026-12-08", key)
    assert today.startswith("wa-") and DIGITS not in today
    assert session_id_for(other, "2026-12-08", key) != today


async def test_the_session_day_is_fixed_at_receipt_so_retries_stay_in_one_session(
    make_app, domain_factory, alice
) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        post(client, payload(message("wamid.day")))
    [event] = await events(domain_factory)
    stored = await messages(domain_factory)
    from support_v2.channels.whatsapp_webhook import sender_id, session_id_for

    day = event.created_at.astimezone(UTC).date().isoformat()
    assert stored[0].session_id == session_id_for(sender_id(DIGITS, KEY), day, KEY)


async def test_a_dead_event_keeps_masked_text_and_no_phone_number(make_app, domain_factory, alice) -> None:  # type: ignore[no-untyped-def]
    """final-review m11: a dead row is kept for a human, but not as raw personal data."""
    app = make_app(chat_model=FailingModel(failures=99))
    text = "Where is my order 1001? Mail me at alice@example.test"
    with TestClient(app) as client:
        post(client, payload(message("wamid.deadpii", text=text)))
        assert client.portal is not None
        for _ in range(MAX_ATTEMPTS - 1):
            [event] = await events(domain_factory)
            client.portal.call(run_due, app.state.channel, event.next_attempt_at + timedelta(seconds=0.1))
    [event] = await events(domain_factory)
    assert event.status == "dead"
    dumped = json.dumps(event.payload)
    assert DIGITS not in dumped and "alice@example.test" not in dumped
    assert "Where is my order 1001?" in event.payload["text"] and "[EMAIL]" in event.payload["text"]


# --- database trouble while storing: 503, the exception type only in the log (P-1, P-5) -------------------------------


async def _db_error_with_the_phone(*args: Any, **kwargs: Any) -> None:
    """What SQLAlchemy raises on a statement timeout: the text carries the SQL, its parameters and the cause."""
    from sqlalchemy.exc import DBAPIError

    raise DBAPIError.instance(
        "SELECT customers.id FROM customers WHERE phone = $1", (DIGITS,), Exception(f"timeout for {DIGITS}"), Exception
    )


def _no_phone_in(caplog: Any) -> None:
    for record in caplog.records:
        assert DIGITS not in record.getMessage() and DIGITS not in str(record.exc_text or "")
        assert record.exc_info is None or record.name != "support_v2.whatsapp"


async def test_a_db_error_while_storing_is_503_and_the_log_has_no_phone(
    make_app, domain_factory, alice, monkeypatch, caplog
) -> None:  # type: ignore[no-untyped-def]
    from support_v2.channels import whatsapp_webhook

    monkeypatch.setattr(whatsapp_webhook, "customer_for_phone", _db_error_with_the_phone)
    caplog.set_level("DEBUG")
    with TestClient(make_app()) as client:
        resp = post(client, payload(message("wamid.db")))
    assert resp.status_code == 503 and DIGITS not in resp.text
    assert "DBAPIError" in caplog.text
    _no_phone_in(caplog)
    assert await events(domain_factory) == []


async def test_a_db_error_in_the_simulator_is_503(make_app, domain_factory, alice, monkeypatch, caplog) -> None:  # type: ignore[no-untyped-def]
    from support_v2.channels import whatsapp_webhook

    monkeypatch.setattr(whatsapp_webhook, "customer_for_phone", _db_error_with_the_phone)
    caplog.set_level("DEBUG")
    with TestClient(make_app()) as client:
        resp = client.post(f"{URL}/simulate", json={"customer_id": A, "text": "Where is my order 1001?"})
    assert resp.status_code == 503 and DIGITS not in resp.text
    _no_phone_in(caplog)


async def test_a_failed_name_lookup_at_receipt_stores_nothing_and_is_503(
    make_app, domain_factory, alice, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """P-5: without the customer's name the masker cannot mask it, so the message is not stored unmasked (fail closed;
    Meta retries a 5xx delivery)."""
    from support_v2.channels import turns

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise OSError("database unreachable")

    async with domain_factory() as s, s.begin():
        customer = await s.get(Customer, A)
        assert customer is not None
        customer.name = "Alice Example"
    monkeypatch.setattr(turns, "run_in_transaction", down)  # only the name lookup uses turns' reference
    with TestClient(make_app()) as client:
        resp = post(client, payload(message("wamid.n", text="Hi, Alice Example here, where is order 1001?")))
    assert resp.status_code == 503
    assert await events(domain_factory) == []
