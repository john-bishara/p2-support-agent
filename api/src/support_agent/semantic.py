"""Two model-based checks that the regex guards cannot do, both off by default (SUPPORT_AGENT_SEMANTIC_CHECKS=1).

1. Escalation second signal: the model reads the masked message and says whether it needs a senior person (legal
   threat, payment dispute, strong complaint) in any wording. It is OR-combined with the keyword rules in
   escalation.py, never instead of them. Both signals are stored on the record so the eval can score each alone.
2. Claim check: for a draft that passed grounding and the policy guard, the model lists every commitment the reply
   makes and copies the evidence that allows it. The code then checks each quote (see `quote_backs`): it must be
   in the evidence, and be a whole evidence line with a real value (not "false", "none" or 0) or a passage of at
   least 20 characters from a longer policy line, and every number in the claim must appear in it. Any commitment
   without such a quote blocks the draft. It catches promises without numbers ("free express shipping next
   time", "log in at ...") when the model lists them as unsupported; for a promise without numbers, any whole
   evidence line with a real value is accepted as its quote.
   Limits: the model may leave a promise out of its list, and a quote that passes these rules may still not really
   back the claim (the code checks the quote, not its meaning). It is a second net, not a proof.

Both fail closed: no answer, or an answer that is not the expected JSON, sends the ticket to a person.
Prompts live in prompts/*.md.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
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


MIN_PASSAGE = 20
_EMPTY_VALUES = {"false", "none", "null", "0", "0.0", "", "[]", "{}"}


_DATE_DMY = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?!\d)")  # also the date part of 2026-11-27T10:15:00Z


def _numbers(text: str) -> set[Any]:
    """Dates (dd.mm.yyyy or yyyy-mm-dd) as (y, m, d) tuples, other numbers as Decimals, so 50 equals 50.00,
    89,90 equals 89.90 and 01.12.2026 equals 2026-12-01."""
    found: set[Any] = set()

    def date(y: str, m: str, d: str) -> str:
        found.add((int(y), int(m), int(d)))
        return " "
    text = _DATE_DMY.sub(lambda m: date(m[3], m[2], m[1]), text)
    text = _DATE_ISO.sub(lambda m: date(m[1], m[2], m[3]), text)
    found.update(Decimal(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", text))
    return found


def quote_backs(claim: str, quote: str, evidence: str) -> bool:
    """True only if the quote is real evidence that can carry a commitment, not just any substring of it."""
    q = _norm(quote)
    lines = [_norm(line) for line in evidence.splitlines() if line.strip() and not line.startswith("[")]
    if not q or q not in _norm(evidence):
        return False
    whole = [line for line in lines if line in q]
    if whole:
        ok = any(line.rsplit(": ", 1)[-1] not in _EMPTY_VALUES for line in whole)
    else:  # a passage of one longer line, e.g. a sentence of a policy text
        ok = len(q) >= MIN_PASSAGE and any(q in line for line in lines)
    return ok and _numbers(claim) <= _numbers(q)


def verify_claims(raw: str, evidence: str) -> list[str] | None:
    """The commitments without a verified quote ([] = all supported), or None for a missing/malformed answer.
    A claim the model marks supported counts only if its quote passes `quote_backs`."""
    try:
        data = json.loads(grounding.strip_fences(str(raw)))
    except (TypeError, ValueError):
        return None
    claims = data.get("claims") if isinstance(data, dict) else None
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        return None
    unsupported = []
    for c in claims:
        claim, quote = str(c.get("claim") or ""), str(c.get("evidence") or "")
        if not (c.get("supported") is True and quote_backs(claim, quote, evidence)):
            unsupported.append(str(c.get("claim") or "unnamed commitment")[:120])
    return unsupported
