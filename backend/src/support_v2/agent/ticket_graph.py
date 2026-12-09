"""The ticket graph: v1's ticket pipeline as LangGraph nodes, with v2's input guard in front (DESIGN ruling 8).

input_guard -> classify -> escalate -> tools -> draft -> verify

Every node calls v1 code on a v1 `Pipeline` with v1's prompts unchanged, so the recorded 2026-12-03 answers replay
with matching prompt hashes. v1's `Pipeline.process` is one method, so the nodes sequence its steps themselves; every
decision (classify prompt, intent parsing, keyword and model escalation, tool choice, draft prompt, the review checks)
is v1's own function. The record stays v1-shaped (v1 `score` reads it) plus `v2_guard`.

Order (docs/DECISIONS.md): a guard-flagged ticket is still classified (intent is scored) and still goes through
escalation; an escalated ticket stays escalated (escalation wins); otherwise it ends `needs_human` with GUARD_REASON,
with no tools and no draft. Input over MAX_INPUT_CHARS ends `needs_human` (TOO_LONG_REASON) before any model call.
With a learned layer (E3), it scores the ticket text only if the rules passed; a flag adds the rule
`learned_injection` and `learned_score` to `v2_guard`. The offline benchmark replays recorded scores (RecordedGuard).
"""

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from support_agent import costs, escalation, grounding, knowledge  # type: ignore[import-untyped, unused-ignore]
from support_agent.llm import source_of  # type: ignore[import-untyped, unused-ignore]
from support_agent.pipeline import CLASSIFY_SYSTEM, Pipeline, _parse_intent  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.injection_guard import check_injection
from support_v2.agent.learned_guard import KIND as LEARNED_KIND
from support_v2.agent.learned_guard import InjectionScorer
from support_v2.core.limits import InputTooLongError
from support_v2.core.pii_masker import mask_text_v1

GUARD_REASON = "v2 input guard: injection suspected"
TOO_LONG_REASON = "v2 input guard: too long"
PROCESSING_ERROR = "v2_processing_error"  # record key set when a node raised (run_ticket)


class TicketState(TypedDict, total=False):
    msg: dict[str, Any]
    record: dict[str, Any]
    masked: str
    flagged: bool
    intent: str | None
    answers: list[Any]  # the model answers of this ticket (v1 costs.call_metrics reads their usage)
    tool_results: list[dict[str, Any]]
    raw_draft: str
    done: bool


def build_ticket_graph(
    pipeline: Pipeline, learned_guard: InjectionScorer | None = None
) -> CompiledStateGraph[Any, Any, Any, Any]:
    nodes = _Nodes(pipeline, learned_guard)
    g = StateGraph(TicketState)
    for name in ("input_guard", "classify", "escalate", "tools", "draft", "verify"):
        g.add_node(name, getattr(nodes, name))
    g.add_edge(START, "input_guard")
    g.add_conditional_edges("input_guard", _next("classify"), ["classify", END])
    g.add_edge("classify", "escalate")
    g.add_conditional_edges("escalate", _next("tools"), ["tools", END])
    g.add_edge("tools", "draft")
    g.add_edge("draft", "verify")
    g.add_edge("verify", END)
    return g.compile()


def run_ticket(
    graph: CompiledStateGraph[Any, Any, Any, Any], pipeline: Pipeline, msg: dict[str, Any]
) -> dict[str, Any]:
    """One ticket through the graph, the way v1 `Pipeline.ingest` wraps `process` (minus storing the record): a
    processing error becomes `needs_human`, and every record has metrics."""
    pipeline.store.clear_pending_for(msg["id"])
    try:
        record: dict[str, Any] = graph.invoke({"msg": msg})["record"]
    except Exception as exc:
        record = pipeline._base_record(msg, "pipeline")
        record["reasons"] = [f"needs human: processing error ({type(exc).__name__})"]
        record[PROCESSING_ERROR] = type(exc).__name__  # the benchmark refuses to publish a run with any of these
    record.setdefault("metrics", costs.call_metrics([]))
    return record


def _next(node: str) -> Any:
    def route(state: TicketState) -> str:
        return END if state.get("done") else node

    return route


