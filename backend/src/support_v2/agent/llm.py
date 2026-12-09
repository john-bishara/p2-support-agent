"""Chat models behind one small protocol: `stream(system, messages, tools)` yields text deltas, tool calls and usage.

- `AnthropicChatModel`: the streaming Messages API (timeout 30 s, the SDK retries twice before the first event),
  with v1's SpendMeter as a hard spend cap (`Settings.live_spend_file`) and the cumulative spend ledger
  (`support_v2.spend`): one "live-chat" entry with `--max-cost` = the cap; every call reserves its worst case first.
  Over either cap: no call, `ModelUnavailable`.
- `TemplateChatModel` (template_model.py): offline and deterministic, no key.
- `ScriptedChatModel`: replays fixed steps, for tests.
Messages use the Anthropic format (tool_use / tool_result blocks) for every model.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import anthropic
from support_agent import costs  # type: ignore[import-untyped, unused-ignore]  # v1 has no py.typed
from support_agent.llm import SpendMeter, usage_dict  # type: ignore[import-untyped, unused-ignore]

from support_v2.core.config import Settings
from support_v2.spend.aio import reserve_shielded, settle_shielded, settle_soon
from support_v2.spend.ledger import (
    CapReached,
    CapRefused,
    RunBudget,
    SpendLedger,
    SpendRefused,
    usage_cost_usd,
    worst_case_usd,
)

CHAT_RUN = "live-chat"  # one cumulative ledger entry across restarts (never a fresh budget per process)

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
        ledger: SpendLedger | None = None,
        run_name: str = CHAT_RUN,
        max_cost_usd: float | None = None,
        johns_ok: bool = False,
    ) -> None:
        """Default: the app's cumulative `live-chat` ledger entry, capped at P2V2_SPEND_CAP_USD. A paid runner (P3)
        passes its own run_name, --max-cost and John's OK, and gets an entry of its own (review M6)."""
        self._model = settings.anthropic_model
        self._client: Any = client or anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key() or None, timeout=TIMEOUT_S, max_retries=MAX_RETRIES
        )
        self._meter = SpendMeter(spend_file or settings.live_spend_file, settings.spend_cap_usd)
        self._max_tokens = max_tokens
        self._ledger = ledger or SpendLedger(settings.spend_ledger_file, settings.spend_report_file)
        self._run_name = run_name
        self._cap = settings.spend_cap_usd if max_cost_usd is None else max_cost_usd
        self._johns_ok = johns_ok
        self._budget: RunBudget | None = None
        # A cap refusal is remembered (no new ledger row per message, M2); a lock or file error is not (e1e2 R6).
        self._refused: str | None = None
        self.source = f"anthropic {self._model}"

    def _reserve(self, worst: float) -> tuple[RunBudget, Any]:
        """Blocking (file I/O): run in a thread. The ledger entry is created on the first paid call only."""
        if self._refused is not None:
            raise SpendRefused(self._refused)
        if self._budget is None:
            try:
                self._budget = self._ledger.start_run(
                    self._run_name, 0.0, self._cap, johns_ok=self._johns_ok, resume=self._run_name == CHAT_RUN
                )
            except CapRefused as exc:
                self._refused = str(exc)
                raise
        return self._budget, self._budget.reserve(worst)

    async def stream(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ModelEvent]:
        if await asyncio.to_thread(self._meter.over_cap):
            raise ModelUnavailable(f"live spend cap (USD {self._meter.cap:g}) reached; no model call made")
        request = system + json.dumps(messages, ensure_ascii=False) + json.dumps(tools)
        worst = worst_case_usd(request, self._max_tokens, self._model)
        try:
            budget, held = await reserve_shielded(partial(self._reserve, worst))  # judge review I1: cancel-safe
        except (CapReached, SpendRefused) as exc:
            raise ModelUnavailable(f"spend ledger: {exc}") from exc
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
            broken = estimate_usage(system, messages, tools, seen)
            cost = usage_cost_usd(broken, self._model)
            meter = partial(self._meter.add, broken, self._model)
            if isinstance(exc, Exception):  # an ordinary error: ledger then meter in one shielded job (R1)
                await settle_shielded(budget, held, cost, then=meter)
            else:  # cancel or GeneratorExit: no await allowed, and the ledger's file lock must not block the loop
                try:
                    settle_soon(budget, held, cost, asyncio.get_running_loop(), then=meter)
                except RuntimeError:  # finalised with no running loop (re-review m8): settle here, synchronously
                    budget.settle(held, cost)
                    meter()
            log.error("anthropic stream ended early (%s); estimated usage charged", type(exc).__name__)
            if isinstance(exc, anthropic.APIError):  # the type only: API error bodies may echo the prompt
                raise ModelError(f"model call failed ({type(exc).__name__})") from exc
            raise
        usage = usage_dict(final.usage)
        cost = float(costs.usage_cost_usd(usage, self._model))
        # The ledger first (the hard cap), then the meter, in one shielded job: a cancel cannot skip the settle (R1).
        await settle_shielded(budget, held, cost, then=partial(self._meter.add, usage, self._model))
        yield Usage(int(costs.input_tokens(usage)), int(usage.get("output_tokens", 0)), cost)


def estimate_usage(
    system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], output_chars: int
) -> dict[str, int]:
    """Estimate of a call's tokens when the API never reported usage: about 3 characters per token for the whole
    request and for the output seen so far. Not an upper bound: real v1 prompts measured up to 1.41x this."""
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
