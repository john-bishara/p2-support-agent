"""Final-review T-2 and T-3: Redis failing AFTER the input guard passed, and the turn deadline expiring between tools.

Pinned behaviour (all fail closed): a failed reservation ends the turn with `guardrail_unavailable` before any model
call; a failed settlement after a call discards that call's reply (nothing is delivered) and ends the turn with
`guardrail_unavailable`; a failed settlement while a model call is already failing is only logged, and the turn
ends with the model's own error code. The deadline tests move the loop clock with an offset (no sleeps).
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pytest
import redis
import test_graph
from test_graph import ctx_for, done, graph_for, guard_kinds, lookup, of, reply, run

from support_v2.agent import graph as graph_module
from support_v2.agent.llm import ModelError, ScriptedChatModel, TextDelta, Usage
from support_v2.core import budget_breaker
from support_v2.core.budget_breaker import budget_state

ASK = "Where is order 1001?"
customer = test_graph.customer  # re-exported so pytest finds the fixture in this module


class FlakyRedis:
    """The real client, except that the token-budget reserve/settle scripts fail (ConnectionError) when asked to.
    `fail_reserve_from`/`fail_settle_from` are 1-based call numbers from which that script fails (None: never)."""

    def __init__(self, real: Any, fail_reserve_from: int | None = None, fail_settle_from: int | None = None) -> None:
        self._real = real
        self._fail_from = {budget_breaker._RESERVE: fail_reserve_from, budget_breaker._CHARGE: fail_settle_from}
        self._seen = {budget_breaker._RESERVE: 0, budget_breaker._CHARGE: 0}

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def register_script(self, source: str) -> Callable[..., Any]:
        script = self._real.register_script(source)
        if source not in self._fail_from:
            return script  # the rate limiter's script and the rest work as usual

        async def call(*args: Any, **kwargs: Any) -> Any:
            self._seen[source] += 1
            start = self._fail_from[source]
            if start is not None and self._seen[source] >= start:
                raise redis.ConnectionError("simulated outage")
            return await script(*args, **kwargs)

        return call


# --- T-2: the reservation fails ----------------------------------------------------------------------------------


async def test_reserve_failure_after_the_guard_refuses_without_a_model_call(  # type: ignore[no-untyped-def]
    domain_factory, customer, redis_client, redis_prefix
) -> None:
    model = ScriptedChatModel([[TextDelta("never")]])
    flaky = FlakyRedis(redis_client, fail_reserve_from=1)
    events = await run(graph_for(model, flaky, redis_prefix), ctx_for(domain_factory), ASK)
    assert "guardrail_unavailable" in guard_kinds(events)
    assert model.calls == [] and reply(events) == ""
    assert done(events)["status"] == "error"
    assert (await budget_state(redis_client, "s-1", prefix=redis_prefix)).used == 0  # nothing was held


async def test_reserve_failure_on_the_second_call_stops_the_turn_after_one_tool(  # type: ignore[no-untyped-def]
    domain_factory, customer, redis_client, redis_prefix
) -> None:
    model = ScriptedChatModel([[lookup(), Usage(100, 20, 0.0001)], [TextDelta("Order 1001 is shipped.")]])
    flaky = FlakyRedis(redis_client, fail_reserve_from=2)
    events = await run(graph_for(model, flaky, redis_prefix), ctx_for(domain_factory), ASK)
    assert len(model.calls) == 1 and len(of(events, "tool_result")) == 1
    assert "guardrail_unavailable" in guard_kinds(events)
    assert done(events)["status"] == "error" and reply(events) == ""


# --- T-2: the settlement fails -----------------------------------------------------------------------------------


async def test_settle_failure_after_a_call_discards_the_reply_and_fails_closed(  # type: ignore[no-untyped-def]
    domain_factory, customer, redis_client, redis_prefix
) -> None:
    model = ScriptedChatModel([[TextDelta("Order 1001 is shipped."), Usage(100, 20, 0.0001)]])
    flaky = FlakyRedis(redis_client, fail_settle_from=1)
    events = await run(graph_for(model, flaky, redis_prefix), ctx_for(domain_factory), ASK)
    assert len(model.calls) == 1
    assert "guardrail_unavailable" in guard_kinds(events)
    assert done(events)["status"] == "error"
    assert reply(events) == ""  # the unmetered answer is not delivered
    assert done(events)["cost_usd"] == pytest.approx(0.0001)  # but its cost still counts


async def test_settle_failure_while_the_model_fails_is_logged_and_the_turn_ends_with_the_model_error(  # type: ignore[no-untyped-def]
    domain_factory, customer, redis_client, redis_prefix, caplog
) -> None:
    model = ScriptedChatModel([[TextDelta("partial"), ModelError("boom")]])
    flaky = FlakyRedis(redis_client, fail_settle_from=1)
    with caplog.at_level(logging.ERROR):
        events = await run(graph_for(model, flaky, redis_prefix), ctx_for(domain_factory), ASK)  # must not raise
    assert [p["code"] for p in of(events, "error")] == ["model_failed"]
    assert done(events)["status"] == "error" and reply(events) == ""
    assert any("could not settle the token reservation" in r.getMessage() for r in caplog.records)
    # the reservation stays held (Redis was down): the budget errs on the side of refusing, never of leaking headroom
    assert (await budget_state(redis_client, "s-1", prefix=redis_prefix)).used > 0


# --- T-3: the deadline passes between tool calls -----------------------------------------------------------------


class Clock:
    """The loop clock plus an offset that a tool run can push past the turn deadline."""

    def __init__(self, loop: asyncio.AbstractEventLoop, monkeypatch: pytest.MonkeyPatch) -> None:
        self.offset = 0.0
        real = loop.time
        monkeypatch.setattr(loop, "time", lambda: real() + self.offset)


def slow_tools(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> list[str]:
    """Wrap `run_tool`: after each real tool run the clock jumps far past any deadline. Returns the tools run."""
    ran: list[str] = []
    real_run_tool = graph_module.run_tool

    async def run_tool(name: str, args: dict[str, Any], ctx: Any) -> Any:
        result = await real_run_tool(name, args, ctx)
        ran.append(name)
        clock.offset += 1000.0
        return result

    monkeypatch.setattr(graph_module, "run_tool", run_tool)
    return ran


async def test_deadline_between_two_tool_uses_in_one_step_skips_the_second_tool(  # type: ignore[no-untyped-def]
    domain_factory, customer, redis_client, redis_prefix, monkeypatch
) -> None:
    clock = Clock(asyncio.get_running_loop(), monkeypatch)
    ran = slow_tools(monkeypatch, clock)
    model = ScriptedChatModel([[lookup("tu_1"), lookup("tu_2"), Usage(100, 20, 0.0001)], [TextDelta("never")]])
    graph = graph_for(model, redis_client, redis_prefix, turn_deadline_s=30)
    events = await run(graph, ctx_for(domain_factory), ASK)
    assert ran == ["lookup_order"]  # the second tool never ran
    assert len(model.calls) == 1  # and no further model call was made
    assert [p["code"] for p in of(events, "error")] == ["turn_timeout"]
    assert done(events)["status"] == "error" and reply(events) == ""


async def test_deadline_passing_after_a_tool_ends_the_turn_before_the_next_model_reply(  # type: ignore[no-untyped-def]
    domain_factory, customer, redis_client, redis_prefix, monkeypatch
) -> None:
    """One tool per step: the deadline is gone when the second model call starts, so its reply is never used."""
    clock = Clock(asyncio.get_running_loop(), monkeypatch)
    ran = slow_tools(monkeypatch, clock)
    entered = asyncio.Event()

    class SecondCallHangs:
        source = "second call hangs"
        calls = 0

        async def stream(self, system: str, messages: Any, tools: Any) -> Any:
            SecondCallHangs.calls += 1
            if SecondCallHangs.calls == 1:
                yield lookup()
                yield Usage(100, 20, 0.0001)
                return
            entered.set()
            await asyncio.Event().wait()  # only the deadline can end this call
            yield TextDelta("never")

    graph = graph_for(SecondCallHangs(), redis_client, redis_prefix, turn_deadline_s=30)
    events = await run(graph, ctx_for(domain_factory), ASK)
    assert ran == ["lookup_order"]
    assert [p["code"] for p in of(events, "error")] == ["turn_timeout"]
    assert done(events)["status"] == "error" and reply(events) == ""
    assert SecondCallHangs.calls <= 2
