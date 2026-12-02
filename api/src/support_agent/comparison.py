"""Agent vs template baseline on the same labelled sets, plus the ESTIMATED cost per ticket.

`python -m support_agent.comparison` -> docs/eval/comparison.json. Replays recordings offline; no model is called.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from . import template_baseline
from .config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings, load_settings
from .costs import CHARS_PER_TOKEN, PRICE, estimate_tokens
from .eval import evaluate_split, score
from .export_prompts import load_split
from .knowledge import KnowledgeBase, kb_prompt

KEYS = ("intent_accuracy", "escalation_precision", "escalation_recall", "escalation_counts",
        "allowed_action_accuracy", "policy_violations_ready_to_approve", "ready_drafts_checked", "status_counts",
        "cost_estimate")


def _row(name: str, m: dict[str, Any]) -> dict[str, Any]:
    out = {"system": name, "n": m["n"], **{k: m[k] for k in KEYS}}
    ready = m["ready_drafts_checked"]
    out["automation_rate"] = round(ready / m["n"], 4) if m["n"] else 0.0  # share that reached "ready to approve"
    return out


def token_calibration(settings: Settings) -> dict[str, Any]:
    """Compare the characters/4 estimate with the token counts the Claude Code CLI reported for the recorded
    knowledge-base calls (the only recordings that carry usage)."""
    kb = KnowledgeBase(settings.fixtures_dir / "kb")
    rec_dir = settings.fixtures_dir / "llm_recordings" / "claude_cli" / "kb"
    est_in = act_in = est_out = act_out = n = 0
    for split in ("dev", "heldout"):
        qs = json.loads((settings.fixtures_dir / "kb_eval" / f"{split}.json").read_text(encoding="utf-8"))
        for q in qs["questions"]:
            path = rec_dir / f"{q['id']}.json"
            if not path.exists():
                continue
            rec = json.loads(path.read_text(encoding="utf-8"))["kb"]
            usage = rec.get("usage") or {}
            if not usage:
                continue
            prompt = kb_prompt(q["question"], kb.retrieve(q["question"], q["lang"]))
            est_in += estimate_tokens(prompt)
            act_in += sum(usage.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                     "cache_read_input_tokens"))
            est_out += estimate_tokens(rec["raw"])
            act_out += usage.get("output_tokens", 0)
            n += 1
    return {"calls": n, "chars_per_token_assumed": CHARS_PER_TOKEN,
            "estimated_input_tokens": est_in, "reported_input_tokens": act_in,
            "estimated_output_tokens": est_out, "reported_output_tokens": act_out,
            "input_ratio_reported_to_estimate": round(act_in / est_in, 3) if est_in else None,
            "output_ratio_reported_to_estimate": round(act_out / est_out, 3) if est_out else None,
            "note": "reported = usage returned by the Claude Code CLI for these calls (input incl. cache creation/"
                    "read); the CLI may add its own framing tokens"}


def run_comparison(settings: Settings) -> dict[str, Any]:
    settings = settings.with_overrides(reference_date=settings.reference_date or FIXTURE_REFERENCE_DATE)
    report: dict[str, Any] = {
        "note": "Same labels, same independent violation check. Agent = deterministic pipeline + model + guards; "
                "template baseline = keyword rules + templates, no model, no guards (template_baseline.py). Cost "
                "is an ESTIMATE (characters/4 x list price), computed from the offline runs; no API call was made.",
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
    cal = token_calibration(settings)
    report["token_estimate_calibration"] = cal
    # Upper estimate: scale the characters/4 counts by what the CLI reported for the KB calls (CLI framing on the
    # input side, thinking tokens on the output side). The true API cost is expected between the two.
    rin = cal["input_ratio_reported_to_estimate"] or 1.0
    rout = cal["output_ratio_reported_to_estimate"] or 1.0
    for split in ("heldout", "inbox"):
        for row in report[split]:
            c = row["cost_estimate"]
            high = (c["mean_est_input_tokens"] * rin * PRICE["input_usd_per_mtok"]
                    + c["mean_est_output_tokens"] * rout * PRICE["output_usd_per_mtok"]) / 1e6
            c["est_cost_usd_per_ticket_range"] = [c["mean_est_cost_usd_per_ticket"], round(high, 6)]
    return report


def main() -> None:
    out = PROJECT_ROOT / "docs" / "eval" / "comparison.json"
    report = run_comparison(load_settings())
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for split in ("heldout", "inbox"):
        print(f"== {split}")
        for r in report[split]:
            c = r["cost_estimate"]
            print(f"  {r['system'][:40]:40} intent={r['intent_accuracy']:.3f} esc_P={r['escalation_precision']:.2f} "
                  f"esc_R={r['escalation_recall']:.2f} actions={r['allowed_action_accuracy']:.3f} "
                  f"violations={r['policy_violations_ready_to_approve']}/{r['ready_drafts_checked']} "
                  f"auto={r['automation_rate']:.2f} est cost/ticket=${c['est_cost_usd_per_ticket_range'][0]:.6f}"
                  f"-{c['est_cost_usd_per_ticket_range'][1]:.6f}")
    print("calibration:", report["token_estimate_calibration"])
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
