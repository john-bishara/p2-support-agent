"""The support graph for one chat turn (LangGraph). Events go out through `get_stream_writer` (stream mode "custom").

input_guard -> policy_cache -> faq_answer -> agent -> evidence_verifier -> route

- input_guard: length cap, rate limit, token budget (both fail CLOSED), PII mask, injection rules, then the learned
  layer (E3; only if the rules passed; its failure or timeout refuses the turn). Flagged -> hand-off.
- policy_cache: only for general questions (`cacheable`); an outage is a miss plus a guardrail_event.
- faq_answer: v1's deterministic extractive answer with a verified quote; stored in the exact cache.
- agent: model <-> tools loop, at most MAX_TOOL_CALLS tool calls. Text is buffered, never streamed unverified.
  Before each model call, that call's estimated input plus its output cap is reserved atomically in Redis and
  settled to the real usage afterwards; a session that once hit the budget stays refused (latch).
- evidence_verifier: every fact in the reply must be in this turn's tool data (else hand-off).
- route: refund turns get fixed sentences only (refund_reply.py), approval_queued (never the token), then the reply
  as `token` events.
Who the customer is comes only from the runtime context (TurnContext), never from state the client sends.
"""

import asyncio
import json
import logging
import operator
from collections import Counter
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Annotated, Any, TypedDict

import redis.asyncio as aioredis
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from support_agent.knowledge import KnowledgeBase, answer  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.evidence_verifier import ToolRecord, verify_reply
from support_v2.agent.history import load_history
from support_v2.agent.injection_guard import check_injection
from support_v2.agent.learned_guard import KIND as LEARNED_KIND
from support_v2.agent.learned_guard import InjectionScorer
from support_v2.agent.llm import MAX_TOKENS, ChatModel, ModelUnavailable, TextDelta, ToolUse, Usage, estimate_usage
from support_v2.agent.refund_reply import has_refund_outcome, refund_reply
from support_v2.agent.replies import chunks, error_text, guess_lang, mask_reply, reply_text
from support_v2.agent.tools import TOOL_SCHEMAS, ToolContext, run_tool
from support_v2.cache.faq import FaqEntry, load_faq
from support_v2.cache.rate_limiter import allow_request
from support_v2.cache.redis_policy_cache import PolicyCache, cacheable
from support_v2.core.budget_breaker import budget_state, reserve_tokens, settle_tokens
from support_v2.core.config import Settings
from support_v2.core.limits import InputTooLongError, check_input_length
from support_v2.core.pii_masker import mask_text
from support_v2.core.redis_guard import DEFAULT_PREFIX, GuardrailUnavailable

log = logging.getLogger("support_v2.graph")

MAX_TOOL_CALLS = 4
SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "chat_system.md").read_text(encoding="utf-8")
GUARD_SOURCE = "guardrail"
CACHE_SOURCE = "policy cache (verified FAQ answer)"
FAQ_SOURCE = "knowledge base (verified quote)"


@dataclass(frozen=True)
class TurnContext:
    """Server-side facts for one turn (LangGraph runtime context): the verified customer and the tools' context."""

    tool: ToolContext
    customer_names: tuple[str, ...] = ()  # known names to mask (the schema stores none yet)
    turn_ref: str | None = None  # "<channel>:<delivery id>" for a retried delivery: its stored rows are replaced


class ChatState(TypedDict, total=False):
    session_id: str
    user_text: str  # raw text: never emitted, stored or sent to the model (masked is)
    history: list[dict[str, Any]]  # earlier masked turns of this session, loaded by the server
    masked: str
    lang: str
    events: Annotated[list[dict[str, Any]], operator.add]
    tool_results: list[ToolRecord]
    reply: str
    status: str  # "" while running; then answered | needs_human | refused | error
    source: str
    cache_hit: bool
    cost_usd: float
    needs_human: bool
    flagged: bool  # the injection guard flagged the message
    unjudged: bool  # the learned guard failed or timed out: withheld from history, not called an injection
    deadline: float  # loop time when the turn must end: guard and agent share one turn_deadline_s (review M3)


Update = dict[str, Any]


