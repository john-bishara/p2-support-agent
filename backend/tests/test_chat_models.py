"""Task 8: chat-model adapters. The Anthropic adapter is tested with a fake client: no network, no API key."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from support_v2.agent import llm
from support_v2.agent.llm import (
    AnthropicChatModel,
    ModelError,
    ModelUnavailable,
    ScriptedChatModel,
    TextDelta,
    ToolUse,
    Usage,
    make_chat_model,
)
from support_v2.agent.template_model import TemplateChatModel
from support_v2.core.config import Settings

SECRET = "x" * 40  # pragma: allowlist secret


def settings(**kw: Any) -> Settings:
    return Settings(jwt_secret=SECRET, **kw)


class FakeStream:
    def __init__(self, events: list[Any], fail_after: int | None = None) -> None:
        self._events = events
        self._fail_after = fail_after

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def __aiter__(self) -> Any:
        return self._iterate()

    async def _iterate(self) -> Any:
        for i, event in enumerate(self._events):
            if self._fail_after is not None and i == self._fail_after:
                raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.example.test"))
            yield event

    async def get_final_message(self) -> Any:
        return SimpleNamespace(usage=SimpleNamespace(input_tokens=100, output_tokens=20))


class FakeClient:
    def __init__(self, stream: FakeStream) -> None:
        self.calls: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(stream=self._stream)
        self._s = stream

    def _stream(self, **kwargs: Any) -> FakeStream:
        self.calls.append(kwargs)
        return self._s


EVENTS = [
    SimpleNamespace(type="text", text="Hel"),
    SimpleNamespace(type="text", text="lo"),
    SimpleNamespace(type="content_block_stop", content_block=SimpleNamespace(type="text", text="Hello")),
    SimpleNamespace(
        type="content_block_stop",
        content_block=SimpleNamespace(type="tool_use", name="lookup_order", input={"order_id": "1001"}, id="toolu_1"),
    ),
]


async def collect(model: Any, *args: Any) -> list[Any]:
    return [e async for e in model.stream(*args)]


async def test_anthropic_adapter_maps_text_tool_use_and_usage(tmp_path: Path) -> None:
    client = FakeClient(FakeStream(EVENTS))
    spend = tmp_path / "spend.json"
    model = AnthropicChatModel(settings(), client=client, spend_file=spend)
    tools = [{"name": "lookup_order", "description": "d", "input_schema": {"type": "object"}}]
    events = await collect(model, "SYSTEM", [{"role": "user", "content": "hi"}], tools)
    assert events[:3] == [TextDelta("Hel"), TextDelta("lo"), ToolUse("lookup_order", {"order_id": "1001"}, "toolu_1")]
    usage = events[3]
    assert isinstance(usage, Usage) and (usage.input_tokens, usage.output_tokens) == (100, 20)
    assert usage.cost_usd == pytest.approx((100 * 0.10 + 20 * 0.50) / 1e6)
    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["system"] == "SYSTEM" and call["tools"] == tools
    assert json.loads(spend.read_text())["usd"] > 0
    assert model.source == "anthropic claude-haiku-5-5"


async def test_over_the_spend_cap_makes_no_call(tmp_path: Path) -> None:
    spend = tmp_path / "spend.json"
    spend.write_text(json.dumps({"usd": 5.0}))
    client = FakeClient(FakeStream(EVENTS))
    model = AnthropicChatModel(settings(spend_cap_usd=1.0), client=client, spend_file=spend)
    with pytest.raises(ModelUnavailable, match="spend cap"):
        await collect(model, "S", [{"role": "user", "content": "hi"}], [])
    assert client.calls == []


async def test_mid_stream_api_error_becomes_model_error(tmp_path: Path) -> None:
    client = FakeClient(FakeStream(EVENTS, fail_after=1))
    model = AnthropicChatModel(settings(), client=client, spend_file=tmp_path / "spend.json")
    seen: list[Any] = []
    with pytest.raises(ModelError, match="APIConnectionError"):
        async for event in model.stream("S", [{"role": "user", "content": "hi"}], []):
            seen.append(event)
    assert seen == [TextDelta("Hel")]
    assert json.loads((tmp_path / "spend.json").read_text())["usd"] > 0  # estimated usage of the broken call


def test_chat_spend_file_is_separate_from_v1_eval_spend() -> None:
    assert llm.LIVE_SPEND_FILE.name == "v2_chat_live_spend.json"


def test_default_client_has_timeout_and_retries(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    made: list[dict[str, Any]] = []
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(llm.anthropic, "AsyncAnthropic", lambda **kw: made.append(kw) or SimpleNamespace())
    AnthropicChatModel(settings(), spend_file=tmp_path / "spend.json")
    assert made[0]["timeout"] == 30.0 and made[0]["max_retries"] == 2


async def test_scripted_model_replays_steps_and_records_calls() -> None:
    model = ScriptedChatModel([[TextDelta("a")], [RuntimeError("boom")]])
    assert await collect(model, "S", [{"role": "user", "content": "x"}], []) == [TextDelta("a")]
    with pytest.raises(RuntimeError, match="boom"):
        await collect(model, "S", [{"role": "user", "content": "y"}], [])
    assert [c[-1]["content"] for c in model.calls] == ["x", "y"]


async def test_template_model_is_a_pure_function_of_the_messages() -> None:
    model = TemplateChatModel()
    convo = [{"role": "user", "content": "Where is my order 1001?"}]
    first = await collect(model, "S", convo, [])
    assert first == [ToolUse("lookup_order", {"order_id": "1001"}, "tpl_1")]
    assert await collect(model, "S", convo, []) == first
    result = {
        "order_id": "1001",
        "status": "shipped",
        "amount": "EUR 42.50",
        "delivered_at": None,
        "delivery_slot": None,
    }
    convo += [
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "tpl_1", "name": "lookup_order", "input": {"order_id": "1001"}}],
        },
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tpl_1", "content": json.dumps(result)}]},
    ]
    final = await collect(model, "S", convo, [])
    assert len(final) == 1 and isinstance(final[0], TextDelta)
    assert "1001" in final[0].text and "EUR 42.50" in final[0].text
    assert model.source == "offline template (no model)"


def test_factory_picks_the_template_model_offline() -> None:
    assert isinstance(make_chat_model(settings()), TemplateChatModel)


def test_spend_file_comes_from_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Task 11 fix: P2V2_LIVE_SPEND_FILE moves the meter to a writable, persistent path (a compose volume)."""
    target = tmp_path / "spend" / "chat.json"
    model = AnthropicChatModel(settings(live_spend_file=target), client=object())
    assert model._meter.path == target


def test_default_spend_file_is_the_repo_data_file() -> None:
    assert settings().live_spend_file == llm.LIVE_SPEND_FILE
