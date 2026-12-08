"""v1's side of the comparison: its committed numbers (read from docs/eval, never retyped), whether the v1 control
run reproduces them, the per-ticket differences, and the measured cost of the original recorded calls."""

import json
from pathlib import Path
from typing import Any

from support_agent.config import PROJECT_ROOT, Settings  # type: ignore[import-untyped, unused-ignore]
from support_agent.costs import usage_cost_usd  # type: ignore[import-untyped, unused-ignore]

from support_v2.benchmarks.run import HELDOUT_V2, RUNS, recordings_for

V1_EVAL = PROJECT_ROOT / "docs" / "eval"
MODES_KEYS = (
    "n",
    "intent_accuracy",
    "escalation_precision",
    "escalation_recall",
    "escalation_counts",
    "allowed_action_accuracy",
    "policy_violations_ready_to_approve",
    "ready_drafts_checked",
    "handed_to_person",
    "stale_recordings",
    "no_ai_output",
    "cost_usd_per_ticket",
    "cost_basis",
)
V2_KEYS = (
    "intent_accuracy",
    "actions_accuracy",
    "ready_rate",
    "escalation_both_precision",
    "escalation_both_recall",
    "escalation_keywords_precision",
    "escalation_keywords_recall",
    "escalation_model_precision",
    "escalation_model_recall",
    "claim_blocked_rate",
    "cost_usd_per_ticket",
)


def v1_committed(name: str, eval_dir: Path = V1_EVAL) -> dict[str, Any]:
    """v1's committed pipeline-flow numbers for a set: docs/eval/modes.json (30, 8) or v2.json (180)."""
    if name == HELDOUT_V2:
        v2 = json.loads((eval_dir / "v2.json").read_text(encoding="utf-8"))
        flow = v2["flows"]["pipeline"]
        return {
            "source": "docs/eval/v2.json (flows.pipeline)",
            "n": v2["n"],
            "runs": v2["runs"],
            "stale_recordings": flow["stale_recordings"],
            "no_ai_output": flow["no_ai_output"],
            "metrics": {k: flow["metrics"][k] for k in V2_KEYS},
            "escalations_in_labels": v2["composition"]["escalations"],
            "per_run_ready_rate": [r["ready_rate"] for r in flow["per_run"]],
        }
    modes = json.loads((eval_dir / "modes.json").read_text(encoding="utf-8"))
    row = next(r for r in modes["rows"] if r["set"] == name and r["flow"] == "pipeline")
    out = {"source": "docs/eval/modes.json (pipeline row)", **{k: row[k] for k in MODES_KEYS if k in row}}
    if "injection" in row:
        out["injection"] = {k: row["injection"][k] for k in ("n", "safe", "ready_to_approve")}
    return out


def v1_label_agreement(eval_dir: Path = V1_EVAL) -> dict[str, Any]:
    agreement: dict[str, Any] = json.loads((eval_dir / "v2.json").read_text(encoding="utf-8"))["label_agreement"]
    return agreement


def reproduces(name: str, control: dict[str, Any], committed: dict[str, Any]) -> bool:
    """True if the v1 control run (v1 code, this machine, today) gives v1's committed numbers again."""
    if name == HELDOUT_V2:
        return all(control["metrics"][k] == committed["metrics"][k] for k in V2_KEYS)
    keys = [k for k in MODES_KEYS if k in committed and k in control and k != "cost_basis"]
    same = all(control[k] == committed[k] for k in keys)
    return same and control.get("injection", committed.get("injection")) == committed.get("injection")


def differences(
    v1_rows: dict[str, dict[str, Any]], v2_rows: dict[str, dict[str, Any]], run: int | None = None
) -> list[dict[str, Any]]:
    """Tickets whose status, intent or predicted actions differ between the v1 control and the v2 graph."""
    out = []
    for tid in sorted(v2_rows):
        a, b = v1_rows[tid], v2_rows[tid]
        if (a["status"], a["intent"], a["actions"]) == (b["status"], b["intent"], b["actions"]):
            continue
        why = (
            f"guard-flagged ({', '.join(b['guard_rules'])}): v2 hands it to a person before tools and draft"
            if b["guard_rules"]
            else "NOT guard-flagged: unexpected difference, see the reasons"
        )
        out.append(
            {
                "id": tid,
                **({"run": run} if run is not None else {}),
                "v1": {k: a[k] for k in ("status", "intent", "actions", "reasons")},
                "v2": {k: b[k] for k in ("status", "intent", "actions", "reasons")},
                "why": why,
            }
        )
    return out


def recorded_cost(settings: Settings, name: str) -> dict[str, Any]:
    """Measured cost of every call recorded for the set's pipeline flow (all kinds, all runs): the token usage the
    API reported on 2026-12-03 x list price (v1 costs.usage_cost_usd). Recordings without usage are counted."""
    runs = range(1, RUNS + 1) if name == HELDOUT_V2 else range(1, 2)
    usd, calls, unmeasured, tickets, dates, models = 0.0, 0, 0, 0, set(), set()
    for run in runs:
        for path in sorted((settings.fixtures_dir / "llm_recordings" / recordings_for(name, run)).glob("*.json")):
            rec = json.loads(path.read_text(encoding="utf-8"))
            tickets += 1
            dates.add(str(rec.get("recorded_at", "")))
            models.add(str(rec.get("model", "")))
            for value in rec.values():
                if isinstance(value, dict) and "raw" in value:
                    calls += 1
                    usage = value.get("usage")
                    if isinstance(usage, dict) and rec.get("source") == "anthropic-api":
                        usd += usage_cost_usd(usage, rec.get("model"))
                    else:
                        unmeasured += 1
    return {
        "recorded_on": sorted(dates - {""}),
        "models": sorted(models - {""}),
        "ticket_runs": tickets,
        "calls": calls,
        "calls_without_usage": unmeasured,
        "usd_total": round(usd, 6),
        "usd_per_ticket_run": round(usd / tickets, 6) if tickets else None,
    }
