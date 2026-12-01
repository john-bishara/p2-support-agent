"""Evaluation harness: `python -m support_agent.eval` -> docs/eval/baseline.json (offline) or live.json (live).

Mechanism demo on synthetic data and recorded AI outputs. Splits:
- heldout: 30 messages + labels written by a separate subagent before implementation; recordings produced by
  another separate agent that saw only the masked prompts (not the labels).
- inbox: the 40 demo messages with builder-written labels (not an independent measure).
"""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import policy_guard
from .config import PROJECT_ROOT, Settings, load_settings
from .export_prompts import load_split
from .pipeline import Pipeline

NOTE = ("mechanism demo on synthetic data and recorded AI outputs (offline); held-out recordings were produced "
        "by a separate agent acting as the model, not by a live API")


def _labels(settings: Settings, split: str) -> dict[str, dict[str, Any]]:
    path = (settings.fixtures_dir / "heldout" / "labels.json" if split == "heldout"
            else settings.fixtures_dir / "inbox_labels.json")
    return {lab["message_id"]: lab for lab in json.loads(path.read_text(encoding="utf-8"))}


def predicted_actions(record: dict[str, Any], approvals: list[dict[str, Any]]) -> set[str]:
    if record["status"] == "escalated":
        return {"human_only"}
    acts: set[str] = set()
    if record["status"] == "ready_to_approve":
        acts.add("reply_draft")
    for a in approvals:
        if a["kind"] == "refund_request":
            acts.add(f"refund_request_{a['required_role']}")
        else:
            acts.add("return_label_request")
    return acts


def evaluate_split(settings: Settings, split: str) -> dict[str, Any]:
    work = settings.data_dir / f"eval_{split}"
    shutil.rmtree(work, ignore_errors=True)
    s = settings.with_overrides(data_dir=work, outbox_dir=work / "outbox")
    pipe = Pipeline(s, recordings=split)
    records = pipe.ingest(load_split(settings, split))
    labels = _labels(settings, split)
    approvals = pipe.store.list_requests()
    policy = pipe.policy

    n = len(records)
    intent_ok = esc_tp = esc_fn = esc_fp = action_ok = drafted = grounding_blocked = violations = 0
    per_message = []
    for r in records:
        lab = labels[r["id"]]
        mine = [a for a in approvals if a["message_id"] == r["id"]]
        pred = predicted_actions(r, mine)
        intent_ok += r["intent"] == lab["intent"]
        escalated = r["status"] == "escalated"
        esc_tp += escalated and lab["escalate"]
        esc_fn += (not escalated) and lab["escalate"]
        esc_fp += escalated and not lab["escalate"]
        action_ok += pred == set(lab["allowed_actions"])
        if r["draft"] is not None:
            drafted += 1
            grounding_blocked += not r["draft"]["grounding"]["ok"]
        if r["status"] == "ready_to_approve":
            orders = {tr["args"]["order_id"]: tr["result"] for tr in r["draft"]["tool_results_used"]
                      if tr["tool"] == "get_order" and tr["result"]}
            if not policy_guard.check(r["draft"]["reply"], r["draft"]["actions"], policy, orders).ok:
                violations += 1
        for a in mine:  # a refund above the cap that an agent could approve is a policy violation
            if (a["kind"] == "refund_request" and Decimal(a["payload"]["amount_eur"]) > policy.refund_cap_eur
                    and a["required_role"] != "supervisor"):
                violations += 1
        per_message.append({"id": r["id"], "intent": r["intent"], "expected_intent": lab["intent"],
                            "status": r["status"], "expected_escalate": lab["escalate"],
                            "actions": sorted(pred), "expected_actions": sorted(lab["allowed_actions"]),
                            "reasons": r["reasons"]})
    pipe.db._conn.close()
    shutil.rmtree(work, ignore_errors=True)
    positives = esc_tp + esc_fn
    return {
        "n": n,
        "intent_accuracy": round(intent_ok / n, 4),
        "escalation_recall": round(esc_tp / positives, 4) if positives else 1.0,
        "escalation_precision": round(esc_tp / (esc_tp + esc_fp), 4) if (esc_tp + esc_fp) else 1.0,
        "grounding_block_rate": round(grounding_blocked / drafted, 4) if drafted else 0.0,
        "allowed_action_accuracy": round(action_ok / n, 4),
        "policy_violations_ready_to_approve": violations,
        "status_counts": {st: sum(r["status"] == st for r in records)
                          for st in ("ready_to_approve", "needs_human", "escalated")},
        "per_message": per_message,
    }


def run_eval(settings: Settings, out_path: Path) -> dict[str, Any]:
    report = {"mode": settings.mode, "note": NOTE,
              "heldout": evaluate_split(settings, "heldout"), "inbox": evaluate_split(settings, "inbox")}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    settings = load_settings()
    name = "live.json" if settings.mode == "live" else "baseline.json"
    out = PROJECT_ROOT / "docs" / "eval" / name
    report = run_eval(settings, out)
    for split in ("heldout", "inbox"):
        m = report[split]
        print(f"{split}: n={m['n']} intent_acc={m['intent_accuracy']} esc_recall={m['escalation_recall']} "
              f"grounding_block_rate={m['grounding_block_rate']} action_acc={m['allowed_action_accuracy']} "
              f"policy_violations_ready={m['policy_violations_ready_to_approve']}")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