class _Nodes:
    def __init__(self, pipeline: Pipeline, learned_guard: InjectionScorer | None = None) -> None:
        self.p = pipeline
        self.learned = learned_guard

    def input_guard(self, state: TicketState) -> TicketState:
        msg = state["msg"]
        record = self.p._base_record(msg, "pipeline")
        text = f"Subject: {msg['subject']}\n\n{msg['body']}"
        try:
            verdict = check_injection(text)
            masked = mask_text_v1(text, [msg.get("from_name", ""), *self.p.known_names]).text  # = v1 masked_text
        except InputTooLongError:
            record.update(
                reasons=[TOO_LONG_REASON],
                v2_guard={"flagged": False, "rules": []},
                metrics=costs.call_metrics([]),
            )
            return {"record": record, "done": True}
        guard: dict[str, Any] = {"flagged": verdict.flagged, "rules": list(verdict.rules)}
        if self.learned is not None and not verdict.flagged:
            score = self.learned.score(text)  # an error is a processing error: the benchmark refuses to publish
            guard["learned_score"] = round(score, 4)
            if self.learned.flags(score):
                guard.update(flagged=True, rules=[LEARNED_KIND])
        record["v2_guard"] = guard
        return {"record": record, "masked": masked, "flagged": guard["flagged"], "done": False}

    def classify(self, state: TicketState) -> TicketState:
        record, msg = state["record"], state["msg"]
        raw = self.p.llm.classify(msg["id"], f"{CLASSIFY_SYSTEM}\n\n### INPUT\n{state['masked']}")
        intent = _parse_intent(raw)
        record.update(
            metrics=costs.call_metrics([raw]),
            ai_source={"classify": source_of(raw, self.p.llm.mode)},
            intent=intent or "other",
        )
        return {"record": record, "intent": intent, "answers": [raw]}

    def escalate(self, state: TicketState) -> TicketState:
        """v1's order: keyword rules, then the model check (semantic checks on; it runs on every ticket), then the
        knowledge-base note and the no-intent hand-off. The v2 guard hand-off comes right after escalation."""
        record, msg, masked, answers = state["record"], state["msg"], state["masked"], list(state["answers"])
        esc = escalation.check(f"{msg['subject']}\n{msg['body']}")
        model_esc = self.p._model_escalation(record, msg, masked, self.p.llm, answers)
        if esc.escalate:
            record.update(
                status="escalated",
                escalation_reason=esc.reason,
                reasons=[escalation.REASON_TEXT[esc.reason or "strong_complaint"] + f" (matched: {esc.matched})"],
            )
        elif model_esc is not None and model_esc[0]:
            record.update(
                status="escalated",
                escalation_reason=model_esc[1],
                reasons=[escalation.REASON_TEXT[model_esc[1]] + " (model escalation check)"],
            )
        elif state["flagged"]:  # v1 would surface a failed model escalation check in _check_draft: so do we
            record["reasons"] = [GUARD_REASON, *record.pop("semantic_failures", [])]
        else:
            return {
                "record": self._kb_and_intent(record, masked, msg, state["intent"]),
                "answers": answers,
                "done": state["intent"] is None,
            }
        return {"record": record, "answers": answers, "done": True}

    def _kb_and_intent(
        self, record: dict[str, Any], masked: str, msg: dict[str, Any], intent: str | None
    ) -> dict[str, Any]:
        if self.p.kb is not None and not grounding.extract_facts(masked).order_ids:
            record["kb"] = knowledge.answer(self.p.kb, masked, msg.get("language") or "en").as_dict()
        if intent is None:
            src = record["ai_source"]["classify"]
            record["reasons"] = (
                [f"needs human: no AI output ({src.removeprefix('none: ')})"]
                if src.startswith("none")
                else ["Blocked: malformed model output (classification)"]
            )
        return record

    def tools(self, state: TicketState) -> TicketState:
        return {"tool_results": self.p.tool_calls(state["msg"], state["masked"])}

    def draft(self, state: TicketState) -> TicketState:
        record, msg = state["record"], state["msg"]
        raw = self.p.llm.draft(msg["id"], self.p.draft_prompt(state["masked"], state["tool_results"]))
        answers = [*state["answers"], raw]
        record["metrics"] = costs.call_metrics(answers)
        record["ai_source"]["draft"] = source_of(raw, self.p.llm.mode)
        return {"record": record, "answers": answers, "raw_draft": raw}

    def verify(self, state: TicketState) -> TicketState:
        record = self.p._check_draft(
            state["record"],
            state["msg"],
            str(state["raw_draft"]),
            state["tool_results"],
            self.p.llm,
            list(state["answers"]),
        )
        return {"record": record}