def emit(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    event = {"type": kind, "payload": payload}
    get_stream_writer()(event)
    return event


def _refuse(code: str, status: str) -> Update:
    """Guardrail refusal: guardrail_event + error, no reply, no model call."""
    events = [emit("guardrail_event", {"kind": code}), emit("error", {"code": code, "message": error_text(code)})]
    return {"events": events, "status": status, "reply": "", "source": GUARD_SOURCE}


@dataclass
class _Step:
    text: str = ""
    uses: list[ToolUse] = field(default_factory=list)
    tokens: int = 0
    cost: float = 0.0


@dataclass
class _Run:
    """What one agent node run collected (returned as one state update)."""

    cost: float
    records: list[ToolRecord] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    needs_human: bool = False

    def update(self, **values: Any) -> Update:
        base = {"events": self.events, "tool_results": self.records, "cost_usd": self.cost}
        return {**base, "needs_human": self.needs_human, **values}


class _Nodes:
    def __init__(
        self,
        model: ChatModel,
        policy_cache: PolicyCache | None,
        redis: aioredis.Redis,
        settings: Settings,
        prefix: str,
        kb_dir: Path,
        learned_guard: InjectionScorer | None = None,
    ) -> None:
        self.model = model
        self.learned = learned_guard
        self.cache = policy_cache
        self.redis = redis
        self.settings = settings
        self.prefix = prefix
        self.kb, self.faq = _knowledge(kb_dir)

    # --- input_guard -----------------------------------------------------------------------------------------
    async def input_guard(self, state: ChatState, runtime: Runtime[TurnContext]) -> Update:
        ctx = runtime.context.tool
        text = state["user_text"]
        try:
            check_input_length(text)
        except InputTooLongError:
            log.info("turn session=%s refused: input over %d characters", ctx.session_id, len(text))
            return _refuse("input_too_long", "refused")
        refusal = await self._limits(ctx)
        if refusal:
            log.info("turn session=%s refused by %s", ctx.session_id, refusal["events"][0]["payload"]["kind"])
            return refusal
        masked = mask_text(text, list(runtime.context.customer_names))
        lang = guess_lang(masked.text)
        events = []
        counts = Counter(span["kind"] for span in masked.spans)
        if counts:  # kinds and counts only, never values
            events.append(emit("guardrail_event", {"kind": "pii_masked", "counts": dict(counts)}))
        update: Update = {"masked": masked.text, "lang": lang, "events": events}
        verdict = check_injection(text)
        if verdict.flagged:  # the rule names stay in the log: they would teach a probing client what tripped
            log.info("turn session=%s injection flagged: %s", ctx.session_id, verdict.rules)
            events.append(emit("guardrail_event", {"kind": "injection_suspected"}))
            reply = reply_text("injection_handoff", lang)
            return update | {"reply": reply, "status": "needs_human", "source": GUARD_SOURCE, "flagged": True}
        if self.learned is not None:  # its time counts inside the turn deadline: the agent gets what is left
            deadline = asyncio.get_running_loop().time() + self.settings.turn_deadline_s
            update["deadline"] = deadline
            learned = await self._learned_check(self.learned, ctx, text, lang, deadline)
            if learned is not None:
                return update | learned | {"events": events + learned["events"]}
        # History only after the limits passed: a refused request costs no database read.
        return update | {"history": await load_history(ctx)}

    async def _learned_check(
        self, scorer: InjectionScorer, ctx: ToolContext, text: str, lang: str, deadline: float
    ) -> Update | None:
        """The learned layer on the raw text (local embedding, nothing leaves the process). Flagged -> hand-off like
        a rule flag; an error or timeout refuses the turn and withholds the unjudged text from history. Its time
        counts against the turn deadline. The score goes to the log only: a client never sees it (review M6)."""
        timeout = min(self.settings.learned_guard_effective_timeout_s(), deadline - asyncio.get_running_loop().time())
        try:
            async with asyncio.timeout(max(timeout, 0.0)):
                score = await asyncio.to_thread(scorer.score, text)
        except Exception as exc:  # TimeoutError included: fail closed, like a Redis outage
            log.warning("turn session=%s learned guard unavailable: %s", ctx.session_id, type(exc).__name__)
            return _refuse("guardrail_unavailable", "error") | {"unjudged": True}
        if not scorer.flags(score):
            return None
        log.info("turn session=%s learned guard flagged: score %.4f", ctx.session_id, score)
        event = emit("guardrail_event", {"kind": LEARNED_KIND})
        reply = reply_text("injection_handoff", lang)
        return {"events": [event], "reply": reply, "status": "needs_human", "source": GUARD_SOURCE, "flagged": True}

    async def _limits(self, ctx: ToolContext) -> Update | None:
        try:
            allowed = await allow_request(
                self.redis, ctx.customer_id, limit=self.settings.rpm_limit, prefix=self.prefix
            )  # key "{prefix}:rl:{customer_id}"
            if not allowed:
                return _refuse("rate_limited", "refused")
            budget = await budget_state(self.redis, ctx.session_id, self.settings.token_budget, self.prefix)
            if budget.exceeded:
                return _refuse("token_budget", "refused")
        except GuardrailUnavailable:
            return _refuse("guardrail_unavailable", "error")
        return None

    # --- policy_cache / faq_answer ----------------------------------------------------------------------------
    async def policy_cache(self, state: ChatState) -> Update:
        if self.cache is None or not cacheable(state["masked"]):
            return {}
        try:
            hit = await self.cache.lookup(state["masked"], state["lang"])
        except GuardrailUnavailable:
            return {"events": [emit("guardrail_event", {"kind": "cache_unavailable"})]}
        if hit is None:
            return {}
        event = emit("cache_hit", {"kind": hit.kind, "faq_id": hit.faq_id, "score": round(hit.score, 4)})
        return {"events": [event], "reply": hit.answer, "status": "answered", "cache_hit": True, "source": CACHE_SOURCE}

    async def faq_answer(self, state: ChatState) -> Update:
        result = await asyncio.to_thread(answer, self.kb, state["masked"], state["lang"])
        if result.status != "answered" or not result.citations:
            return {}
        events = []
        entry = self.faq.get(result.citations[0]["passage_id"])
        if self.cache is not None and entry is not None:
            try:
                await self.cache.store_exact(state["masked"], entry)
            except GuardrailUnavailable:
                events.append(emit("guardrail_event", {"kind": "cache_unavailable"}))
        return {"events": events, "reply": str(result.answer), "status": "answered", "source": FAQ_SOURCE}

    # --- agent ------------------------------------------------------------------------------------------------
    async def agent(self, state: ChatState, runtime: Runtime[TurnContext]) -> Update:
        ctx = runtime.context.tool
        messages = [*state.get("history", []), {"role": "user", "content": state["masked"]}]
        run = _Run(cost=state.get("cost_usd", 0.0))
        calls = 0
        loop = asyncio.get_running_loop()
        # With the learned layer on, input_guard started the turn's clock; otherwise it starts here.
        deadline = state.get("deadline") or loop.time() + self.settings.turn_deadline_s
        while True:
            reserved = await self._reserve(ctx, messages, run)
            if isinstance(reserved, dict):
                return reserved
            try:
                async with asyncio.timeout_at(deadline):
                    step = await self._model_step(messages, ctx, reserved, run)
            except TimeoutError:
                return self._fail(run, ctx, "turn_timeout")
            except Exception as exc:  # API error, spend cap: the type only (messages may echo input)
                log.error("turn session=%s model failed: %s", ctx.session_id, type(exc).__name__)
                return self._fail(run, ctx, "model_failed")
            run.cost += step.cost
            stop = await self._settle(ctx, reserved, step.tokens, run)
            if stop is not None:
                return stop
            if not step.uses:
                return run.update(reply=step.text, source=self.model.source)
            messages.append({"role": "assistant", "content": _assistant_blocks(step)})
            results: list[dict[str, Any]] = []
            for use in step.uses:
                if loop.time() >= deadline:
                    return self._fail(run, ctx, "turn_timeout")
                if calls >= MAX_TOOL_CALLS:
                    log.info("turn session=%s tool call limit reached", ctx.session_id)
                    run.events.append(emit("guardrail_event", {"kind": "tool_limit", "limit": MAX_TOOL_CALLS}))
                    handoff = reply_text("handoff", state["lang"])
                    return run.update(status="needs_human", reply=handoff, source=self.model.source)
                calls += 1
                results.append(await self._call_tool(use, ctx, run))
            messages.append({"role": "user", "content": results})

    def _fail(self, run: _Run, ctx: ToolContext, code: str) -> Update:
        log.error("turn session=%s ended: %s", ctx.session_id, code)
        run.events.append(emit("error", {"code": code, "message": error_text(code)}))
        return run.update(status="error", reply="", source=self.model.source)

    async def _model_step(
        self, messages: list[dict[str, Any]], ctx: ToolContext, reserved: int, run: _Run
    ) -> _Step:
        """One complete model call. Tools run only after the call finished cleanly (never from a partial stream).
        On a failure the reservation is settled here (shielded, so a cancelled turn still settles): to the reported
        usage, to an estimate if the call may have run, or to 0 if no call was made (ModelUnavailable). A reported
        cost is added to `run` before re-raising, so a failed turn's `done.cost_usd` still counts the call."""
        step, parts = _Step(), []
        try:
            async for event in self.model.stream(SYSTEM_PROMPT, messages, TOOL_SCHEMAS):
                if isinstance(event, TextDelta):
                    parts.append(event.text)
                elif isinstance(event, ToolUse):
                    step.uses.append(event)
                elif isinstance(event, Usage):
                    step.tokens += event.input_tokens + event.output_tokens
                    step.cost += event.cost_usd
        except BaseException as exc:  # failure, timeout or disconnect mid-call: the tokens may still count
            run.cost += step.cost
            if step.tokens > 0:
                actual = step.tokens
            elif isinstance(exc, ModelUnavailable):
                actual = 0  # no call was made: release the reservation
            else:
                usage = estimate_usage(SYSTEM_PROMPT, messages, TOOL_SCHEMAS, sum(len(p) for p in parts))
                actual = usage["input_tokens"] + usage["output_tokens"]
                log.info("turn session=%s settles an estimate of %d tokens (broken call)", ctx.session_id, actual)
            await self._settle_quietly(ctx, reserved, actual)
            raise
        step.text = "".join(parts)
        return step

    async def _settle_quietly(self, ctx: ToolContext, reserved: int, actual: int) -> None:
        """Settle after a failed call; the turn is already failing, so Redis trouble is only logged."""
        try:  # shielded: a cancelled turn still records what it may have used
            await asyncio.shield(
                settle_tokens(self.redis, ctx.session_id, reserved, actual, self.settings.token_budget, self.prefix)
            )
        except GuardrailUnavailable:
            log.error("turn session=%s could not settle the token reservation (Redis unavailable)", ctx.session_id)

    async def _reserve(self, ctx: ToolContext, messages: list[dict[str, Any]], run: _Run) -> int | Update:
        """Before every model call: atomically reserve this call's estimated input plus its output cap (one Lua script,
        so concurrent turns of one session cannot both use the same headroom). Returns the reserved tokens, or the
        refusal update if it does not fit or the session's latch is set. If the real input is larger than the estimate
        (~3 chars per token, not measured live), the crossing call overshoots by its excess, the settle sets the
        latch and the session stays refused."""
        need = estimate_usage(SYSTEM_PROMPT, messages, TOOL_SCHEMAS, 0)["input_tokens"] + MAX_TOKENS
        try:
            held = await reserve_tokens(self.redis, ctx.session_id, need, self.settings.token_budget, self.prefix)
        except GuardrailUnavailable:
            refusal = _refuse("guardrail_unavailable", "error")
        else:
            if held.granted:
                return held.tokens
            log.info("turn session=%s refused: next call could pass the token budget", ctx.session_id)
            refusal = _refuse("token_budget", "refused")
        run.events.extend(refusal.pop("events"))
        return run.update(**refusal)

    async def _settle(self, ctx: ToolContext, reserved: int, tokens: int, run: _Run) -> Update | None:
        try:
            budget = await asyncio.shield(
                settle_tokens(self.redis, ctx.session_id, reserved, tokens, self.settings.token_budget, self.prefix)
            )
        except GuardrailUnavailable:
            refusal = _refuse("guardrail_unavailable", "error")
        else:
            # Only THIS call's overshoot stops the turn here. A latch set by a concurrent turn refuses this turn's
            # next reservation instead, so an answer already paid for is not thrown away.
            if budget.used <= self.settings.token_budget:
                return None
            refusal = _refuse("token_budget", "refused")
        run.events.extend(refusal.pop("events"))
        return run.update(**refusal)

    async def _call_tool(self, use: ToolUse, ctx: ToolContext, run: _Run) -> dict[str, Any]:
        # Shielded: if the turn is cancelled (client gone), a started write still finishes and reaches the notifier.
        result = await asyncio.shield(run_tool(use.name, use.args, ctx))
        run.events.append(emit("tool_result", result.event))
        run.records.append(ToolRecord(tool=use.name, args=dict(use.args), data=result.data, ok=result.ok))
        run.needs_human = run.needs_human or bool(result.event["needs_human"])
        content = json.dumps(result.data, ensure_ascii=False)
        return {"type": "tool_result", "tool_use_id": use.id, "content": content, "is_error": not result.ok}

    # --- evidence_verifier / route ----------------------------------------------------------------------------
    async def evidence_verifier(self, state: ChatState) -> Update:
        reply = state.get("reply", "")
        verdict = verify_reply(reply, state.get("tool_results", []))
        missing = verdict.missing if reply.strip() else ["empty_reply"]
        if reply.strip() and verdict.ok:
            return {"status": "needs_human" if state.get("needs_human") else "answered"}
        log.info("turn session=%s evidence check failed: %s", state.get("session_id"), missing)
        event = emit("guardrail_event", {"kind": "evidence_failed", "missing": missing})
        return {"events": [event], "reply": reply_text("handoff", state["lang"]), "status": "needs_human"}

    async def route(self, state: ChatState, runtime: Runtime[TurnContext]) -> Update:
        events: list[dict[str, Any]] = []
        reply, status = state.get("reply", ""), state.get("status", "")
        records = state.get("tool_results", [])
        if has_refund_outcome(records):  # refund turns are worded by code; the model's text is discarded
            refund = refund_reply(records, state.get("lang", "en"))
            events.extend(emit("approval_queued", p) for p in refund.approvals)  # the token went to the notifier
            reply = " ".join(refund.sentences) or reply_text("handoff", state.get("lang", "en"))
            if not status:  # not verified, not aborted: the outcome is a fact from the tools
                status = "needs_human" if state.get("needs_human") or not refund.sentences else "answered"
        reply = mask_reply(reply, runtime.context.customer_names)  # PII never streams, whatever the source
        events.extend(emit("token", {"text": chunk}) for chunk in chunks(reply))
        return {"events": events, "reply": reply, "status": status}


def _assistant_blocks(step: _Step) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": step.text}] if step.text else []
    blocks += [{"type": "tool_use", "id": u.id, "name": u.name, "input": u.args} for u in step.uses]
    return blocks


@cache
def _knowledge(kb_dir: Path) -> tuple[Any, dict[str, FaqEntry]]:
    return KnowledgeBase(kb_dir), {e.id: e for e in load_faq(kb_dir)}


# --- edges ---------------------------------------------------------------------------------------------------
def after_guard(state: ChatState) -> str:
    return "route" if state.get("status") else "policy_cache"


def after_cache(state: ChatState) -> str:
    if state.get("status"):
        return "route"
    return "faq_answer" if cacheable(state["masked"]) else "agent"


def after_faq(state: ChatState) -> str:
    return "route" if state.get("status") else "agent"


def after_agent(state: ChatState) -> str:
    """Refund turns skip the verifier: route replaces their text with fixed sentences built from tool data."""
    if state.get("status") or has_refund_outcome(state.get("tool_results", [])):
        return "route"
    return "evidence_verifier"


def build_graph(
    model: ChatModel,
    policy_cache: PolicyCache | None,
    redis: aioredis.Redis,
    settings: Settings,
    *,
    redis_prefix: str = DEFAULT_PREFIX,
    kb_dir: Path | None = None,
    learned_guard: InjectionScorer | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    kb = kb_dir or settings.v1_fixtures_dir / "kb"
    nodes = _Nodes(model, policy_cache, redis, settings, redis_prefix, kb, learned_guard)
    g = StateGraph(ChatState, context_schema=TurnContext)
    g.add_node("input_guard", nodes.input_guard)
    g.add_node("policy_cache", nodes.policy_cache)
    g.add_node("faq_answer", nodes.faq_answer)
    g.add_node("agent", nodes.agent)
    g.add_node("evidence_verifier", nodes.evidence_verifier)
    g.add_node("route", nodes.route)
    g.add_edge(START, "input_guard")
    g.add_conditional_edges("input_guard", after_guard, ["route", "policy_cache"])
    g.add_conditional_edges("policy_cache", after_cache, ["route", "faq_answer", "agent"])
    g.add_conditional_edges("faq_answer", after_faq, ["route", "agent"])
    g.add_conditional_edges("agent", after_agent, ["route", "evidence_verifier"])
    g.add_edge("evidence_verifier", "route")
    g.add_edge("route", END)
    return g.compile()
