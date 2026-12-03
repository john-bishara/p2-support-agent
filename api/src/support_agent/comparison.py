"""Agent vs template baseline on the same labelled sets, plus the measured cost per ticket where it exists.

`python -m support_agent.comparison` -> docs/eval/comparison.json. Replays recordings offline; no model is called.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from . import template_baseline
from .config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings, load_settings
from .costs import PRICE
from .eval import evaluate_split, score
from .export_prompts import load_split

KEYS = ("intent_accuracy", "escalation_precision", "escalation_recall", "escalation_counts",
        "allowed_action_accuracy", "policy_violations_ready_to_approve", "ready_drafts_checked", "status_counts",
        "cost")


def _row(name: str, m: dict[str, Any]) -> dict[str, Any]:
    out = {"system": name, "n": m["n"], **{k: m[k] for k in KEYS}}
    ready = m["ready_drafts_checked"]
    out["automation_rate"] = round(ready / m["n"], 4) if m["n"] else 0.0  # share that reached "ready to approve"
    return out


def run_comparison(settings: Settings) -> dict[str, Any]:
    settings = settings.with_overrides(reference_date=settings.reference_date or FIXTURE_REFERENCE_DATE)
    report: dict[str, Any] = {
        "note": "Same labels, same independent violation check. Agent = deterministic pipeline + model + guards; "
                "template baseline = keyword rules + templates, no model, no guards (template_baseline.py). Cost "
                "is measured from the token usage stored with each recording; the Claude Code CLI recordings "
                "carry none, so their cost is 'not measured' (see docs/EVAL.md for the live run).",
        "price": PRICE}
    with tempfile.TemporaryDirectory() as tmp:
        work = settings.with_overrides(data_dir=Path(tmp) / "data", outbox_dir=Path(tmp) / "outbox")
        for split in ("heldout", "inbox"):
            msgs = load_split(work, split)
            labels = template_baseline.load_labels(work, split)
            base_records, base_approvals = template_baseline.run(work, msgs)
            report[split] = [
                _row("agent (real model: claude-haiku-5-5 via Claude Code CLI, recorded)",
                     evaluate_split(work, split, "claude-cli")),
                _row("agent (scripted recordings)", evaluate_split(work, split, "scripted")),
                _row("template baseline (no model)", score(base_records, base_approvals, labels, work.policy())),
            ]
    return report


def main() -> None:
    out = PROJECT_ROOT / "docs" / "eval" / "comparison.json"
    report = run_comparison(load_settings())
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for split in ("heldout", "inbox"):
        print(f"== {split}")
        for r in report[split]:
            c = r["cost"]["mean_cost_usd_per_ticket"]
            print(f"  {r['system'][:40]:40} intent={r['intent_accuracy']:.3f} esc_P={r['escalation_precision']:.2f} "
                  f"esc_R={r['escalation_recall']:.2f} actions={r['allowed_action_accuracy']:.3f} "
                  f"violations={r['policy_violations_ready_to_approve']}/{r['ready_drafts_checked']} "
                  f"auto={r['automation_rate']:.2f} cost/ticket={'not measured' if c is None else f'${c:.6f}'}")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
