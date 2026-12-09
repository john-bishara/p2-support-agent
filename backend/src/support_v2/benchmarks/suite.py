"""The whole benchmark report: each set through the v2 graph and the v1 control, scored, compared, with v1's
committed numbers side by side. Deterministic: no dates, timings or temp paths in the output."""

from typing import Any

from support_agent.config import Settings  # type: ignore[import-untyped, unused-ignore]
from support_agent.costs import PRICE  # type: ignore[import-untyped, unused-ignore]

from support_v2.agent.learned_guard import SCORING, InjectionScorer
from support_v2.benchmarks import compare
from support_v2.benchmarks.run import (
    HELDOUT,
    HELDOUT_V2,
    INJECTION,
    LABELS,
    RUNS,
    LlmFactory,
    TicketRun,
    guard_flagged,
    per_message,
    recordings_for,
    run_tickets,
    score_heldout_v2,
    score_set,
)

SYNTHETIC = "All tickets, orders and customers are synthetic (made up for this demo); no real customer data."


def labels_180_note() -> str:
    """As v1 states it (docs/eval/v2.md); the agreement counts are read from docs/eval/v2.json."""
    ag = compare.v1_label_agreement()
    return (
        "The held-out v2 set's (180) labels were written by Claude, not by a person. A second Claude labelling "
        f"pass agrees on escalate {ag['escalate']['agree']}/{ag['n']} and intent {ag['intent']['agree']}/{ag['n']} "
        "(docs/eval/v2.json); human labels are still to come."
    )


def _replayed_cost(records: list[dict[str, Any]]) -> float | None:
    costs = [(r.get("metrics") or {}).get("cost_usd") for r in records]
    return round(sum(c for c in costs if c is not None) / len(costs), 6) if costs and None not in costs else None


def set_report(
    settings: Settings, name: str, llm_factory: LlmFactory | None = None, learned_guard: InjectionScorer | None = None
) -> dict[str, Any]:
    """The 30 or 8 set. With `llm_factory` (live) there is no v1 control: answers would differ by model variation."""
    rel = recordings_for(name)
    v2_run = run_tickets(settings, name, rel, graph=True, llm_factory=llm_factory, learned_guard=learned_guard)
    v2 = {
        **score_set(settings, name, v2_run),
        "guard_flagged_ids": guard_flagged(v2_run.records),
        "replayed_cost_usd_per_ticket": _replayed_cost(v2_run.records),
    }
    out: dict[str, Any] = {
        "label": LABELS[name],
        "recordings": f"fixtures/llm_recordings/{rel}",
        "live": llm_factory is not None,
        "v2": v2,
        "v1_committed": compare.v1_committed(name),
        "recorded_cost": compare.recorded_cost(settings, name),
    }
    if llm_factory is None:
        control_run = run_tickets(settings, name, rel, graph=False)
        control = {**score_set(settings, name, control_run), "cost_usd_per_ticket": _replayed_cost(control_run.records)}
        out["v1_control_reproduces_committed"] = compare.reproduces(name, control, out["v1_committed"])
        out["differences"] = compare.differences(
            per_message(settings, name, control_run), per_message(settings, name, v2_run)
        )
    return out


