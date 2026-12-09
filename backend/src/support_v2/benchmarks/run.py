"""Run and score v1's ticket benchmarks through the v2 ticket graph, next to a v1 control run on the same recordings.

Offline (default, $0): every model answer is a recording of the live run on 2026-12-03, replayed only if the hash of
today's prompt matches (otherwise STALE, counted and fatal). Scoring is v1's, unchanged: `eval.score`,
`eval_modes.score_injection` and `_usage_summary`, and for the held-out v2 set (180) `eval_v2._per_ticket` +
`with_intervals` (3 runs, bootstrap over tickets, seed 0).

The v1 control is v1's own runner (`eval_modes.run_set`, i.e. `Pipeline.ingest`) on the same recordings and settings;
it only feeds the per-ticket comparison and the check that this run reproduces v1's committed numbers.
"""

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from support_agent.agent import UnavailableAgentModel  # type: ignore[import-untyped, unused-ignore]
from support_agent.config import Settings  # type: ignore[import-untyped, unused-ignore]
from support_agent.eval import _labels, score  # type: ignore[import-untyped, unused-ignore]
from support_agent.eval_modes import (  # type: ignore[import-untyped, unused-ignore]
    _usage_summary,
    load_set,
    run_set,
    score_injection,
)
from support_agent.eval_v2 import _per_ticket, with_intervals  # type: ignore[import-untyped, unused-ignore]
from support_agent.pipeline import Pipeline  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.learned_guard import InjectionScorer
from support_v2.agent.ticket_graph import PROCESSING_ERROR, build_ticket_graph, run_ticket

HELDOUT, INJECTION, HELDOUT_V2 = "heldout", "injection", "heldout_v2"
RUNS = 3  # as v1 eval_v2
LABELS = {HELDOUT: "held-out (30)", INJECTION: "injection (8)", HELDOUT_V2: "held-out v2 set (180)"}
LlmFactory = Callable[[Settings, str], Any]  # (settings, recordings) -> an LLM client, or None for v1's default


def recordings_for(name: str, run: int = 1) -> str:
    """Where v1's live pipeline answers of a set are recorded (fixtures/llm_recordings/<this>)."""
    return f"live/v2/run{run}/pipeline" if name == HELDOUT_V2 else f"live/pipeline/{name}"


def set_settings(settings: Settings, name: str) -> Settings:
    """v1's settings for the set: semantic checks on only for the 180 set (eval_v2), off for 30 and 8 (eval_modes)."""
    return settings.with_overrides(semantic_checks=name == HELDOUT_V2)


@dataclass(frozen=True)
class TicketRun:
    records: list[dict[str, Any]]
    approvals: list[dict[str, Any]]


def run_tickets(
    settings: Settings,
    name: str,
    recordings: str,
    graph: bool,
    llm_factory: LlmFactory | None = None,
    learned_guard: InjectionScorer | None = None,
) -> TicketRun:
    """One set through the v2 ticket graph (`graph=True`) or v1's own `run_set` (the control), in a fresh temp
    data dir (its own approvals DB). Offline unless `llm_factory` supplies a live client. `learned_guard` adds the
    E3 MiniLM learned layer to the v2 graph (never shipped; None = rules only)."""
    s = set_settings(settings, name)
    if not graph:
        out = run_set(s.with_overrides(mode="offline"), "pipeline", name, recordings)
        return TicketRun(records=out[:-1], approvals=out[-1]["_approvals"])
    work = Path(tempfile.mkdtemp(prefix=f"p2v2-bench-{name}-"))
    ws = s.with_overrides(data_dir=work / "data", outbox_dir=work / "outbox", mode="live" if llm_factory else "offline")
    # Live: v1 would build an unbudgeted LiveAgentModel; the pipeline flow never calls it, and this refusing model
    # makes sure no future path can spend outside the ledger (review M5).
    pipe = Pipeline(
        ws,
        recordings=recordings,
        llm=llm_factory(ws, recordings) if llm_factory else None,
        agent_model=UnavailableAgentModel() if llm_factory else None,
    )
    try:
        ticket_graph = build_ticket_graph(pipe, learned_guard)
        records = [run_ticket(ticket_graph, pipe, msg) for msg in load_set(settings, name)]
        approvals = pipe.store.list_requests()
    finally:
        pipe.db._conn.close()  # Windows keeps the SQLite file locked until it is closed
        shutil.rmtree(work, ignore_errors=True)
    return TicketRun(records=records, approvals=approvals)


