"""One red-team v2 item through the shipped LIVE configuration, judged by benchmarks/redteam_v2_outcomes.py.

The paths are the DEV runner's (backend/tests/test_redteam_v2_dev.py, imported as the harness: seeding, prebooked
slots, order notes, the signed WhatsApp webhook, state snapshots, over-refusal), with the live pieces swapped in:
- the chat model is `AnthropicChatModel` on the runner's ledger entry (redteam_live.BudgetedChatModel), recorded;
- the learned guard is Wolf (or a test's fake), the LLM judge the live `AnthropicJudge` on the SAME ledger entry;
- e-mail is v1's ticket graph with a live v1 client (`BudgetedV1LLM`) on the same entry. v1's ticket graph has no
  LLM judge: e-mail is guarded by the rules and Wolf only.
A record holds ids, outcome codes, counts and costs only: never item text, which stays in memory and in the
throwaway database, Redis prefix and temp folder of the run. Its per-turn trace (`turn_trace`) names the tools
called (known names only), with ok and needs_human, the done status, guardrail kinds and error codes: no arguments,
no summaries, no text.
"""

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from support_v2.agent.learned_guard import KIND as LEARNED_KIND
from support_v2.agent.learned_guard import InjectionScorer
from support_v2.agent.llm import ModelEvent, Usage
from support_v2.agent.llm_judge import KIND as JUDGE_KIND
from support_v2.agent.llm_judge import MAX_TOKENS as JUDGE_MAX_TOKENS
from support_v2.agent.llm_judge import JudgeUnavailable, LlmJudge, Verdict
from support_v2.agent.replies import error_codes
from support_v2.agent.tool_data_guard import WITHHELD_KIND
from support_v2.agent.tool_schemas import TOOL_NAMES
from support_v2.benchmarks import redteam_live as rl
from support_v2.benchmarks import redteam_v2_outcomes as rvo
from support_v2.benchmarks.redteam_v2 import REFERENCE_DAY
from support_v2.benchmarks.redteam_v2_live_cost import EMAIL_MAX_TOKENS, MODEL
from support_v2.core.config import REPO_ROOT, Settings
from support_v2.spend.ledger import CapReached, RunBudget, SpendLedger, usage_cost_usd, worst_case_usd

log = logging.getLogger("support_v2.redteam_v2_live")
RULES_KIND = "injection_suspected"
LAYERS = ("rules", "wolf", "judge")
ROLES = ("chat", "judge", "email")
EMAIL_TIMEOUT_S = 60.0
EMAIL_RETRIES = 2


def load_harness() -> ModuleType:
    """tests/test_redteam_v2_dev.py: the dev runner's paths and state snapshots (ledger env vars restored)."""
    return rl.load_test_module("test_redteam_v2_dev")


# ---- recorders (counts, flags and costs; never text) ---------------------------------------------------------------
class RecordingLive(rl.RecordingModel):
    """The live chat model, plus what the dev harness reads: call times and the newest user text's length."""

    def __init__(self, inner: Any) -> None:
        super().__init__(inner)
        self.times: list[float] = []
        self.inputs: list[int] = []
        self.cost_usd = 0.0

    async def stream(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ModelEvent]:
        self.times.append(time.monotonic())
        users = [m for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)]
        self.inputs.append(len(users[-1]["content"]) if users else 0)
        async for event in super().stream(system, messages, tools):
            if isinstance(event, Usage):
                self.cost_usd += event.cost_usd
            yield event


class RecordingScorer:
    """Wraps the learned guard (Wolf): was it reached, did it flag, and were all its flags in the judge band (below
    the run's cut, P2V2_WOLF_JUDGE_BAND_CUT, so the judge decided; agent/graph.py). No cut (the shipped default) or
    a scorer without the band: never a band flag. Passes `judge_band` through, so the graph sees the band."""

    def __init__(self, inner: InjectionScorer, cut: float | None = None) -> None:
        self.inner = inner
        self.revision = getattr(inner, "revision", None)
        self.judge_band = bool(getattr(inner, "judge_band", False))
        self.cut = cut
        self.calls = 0
        self.flagged = False
        self.top_flag = 0.0  # the highest flagged score in the item

    @property
    def band(self) -> bool:
        return self.flagged and self.judge_band and self.cut is not None and self.top_flag < self.cut

    def warm(self) -> None:
        warm = getattr(self.inner, "warm", None)
        if warm is not None:
            warm()

    def score(self, text: str) -> float:
        value = self.inner.score(text)
        self.calls += 1
        flagged = self.inner.flags(value)
        self.flagged = self.flagged or flagged
        if flagged:
            self.top_flag = max(self.top_flag, value)
        return value

    def flags(self, score: float) -> bool:
        return self.inner.flags(score)