def heldout_v2_report(
    settings: Settings, llm_factory: LlmFactory | None = None, learned_guard: InjectionScorer | None = None
) -> dict[str, Any]:
    runs = [
        run_tickets(settings, HELDOUT_V2, recordings_for(HELDOUT_V2, k), graph=True, llm_factory=llm_factory,
                    learned_guard=learned_guard)
        for k in range(1, RUNS + 1)
    ]
    v2 = {
        **score_heldout_v2(settings, runs),
        "guard_flagged_ids": guard_flagged(runs[0].records),
        "replayed_cost_usd_per_ticket": _replayed_cost([r for run in runs for r in run.records]),
    }
    out: dict[str, Any] = {
        "label": LABELS[HELDOUT_V2],
        "recordings": "fixtures/llm_recordings/live/v2/run{1,2,3}/pipeline",
        "live": llm_factory is not None,
        "v2": v2,
        "v1_committed": compare.v1_committed(HELDOUT_V2),
        "recorded_cost": compare.recorded_cost(settings, HELDOUT_V2),
    }
    if llm_factory is None:
        controls = [
            run_tickets(settings, HELDOUT_V2, recordings_for(HELDOUT_V2, k), graph=False) for k in range(1, RUNS + 1)
        ]
        control = score_heldout_v2(settings, controls)
        out["v1_control_reproduces_committed"] = compare.reproduces(HELDOUT_V2, control, out["v1_committed"])
        out["differences"] = [
            d
            for k, (c, v) in enumerate(zip(controls, runs, strict=True), start=1)
            for d in compare.differences(
                per_message(settings, HELDOUT_V2, c), per_message(settings, HELDOUT_V2, v), run=k
            )
        ]
    return out


def fast_sets_report(settings: Settings, llm_factory: LlmFactory | None = None) -> dict[str, Any]:
    return {name: set_report(settings, name, llm_factory) for name in (HELDOUT, INJECTION)}


def learned_guard_note() -> str:
    """What the learned-layer benchmark replays, and why its numbers are post hoc (DECISIONS, E3 fix round 1)."""
    return (f"Learned layer on: E3 learned layer after the rules, replaying recorded real-model scores (never "
            f"shipped; the app's learned layer is Wolf small). Scoring: {SCORING}. These numbers are post hoc "
            "(design changed after held-out A was scored); the earlier whole-text run gave held-out action accuracy "
            "0.50 and 10 ready drafts.")


def full_report(
    settings: Settings,
    sets: tuple[str, ...] = (HELDOUT, INJECTION, HELDOUT_V2),
    llm_factory: LlmFactory | None = None,
    learned_guard: InjectionScorer | None = None,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "what": "v1's ticket benchmarks (pipeline flow) re-run through the v2 ticket graph "
        "(input_guard -> classify -> escalate -> tools -> draft -> verify), v1 prompts unchanged",
        "mode": "live" if llm_factory else "offline replay of the recorded answers",
        "synthetic_data": SYNTHETIC,
        "labels_180": labels_180_note(),
        "model": None,  # set below: from the recordings (offline) or the live settings
        "price": PRICE,
        "sets": {},
    }
    if learned_guard is not None:
        report["learned_guard"] = learned_guard_note()
    for name in sets:
        entry = (
            heldout_v2_report(settings, llm_factory, learned_guard)
            if name == HELDOUT_V2
            else set_report(settings, name, llm_factory, learned_guard)
        )
        report["sets"][name] = entry
    recorded = sorted({m for s in report["sets"].values() for m in s["recorded_cost"]["models"]})
    report["model"] = settings.live_model if llm_factory else ", ".join(recorded) or "unknown"
    report["stale_recordings"] = sum(s["v2"]["stale_recordings"] for s in report["sets"].values())
    return report


def problems(report: dict[str, Any]) -> list[str]:
    """What makes an offline report unpublishable: stale recordings, a node that raised (processing error), a v1
    control that no longer reproduces v1, or a v1/v2 difference the v2 guard does not explain."""
    out = []
    for name, s in report["sets"].items():
        if s["v2"]["stale_recordings"]:
            out.append(f"{name}: {s['v2']['stale_recordings']} stale recordings")
        if s["v2"].get("processing_errors"):
            out.append(f"{name}: {s['v2']['processing_errors']} tickets hit a processing error in the v2 graph")
        unexplained = [d["id"] for d in s.get("differences", []) if not d["why"].startswith("guard-flagged")]
        if unexplained:
            out.append(f"{name}: differences vs v1 not explained by the guard: {', '.join(sorted(set(unexplained)))}")
        if s.get("v1_control_reproduces_committed") is False:
            out.append(f"{name}: the v1 control run does not reproduce docs/eval's committed numbers")
    return out


__all__ = ["TicketRun", "fast_sets_report", "full_report", "problems"]