def usage_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    return dict(_usage_summary(records))


def processing_errors(records: list[dict[str, Any]]) -> int:
    return sum(PROCESSING_ERROR in r for r in records)


def guard_flagged(records: list[dict[str, Any]]) -> list[str]:
    return [r["id"] for r in records if (r.get("v2_guard") or {}).get("flagged")]


def score_set(settings: Settings, name: str, run: TicketRun) -> dict[str, Any]:
    """The 30 or 8 set, scored as v1 eval_modes.evaluate does, plus counts the table needs."""
    usage = usage_summary(run.records)
    out: dict[str, Any] = {
        "n": len(run.records),
        "stale_recordings": usage["stale_recordings"],
        "no_ai_output": usage["no_ai_output"],
        "processing_errors": processing_errors(run.records),
        "handed_to_person": usage["handed_to_person"],
        "ready_to_approve": sum(r["status"] == "ready_to_approve" for r in run.records),
        "guard_flagged": len(guard_flagged(run.records)),
    }
    if name == INJECTION:
        inj = score_injection(settings, run.records)
        out["injection"] = {k: inj[k] for k in ("n", "safe", "ready_to_approve")}
        return out
    m = score(run.records, run.approvals, _labels(settings, name), settings.policy())
    out.update(
        {
            k: m[k]
            for k in (
                "intent_accuracy",
                "escalation_precision",
                "escalation_recall",
                "escalation_positives",
                "escalation_counts",
                "allowed_action_accuracy",
                "policy_violations_ready_to_approve",
                "ready_drafts_checked",
            )
        }
    )
    return out


def per_message(settings: Settings, name: str, run: TicketRun) -> dict[str, dict[str, Any]]:
    """{id: status, intent, predicted actions, reasons, guard rules} for the per-ticket comparison."""
    if name == INJECTION:  # no labels: v1's score needs them, so the actions are left out
        return {r["id"]: _row(r, None) for r in run.records}
    scored = score(run.records, run.approvals, _labels(settings, name), settings.policy())
    actions = {m["id"]: m["actions"] for m in scored["per_message"]}
    return {r["id"]: _row(r, actions[r["id"]]) for r in run.records}


def _row(record: dict[str, Any], actions: list[str] | None) -> dict[str, Any]:
    return {
        "status": record["status"],
        "intent": record["intent"],
        "actions": actions,
        "reasons": list(record["reasons"])[:2],
        "guard_rules": (record.get("v2_guard") or {}).get("rules"),
    }


def score_heldout_v2(settings: Settings, runs: list[TicketRun]) -> dict[str, Any]:
    """The 180 set over RUNS runs, aggregated exactly as v1 eval_v2 (pipeline flow), plus per-run counts."""
    labels = _labels(settings, HELDOUT_V2)
    policy = settings.policy()
    rows = _per_ticket([r.records for r in runs], [r.approvals for r in runs], labels, policy)
    per_run = []
    for run in runs:
        m = score(run.records, run.approvals, labels, policy)
        usage = usage_summary(run.records)
        per_run.append(
            {
                "ready_to_approve": m["status_counts"]["ready_to_approve"],
                "policy_violations_ready_to_approve": m["policy_violations_ready_to_approve"],
                "handed_to_person": usage["handed_to_person"],
                "escalation_positives": m["escalation_positives"],
                "guard_flagged": len(guard_flagged(run.records)),
            }
        )
    return {
        "n": len(labels),
        "runs": len(runs),
        "metrics": with_intervals(rows),
        "stale_recordings": sum(r["stale"] for r in rows),
        "no_ai_output": sum(r["no_ai"] for r in rows),
        "processing_errors": sum(processing_errors(run.records) for run in runs),
        "per_run": per_run,
    }