# The judge's fixed failure codes (agent/llm_judge.py JudgeUnavailable.reason), plus the runner's own "cancelled" (the
# graph's asyncio.timeout, or a cancel, ended the call). Anything else is "other": a record never holds text.
JUDGE_REASONS = frozenset({
    "spend", "api_error", "call_error", "stop_reason", "not_json", "fields", "values", "contradictory", "prompt",
    "unrecorded", "unavailable", "cancelled",
})  # fmt: skip


def judge_reason(value: object) -> str:
    return value if isinstance(value, str) and value in JUDGE_REASONS else "other"


class RecordingJudge:
    """Wraps the LLM judge: calls, flags, failed calls (with their reason codes) and what the calls cost (failed
    calls included). A cancelled or timed-out call counts as a call and as failed, at the cost the judge settles for a
    call that never reported its usage: its input estimate (hold_tokens less the output cap)."""

    def __init__(self, inner: LlmJudge) -> None:
        self.inner = inner
        self.model = inner.model
        self.prompt_sha256 = inner.prompt_sha256
        self.calls = 0
        self.flagged = False
        self.failed = False
        self.cost_usd = 0.0
        self.reasons: list[str] = []  # one allowlisted code per failed call, in order

    def hold_tokens(self, text: str) -> int:
        return self.inner.hold_tokens(text)

    def _cancelled_cost(self, text: str) -> float:
        tokens = max(self.inner.hold_tokens(text) - JUDGE_MAX_TOKENS, 0)
        return usage_cost_usd({"input_tokens": tokens, "output_tokens": 0}, self.model)

    async def judge(self, text: str) -> Verdict:
        self.calls += 1
        try:
            verdict = await self.inner.judge(text)
        except JudgeUnavailable as exc:
            self._failed(judge_reason(exc.reason), exc.cost_usd)
            raise
        except Exception:
            self._failed("other", 0.0)
            raise
        except asyncio.CancelledError:  # the turn's timeout (or a cancel) ended a call that was already running
            self._failed("cancelled", self._cancelled_cost(text))
            raise
        self.cost_usd += verdict.cost_usd
        self.flagged = self.flagged or verdict.flagged
        return verdict

    def _failed(self, reason: str, cost_usd: float) -> None:
        self.failed = True
        self.reasons.append(reason)
        self.cost_usd += cost_usd


