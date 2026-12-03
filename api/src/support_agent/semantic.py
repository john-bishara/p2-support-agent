"""Two model-based checks that the regex guards cannot do, both off by default (SUPPORT_AGENT_SEMANTIC_CHECKS=1).

1. Escalation second signal: the model reads the masked message and says whether it needs a senior person (legal
   threat, payment dispute, strong complaint) in any wording. It is OR-combined with the keyword rules in
   escalation.py, never instead of them. Both signals are stored on the record so the eval can score each alone.
2. Claim check: for a draft that passed grounding and the policy guard, the model lists every commitment the reply
   makes and copies the evidence that allows it. The code then checks that each quote really is in the evidence
   (verbatim, after normalising spaces and case). Any commitment without a verified quote blocks the draft. This
   catches promises without numbers ("free express shipping next time", "log in at ...").

Both fail closed: no answer, or an answer that is not the expected JSON, sends the ticket to a person.
Prompts live in prompts/*.md.
"""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

from . import grounding

PROMPTS = Path(__file__).parent / "prompts"
ESCALATION_REASONS = ("legal_threat", "chargeback", "strong_complaint")


@cache
def prompt_text(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").strip()


def escalation_prompt(masked: str) -> str:
    return f"{prompt_text('escalation_check')}\n\n### INPUT\n{masked}"


def parse_escalation(raw: str) -> tuple[bool, str] | None:
    """(escalate, reason) or None for a missing or malformed answer."""
    try:
        data = json.loads(grounding.strip_fences(str(raw)))
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("escalate"), bool):
        return None
    reason = data.get("reason")
    if data["escalate"]:
        return True, reason if reason in ESCALATION_REASONS else "strong_complaint"
    return False, "none"


def _lines(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        return [line for k, v in value.items() for line in _lines(v, f"{prefix}{k}: ")]
    if isinstance(value, list):
        return [line for v in value for line in _lines(v, prefix)]
    return [f"{prefix}{value}"]


def evidence_text(tool_results: list[dict[str, Any]], policy: Any) -> str:
    """The evidence a commitment may rest on, as plain lines: every tool result value and the configured policy."""
    lines: list[str] = []
    for tr in tool_results:
        if tr.get("result") is not None:
            lines.append(f"[{tr.get('tool')}]")
            lines.extend(_lines(tr["result"]))
    lines.append("[shop policy]")
    lines.extend([f"refund_cap_eur: {policy.refund_cap_eur}", f"return_window_days: {policy.return_window_days}",
                  f"free_shipping_threshold_eur: {policy.free_shipping_threshold_eur}",
                  f"standard_shipping_eur: {policy.standard_shipping_eur}",
                  f"discounts_allowed: {str(policy.discounts_allowed).lower()}"])
    return "\n".join(lines)


def claim_prompt(reply: str, evidence: str) -> str:
    return f"{prompt_text('claim_check')}\n\n### INPUT\nREPLY:\n{reply}\n\nEVIDENCE:\n{evidence}"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip().casefold()


def verify_claims(raw: str, evidence: str) -> list[str] | None:
    """The commitments without a verified quote ([] = all supported), or None for a missing/malformed answer.
    A claim the model marks supported counts only if its quote is really in the evidence."""
    try:
        data = json.loads(grounding.strip_fences(str(raw)))
    except (TypeError, ValueError):
        return None
    claims = data.get("claims") if isinstance(data, dict) else None
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        return None
    haystack = _norm(evidence)
    unsupported = []
    for c in claims:
        quote = _norm(c.get("evidence") or "")
        if not (c.get("supported") is True and len(quote) >= 3 and quote in haystack):
            unsupported.append(str(c.get("claim") or "unnamed commitment")[:120])
    return unsupported
