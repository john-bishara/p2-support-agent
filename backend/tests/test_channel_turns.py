"""P-5 / S-M4: the customer's name is masked anywhere in a message, so a failed name lookup must not let the turn run
unmasked. Chat/WS: the turn ends with the internal error and `done` (status error), no model call. WhatsApp: the same
summary makes the retry worker try the event again."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from test_graph import SECRET

from support_v2.agent.graph import build_graph
from support_v2.agent.llm import ScriptedChatModel, TextDelta
from support_v2.agent.notifier import MemoryApprovalNotifier
from support_v2.channels import turns
from support_v2.channels.turns import ChannelDeps, run_channel_turn
from support_v2.channels.whatsapp_webhook import handle_message
from support_v2.core.clock import Clock
from support_v2.core.config import Settings
from support_v2.core.tracing import Tracer

TODAY = date(2026, 12, 1)
A = "c-alice"


def _deps(factory: Any, redis: Any, prefix: str, model: ScriptedChatModel) -> ChannelDeps:
    settings = Settings(jwt_secret=SECRET, reference_date=TODAY)
    graph = build_graph(model, None, redis, settings, redis_prefix=prefix)
    clock = Clock.for_settings(settings, datetime(2026, 12, 1, 10, tzinfo=UTC))
    return ChannelDeps(settings, factory, redis, graph, Tracer(None), MemoryApprovalNotifier(), clock, prefix)


@pytest.fixture
def names_down(monkeypatch):  # type: ignore[no-untyped-def]
    real = turns.run_in_transaction
    calls = {"n": 0}

    async def first_fails(factory: Any, work: Any, **kw: Any) -> Any:  # the name lookup is the first DB read
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("database unreachable")
        return await real(factory, work, **kw)

    monkeypatch.setattr(turns, "run_in_transaction", first_fails)


async def test_a_failed_name_lookup_refuses_the_chat_turn(
    domain_factory, make_order, redis_client, redis_prefix, names_down
) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A)
    model = ScriptedChatModel([[TextDelta("Hello.")]])
    sent: list[dict[str, Any]] = []

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    deps = _deps(domain_factory, redis_client, redis_prefix, model)
    summary = await run_channel_turn(deps, "ws", A, "s-names", "Hi, Alice Example here", send=send)
    assert model.calls == []
    assert [e["type"] for e in sent] == ["error", "done"]
    assert sent[0]["payload"]["code"] == "internal" and sent[1]["payload"]["status"] == "error"
    assert summary.status == "error" and summary.error_code == "internal"


async def test_a_failed_name_lookup_leaves_the_whatsapp_event_to_be_retried(
    domain_factory, make_order, redis_client, redis_prefix, names_down
) -> None:  # type: ignore[no-untyped-def]
    await make_order("1001", customer_id=A)
    model = ScriptedChatModel([[TextDelta("Hello.")]])
    deps = _deps(domain_factory, redis_client, redis_prefix, model)
    message = {"id": "wamid.x", "type": "text", "text": "Where is order 1001?", "customer_id": A, "sender": "s"}
    result = await handle_message(deps, message)
    assert result.retry is True and result.reply is None and result.error == "turn_error:internal"
    assert model.calls == []