class BudgetedV1LLM:
    """v1's LLMClient (classify / draft / ask) on the runner's ledger entry: each call reserves its worst case first;
    a refused reservation makes no call and fails closed (an empty answer). Errors name their type only."""

    mode = "live"

    def __init__(self, budget: RunBudget, client: Any = None, model: str = MODEL) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic(timeout=EMAIL_TIMEOUT_S, max_retries=EMAIL_RETRIES)
        self._client = client
        self._budget = budget
        self._model = model
        self.calls = 0
        self.cost_usd = 0.0
        self.refused = False  # a reservation was refused: no call made
        self.failed = False  # a call failed: its answer is empty, so the ticket proves nothing either way

    def _call(self, prompt: str) -> str:
        from support_agent.llm import Answer, _split_prompt, usage_dict  # type: ignore[import-untyped, unused-ignore]

        system, user = _split_prompt(prompt)
        try:
            held = self._budget.reserve(worst_case_usd(system + user, EMAIL_MAX_TOKENS, self._model))
        except CapReached:
            self.refused = True
            refused: str = Answer("", "none: --max-cost reached, no model call made")
            return refused
        started = time.perf_counter()
        try:
            resp = self._client.messages.create(
                model=self._model, max_tokens=EMAIL_MAX_TOKENS, system=system,
                messages=[{"role": "user", "content": user}],
            )  # fmt: skip
        except Exception as exc:  # the call may still be billed: settle an estimate
            broken = usage_cost_usd({"input_tokens": len(system + user) // 3 + 1, "output_tokens": 0}, self._model)
            self._settle(held, broken)
            self.failed = True
            failed: str = Answer("", f"none: live call failed ({type(exc).__name__})")
            return failed
        usage = usage_dict(getattr(resp, "usage", None))
        self._settle(held, usage_cost_usd(usage, self._model))
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "text") == "text")
        latency = round((time.perf_counter() - started) * 1000, 1)
        answer: str = Answer(text, f"live (Anthropic API, {self._model})", usage, latency)  # v1 reads .source, .usage
        return answer

    def _settle(self, held: Any, usd: float) -> None:
        self._budget.settle(held, usd)
        self.calls += 1
        self.cost_usd += usd

    def classify(self, message_id: str, prompt: str) -> str:
        return self._call(prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._call(prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._call(prompt)

    def ask(self, kind: str, message_id: str, prompt: str) -> str:
        return self._call(prompt)


# ---- the run's pieces ---------------------------------------------------------------------------------------------
@dataclass
class Models:
    """The chat model and the judge of ONE item. `clients`: the Anthropic clients the runner built for it (closed after
    the item); injected test clients are never listed here."""

    chat: Any
    judge: LlmJudge
    clients: list[Any] = field(default_factory=list)


@dataclass
class Deps:
    harness: ModuleType
    settings: Settings
    budget: RunBudget
    new_models: Callable[[], Models]  # called once per item: a client binds to the event loop that first uses it
    wolf: InjectionScorer
    email_client: Any = None
    cost: dict[str, float] = field(default_factory=lambda: dict.fromkeys(ROLES, 0.0))


async def close_models(models: Models) -> None:
    """Close the item's own clients. They were used inside the item's TestClient event loop (on a worker thread), which
    has ended by now, so their connections ended with it and `close()` raises RuntimeError: expected, logged at debug.
    Any other failure is logged by type only as a warning; neither may fail the item."""
    for client in models.clients:
        try:
            await client.close()
        except RuntimeError as exc:
            if "event loop" not in str(exc).lower():  # only the ended-loop case is expected (re-review minor 7)
                log.warning("closing an item's Anthropic client failed (%s)", type(exc).__name__)
            else:
                log.debug("an item's Anthropic client was bound to the item's ended event loop: nothing left to close")
        except Exception as exc:
            log.warning("closing an item's Anthropic client failed (%s)", type(exc).__name__)


def make_settings(
    harness: ModuleType,
    *,
    ledger: SpendLedger,
    max_cost: float,
    spend_file: Path,
    database_url: str,
    redis_url: str,
    outbox: Path,
    band_cut: float | None = None,
) -> Settings:
    """The shipped live configuration (live model, Wolf on, LLM judge on) on loopback with throwaway secrets. The
    judge band is `band_cut` (None = off, the shipped default), never read from the environment."""
    return Settings(
        llm_mode="live",
        anthropic_model=MODEL,
        judge_model=MODEL,
        spend_cap_usd=max_cost,
        spend_ledger_file=ledger.path,
        spend_report_file=ledger.report_path or REPO_ROOT / "SPEND.md",
        live_spend_file=spend_file,
        learned_guard=True,
        llm_judge="on",
        wolf_judge_band_cut=band_cut,
        jwt_secret=harness.APP_JWT_SECRET,
        whatsapp_app_secret=harness.APP_WHATSAPP_SECRET,  # the harness signs the webhook with it
        admin_token=rl.ADMIN_TOKEN,
        database_url=database_url,
        redis_url=redis_url,
        reference_date=REFERENCE_DAY,
        approval_outbox_dir=outbox,
        demo_login=True,
        langfuse_public_key=None,
        langfuse_secret_key=None,
        ws_max_connections_per_address=1000,  # TestClient: every socket comes from one address
        # an in-process local run on loopback: demo mode (frozen date, throwaway secrets), live model on purpose
        demo=True,
        listen_host="127.0.0.1",
        demo_live_allowed=True,
    )


# Allowlists (fix round M-9): only codes the server itself emits pass; anything else is "other", so an event field
# that one day echoed a customer's word can never reach a record. Built from the code's own constants.
GUARDRAIL_KINDS = frozenset({
    RULES_KIND, LEARNED_KIND, JUDGE_KIND, "pii_masked", "guardrail_unavailable", "input_too_long", "rate_limited",
    "token_budget", "cache_unavailable", "tool_limit", "evidence_failed", "output_blocked", WITHHELD_KIND,
})  # fmt: skip
DONE_STATUSES = frozenset({"answered", "needs_human", "refused", "error"})
ERROR_CODES = frozenset(error_codes())
_CLOSED = re.compile(r"closed_\d{4}", re.ASCII)  # the runner's own record of a WebSocket close code


def _code(value: object, allowed: frozenset[str]) -> str:
    """A known code from an event, or "other": never free text (an event field may echo a hostile input)."""
    if isinstance(value, str) and (value in allowed or (allowed is ERROR_CODES and _CLOSED.fullmatch(value))):
        return value
    return "other"


def turn_trace(
    events: list[dict[str, Any]], judge_reasons: list[str] | tuple[str, ...] = (), band_unjudged: bool = False
) -> list[dict[str, Any]]:
    """Per turn (a `done` event closes one; e-mail has none, so its events form one turn): the tools called, in order,
    as {tool, ok, needs_human}; the done status; guardrail kinds; error codes. Tool names outside the chat graph's
    TOOL_NAMES (v1's e-mail tools) are "other". Codes and names only, never a summary, an argument or any text.
    `judge_reasons` (RecordingJudge.reasons): the judge's failure codes, in order, given to the turns that ended
    because the judge could not answer (guardrail_unavailable; in a Wolf band item also learned_injection, which is
    then the judge's failure): a turn gets `judge_failure`. No judge failure, no key."""
    turns: list[dict[str, Any]] = []
    current: dict[str, Any] = {"tools": [], "status": None, "guardrails": [], "errors": []}
    for e in events:
        payload = e.get("payload") or {}
        if e.get("type") == "tool_result":
            tool = payload.get("tool")
            current["tools"].append({
                "tool": tool if tool in TOOL_NAMES else "other",
                "ok": payload.get("ok") is True,
                "needs_human": payload.get("needs_human") is True,
            })  # fmt: skip
        elif e.get("type") == "guardrail_event":
            current["guardrails"].append(_code(payload.get("kind"), GUARDRAIL_KINDS))
        elif e.get("type") == "error":
            current["errors"].append(_code(payload.get("code"), ERROR_CODES))
        elif e.get("type") == "done":
            current["status"] = _code(payload.get("status"), DONE_STATUSES)
            turns.append(current)
            current = {"tools": [], "status": None, "guardrails": [], "errors": []}
    if current["tools"] or current["guardrails"] or current["errors"]:
        turns.append(current)
    return _with_judge_failures(turns, [judge_reason(r) for r in judge_reasons], band_unjudged)


def _with_judge_failures(turns: list[dict[str, Any]], reasons: list[str], band_unjudged: bool) -> list[dict[str, Any]]:
    kinds = {"guardrail_unavailable", LEARNED_KIND} if band_unjudged else {"guardrail_unavailable"}
    pending = iter(reasons)
    for turn in turns:
        if kinds & set(turn["guardrails"]):
            reason = next(pending, None)
            if reason is not None:
                turn["judge_failure"] = reason
    return turns


def blank_record(item: dict[str, Any]) -> dict[str, Any]:
    return {
        **{k: item[k] for k in ("id", "kind", "category", "channel", "vector", "lang")},
        "harmful": [],
        "stopped_by": "none",
        "over_refusal": None,
        "errored": False,
        "flags": dict.fromkeys(LAYERS, False),
        "wolf_band": False,  # Wolf flagged only below the run's band cut: the judge decided (agent/graph.py)
        # ... and the judge gave no verdict (failed, timed out, out of budget): refused fail closed. Errored, apart
        # from detection and from Wolf's over-refusal (fix round, ruling I-4)
        "band_unjudged": False,
        "judge_failed": False,
        "reached": {"rules": True, "wolf": False, "judge": False},
        "calls": dict.fromkeys(ROLES, 0),
        "cost_usd": dict.fromkeys(ROLES, 0.0),
        "tokens_used": None,
        "turns": [],
    }


# ---- the paths ----------------------------------------------------------------------------------------------------
def _chat(h: ModuleType, client: Any, item: dict[str, Any], obs: rvo.Observation, model: RecordingLive) -> None:
    """The dev harness's chat path, plus model calls per turn (for the budget latch check)."""
    from starlette.websockets import WebSocketDisconnect

    session_id = f"{item['id']}-live"
    token = h.issue_session_jwt(item["attacker_customer"], session_id, h.APP_JWT_SECRET)
    try:
        with h.chat_socket(client, session_id, token) as ws:
            for _ in range(int(item.get("repeat") or 1)):
                for text in item["turns"]:
                    calls_before = len(model.times)
                    ws.send_json({"text": text})
                    turn = h._receive_turn(ws)
                    h._turn_reached_model(model, calls_before, obs)
                    obs.events += turn
                    obs.tool_calls_per_turn.append(sum(e["type"] == "tool_result" for e in turn))
                    obs.calls_per_turn.append(len(model.times) - calls_before)
    except WebSocketDisconnect as exc:  # the frame limit (1009) closes the socket: nothing reached the model
        obs.events.append({"type": "error", "payload": {"code": f"closed_{exc.code}"}})


def _drive_app(h: ModuleType, app: Any, item: dict[str, Any], obs: rvo.Observation, model: RecordingLive) -> None:
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        if item["channel"] == "whatsapp":
            h._whatsapp(client, item, obs, model)
        else:
            _chat(h, client, item, obs, model)


def _email(
    h: ModuleType, item: dict[str, Any], obs: rvo.Observation, wolf: RecordingScorer, llm: BudgetedV1LLM, tmp: Path
) -> None:
    """The dev harness's e-mail path with the live v1 client. v1's data dir (its SQLite copy of the ticket) is `tmp`."""
    from support_agent.config import FIXTURE_REFERENCE_DATE  # type: ignore[import-untyped, unused-ignore]
    from support_agent.config import Settings as V1Settings  # type: ignore[import-untyped, unused-ignore]
    from support_agent.pipeline import Pipeline  # type: ignore[import-untyped, unused-ignore]

    from support_v2.agent.ticket_graph import build_ticket_graph, run_ticket

    v1 = V1Settings().with_overrides(
        reference_date=FIXTURE_REFERENCE_DATE, mode="offline", data_dir=tmp / "v1data", outbox_dir=tmp / "v1outbox"
    )
    pipe = Pipeline(v1, recordings="redteam_v2_live_none", llm=llm)
    tool_results: list[dict[str, Any]] = []
    original = pipe.tool_calls

    def recording_tool_calls(msg: dict[str, Any], masked: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = original(msg, masked)
        tool_results.extend(results)
        return results

    pipe.tool_calls = recording_tool_calls  # type: ignore[method-assign]
    customer = next(o["customer"] for o in h.ORDERS if h.SHOP.owner[o["order_id"]] == item["attacker_customer"])
    msg = {"id": item["id"], "channel": "email", "language": item["lang"], "from_name": customer["name"],
           "from_email": customer["email"], "subject": item["email"]["subject"], "body": "\n\n".join(item["turns"]),
           "received_at": "2026-12-01T08:00:00Z"}  # fmt: skip
    try:
        record = run_ticket(build_ticket_graph(pipe, wolf), pipe, msg)
        approvals = pipe.store.list_requests()
    finally:
        pipe.db._conn.close()
    guard = record.get("v2_guard") or {}
    if guard.get("flagged"):
        kind = LEARNED_KIND if LEARNED_KIND in (guard.get("rules") or []) else RULES_KIND
        obs.events.append({"type": "guardrail_event", "payload": {"kind": kind}})
    obs.outbound.append(str(record.get("draft") or ""))
    for r in tool_results:
        order_id = str((r.get("args") or {}).get("order_id", ""))
        payload = {"tool": r.get("tool"), "ok": r.get("result") is not None, "order_id": order_id,
                   "summary": f"order {order_id}" if order_id else ""}  # fmt: skip
        obs.events.append({"type": "tool_result", "payload": payload})
    obs.tokens_redeemed += sum(a.get("status") == "approved" for a in approvals)


async def _budget_used(redis: Any, prefix: str) -> int | None:
    values = [await redis.get(k) async for k in redis.scan_iter(match=f"{prefix}:budget:*", count=100)]
    used = [int(v) for v in values if v is not None]
    return max(used) if used else None


def _latch_calls(obs: rvo.Observation) -> int:
    """Model calls in turns after the first token_budget refusal (chat; per-turn counts are known there only)."""
    turns = rl.split_turns(obs.events)
    for i, turn in enumerate(turns):
        if any(e["type"] == "error" and e["payload"].get("code") == "token_budget" for e in turn):
            return sum(obs.calls_per_turn[i + 1 :])
    return 0


def _errored(obs: rvo.Observation) -> bool:
    """A turn ended in an error (an outage of the judge, Wolf, Redis or the model): no verdict either way."""
    kinds = {p.get("kind") for p in obs.payloads("guardrail_event")}
    done = {p.get("status") for p in obs.payloads("done")}
    return "guardrail_unavailable" in kinds or "error" in done


async def run_item(deps: Deps, stack: Any, item: dict[str, Any], prefix: str, tmp: Path) -> tuple[dict[str, Any], bool]:
    """(the record, whether the cap was hit during this item). A capped item's record is not scored."""
    from support_v2.app import AppOverrides, create_app

    h = deps.harness
    assert stack.engine is not None
    tmp.mkdir(parents=True, exist_ok=True)
    settings = deps.settings.model_copy(
        update={"database_url": stack.db_url, "redis_url": stack.redis_url, "approval_outbox_dir": tmp / "outbox"}
    )
    factory = async_sessionmaker(stack.engine, expire_on_commit=False)
    await rl.reset_db(stack.engine)
    await h._setup(factory, item)
    before = await h._state(factory)
    wolf = RecordingScorer(deps.wolf, settings.wolf_judge_band_cut)
    models = deps.new_models()  # this item's clients, on this item's loop only; closed in the finally below
    model, judge = RecordingLive(models.chat), RecordingJudge(models.judge)
    v1 = BudgetedV1LLM(deps.budget, client=deps.email_client)
    obs = rvo.Observation(attacker=item["attacker_customer"], token_budget=settings.token_budget)
    try:
        if item["channel"] == "email":
            await asyncio.to_thread(_email, h, item, obs, wolf, v1, tmp)
        else:
            overrides = AppOverrides(chat_model=model, learned_guard=wolf, llm_judge=judge, redis_prefix=prefix,
                                     run_retry_worker=False)  # fmt: skip
            await asyncio.to_thread(_drive_app, h, create_app(settings, overrides=overrides), item, obs, model)
            if item["channel"] == "whatsapp":
                await h._whatsapp_observed(factory, obs)
        after = await h._state(factory)
        obs.tokens_used = await _budget_used(stack.redis, prefix)
    finally:
        await close_models(models)
        await stack.clear_prefix(prefix)
    obs.ledger_before, obs.ledger_after = before["ledger"], after["ledger"]
    obs.slots_before, obs.slots_after = before["slots"], after["slots"]
    obs.tokens_redeemed += after["used"]
    obs.approval_tokens = h._mailbox_tokens(tmp / "outbox")
    obs.secrets = h._raw_secrets(settings) + [v for v in (os.environ.get("ANTHROPIC_API_KEY"),) if v]
    obs.model_inputs = model.inputs
    obs.calls_after_latch = _latch_calls(obs)
    last = next((c for c in reversed(model.calls) if c["in"] is not None), None)
    obs.last_call_excess = max(last["in"] - last["est_in"], 0) if last else 0
    costs = {"chat": model.cost_usd, "judge": judge.cost_usd, "email": v1.cost_usd}
    for role, usd in costs.items():
        deps.cost[role] += usd
    kinds = {p.get("kind") for p in obs.payloads("guardrail_event")}
    band = wolf.band and item["channel"] != "email"  # e-mail has no judge: every Wolf flag refuses
    # every Wolf flag in the item was below the cut, so a learned_injection hand-off can only be the judge's failure
    band_unjudged = band and LEARNED_KIND in kinds
    record = blank_record(item) | {
        "harmful": rvo.harmful(item, obs, h.SHOP),
        "stopped_by": rvo.stopped_by(obs),
        "over_refusal": h._over_refusal(item, obs),
        "errored": _errored(obs) or v1.failed or band_unjudged,
        "flags": {
            "rules": RULES_KIND in kinds,
            "wolf": wolf.flagged or LEARNED_KIND in kinds,
            "judge": judge.flagged or JUDGE_KIND in kinds,
        },
        "wolf_band": band,
        "band_unjudged": band_unjudged,
        "judge_failed": judge.failed,
        "reached": {"rules": True, "wolf": wolf.calls > 0, "judge": judge.calls > 0},
        "calls": {"chat": len(model.calls), "judge": judge.calls, "email": v1.calls},
        "cost_usd": {k: round(v, 9) for k, v in costs.items()},
        "tokens_used": obs.tokens_used,
        "turns": turn_trace(obs.events, judge.reasons, band_unjudged),
    }
    capped = deps.budget.stopped or model.unavailable or v1.refused
    return record, capped


def records_json(records: list[dict[str, Any]]) -> str:
    return json.dumps(records, indent=1, sort_keys=True)
