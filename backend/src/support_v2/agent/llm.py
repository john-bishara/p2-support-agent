"""Chat models behind one small protocol: `stream(system, messages, tools)` yields text deltas, tool calls and usage.

- `AnthropicChatModel`: the streaming Messages API (timeout 30 s, the SDK retries twice before the first event),
  with v1's SpendMeter as a hard spend cap (`data/v2_live_spend.json`). Over the cap: no call, `ModelUnavailable`.
- `TemplateChatModel` (template_model.py): offline and deterministic, no key.
- `ScriptedChatModel`: replays fixed steps, for tests.
Messages use the Anthropic format (tool_use / tool_result blocks) for every model.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import anthropic
from support_agent import costs  # type: ignore[import-untyped, unused-ignore]  # v1 has no py.typed
from support_agent.llm import SpendMeter, usage_dict  # type: ignore[import-untyped, unused-ignore]

from support_v2.core.config import Settings

log = logging.getLogger("support_v2.llm")

LIVE_SPEND_FILE = Settings.model_fields["live_spend_file"].default  # not v1's eval file (data/v2_live_spend.json)
TIMEOUT_S = 30.0
MAX_RETRIES = 2  # SDK retries (connection errors, 408/429/5xx) happen before the first event, never mid-stream
MAX_TOKENS = 800
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolUse:
    name: str
    args: dict[str, Any]
    id: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cost_usd: float = 0.0


ModelEvent = TextDelta | ToolUse | Usage


class ModelError(RuntimeError):
    """The model call failed (timeout, connection, API error). The message names the error type only."""


class ModelUnavailable(ModelError):
    """No call was made (spend cap reached)."""


class ChatModel(Protocol):
    source: str  # label shown to the user with the answer

    def stream(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ModelEvent]: ...


class ScriptedChatModel:
    """Replays one list of events per call; an Exception in a list is raised at that point. Records each call."""

    source = "scripted test model"

    def __init__(self, steps: Sequence[Sequence[ModelEvent | Exception]]) -> None:
        self._steps = [list(s) for s in steps]
        self.calls: list[list[dict[str, Any]]] = []
        self.tools_seen: list[list[dict[str, Any]]] = []

    async def stream(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ModelEvent]:
        self.calls.append([dict(m) for m in messages])
        self.tools_seen.append(tools)
        if len(self.calls) > len(self._steps):
            raise ModelError("scripted model has no more steps")
        for item in self._steps[len(self.calls) - 1]:
            if isinstance(item, Exception):
                raise item
            yield item


class AnthropicChatModel:
    def __init__(
        self,
        settings: Settings,
        client: Any = None,
        spend_file: Path | None = None,
        max_tokens: int = MAX_TOKENS,
    ) -> None:
        self._model = settings.anthropic_model
        self._client: Any = client or anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key() or None, timeout=TIMEOUT_S, max_retries=MAX_RETRIES
        )
        self._meter = SpendMeter(spend_file or settings.live_spend_file, settings.spend_cap_usd)
        self._max_tokens = max_tokens
        self.source = f"anthropic {self._model}"

    async def stream(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ModelEvent]:
        if await asyncio.to_thread(self._meter.over_cap):
            raise ModelUnavailable(f"live spend cap (USD {self._meter.cap:g}) reached; no model call made")
        seen = 0  # characters of output received so far (for the estimate if the stream breaks)
        try:
            async with self._client.messages.stream(
                model=self._model, max_tokens=self._max_tokens, system=system, messages=messages, tools=tools
            ) as stream:
                async for event in stream:
                    mapped = _map_event(event)
                    if mapped is not None:
                        seen += _output_chars(mapped)
                        yield mapped
                final = await stream.get_final_message()
        except BaseException as exc:  # error, cancel or early close: the call may still be billed, so count it
            # Synchronous on purpose: an async generator must not await after GeneratorExit / cancellation.
            self._meter.add(estimate_usage(system, messages, tools, seen), self._model)
            log.error("anthropic stream ended early (%s); estimated usage charged", type(exc).__name__)
            if isinstance(exc, anthropic.APIError):  # the type only: API error bodies may echo the prompt
                raise ModelError(f"model call failed ({type(exc).__name__})") from exc
            raise
        usage = usage_dict(final.usage)
        await asyncio.to_thread(self._meter.add, usage, self._model)
        cost = float(costs.usage_cost_usd(usage, self._model))
        yield Usage(int(costs.input_tokens(usage)), int(usage.get("output_tokens", 0)), cost)


def estimate_usage(
    system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], output_chars: int
) -> dict[str, int]:
    """Over-estimate of a call's tokens when the API never reported usage: about 3 characters per token for the
    whole request (never under-count) and for the output seen so far."""
    request_chars = len(system) + len(json.dumps(messages, ensure_ascii=False)) + len(json.dumps(tools))
    return {"input_tokens": request_chars // CHARS_PER_TOKEN + 1, "output_tokens": output_chars // CHARS_PER_TOKEN + 1}


def _output_chars(event: ModelEvent) -> int:
    if isinstance(event, TextDelta):
        return len(event.text)
    if isinstance(event, ToolUse):
        return len(event.name) + len(json.dumps(event.args))
    return 0


def _map_event(event: Any) -> ModelEvent | None:
    if event.type == "text":
        return TextDelta(event.text)
    if event.type == "content_block_stop" and event.content_block.type == "tool_use":
        block = event.content_block
        return ToolUse(block.name, dict(block.input or {}), block.id)
    return None


def make_chat_model(settings: Settings) -> ChatModel:
    """Live mode needs a key (checked when the client is built); offline mode never touches the SDK."""
    if settings.llm_mode == "live":
        return AnthropicChatModel(settings)
    from support_v2.agent.template_model import TemplateChatModel

    return TemplateChatModel()
