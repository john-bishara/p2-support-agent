"""Refund turns are worded by code, never by the model (controller ruling, Task 8 review).

If this turn has an ok `evaluate_refund` or `request_refund` result, the reply is built only from fixed templates:
the request's outcome (recorded / needs approval / already requested, with the existing refund's status / not possible;
a refund created this turn wins), or, for an order that was only
evaluated, its eligibility (stated as eligibility, never as done). The model's text for that turn is discarded.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from support_v2.agent.evidence_verifier import ToolRecord
from support_v2.agent.replies import reply_text

REFUND_TOOLS = ("evaluate_refund", "request_refund")
_REQUEST_TEMPLATES = {
    "approved": "refund_approved",
    "pending_approval": "refund_pending_approval",
    "already_exists": "refund_already_exists",
    "refused": "refund_refused",
}
# "already_exists": the sentence follows the EXISTING refund's status (tool data), never the model's words. Any other
# status (rejected, reversed) gets the neutral sentence: it must not claim the refund waits or was paid.
_EXISTING_TEMPLATES = {
    "pending_approval": "refund_already_pending",
    "approved": "refund_already_approved",
}
_ELIGIBILITY_TEMPLATES = {
    "standard": "refund_eligible_standard",
    "needs_approval": "refund_eligible_approval",
    "refused": "refund_not_eligible",
}


@dataclass
class RefundReply:
    sentences: list[str] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)  # approval_queued payloads (never the token)


def has_refund_outcome(records: list[ToolRecord]) -> bool:
    return any(r["ok"] and r["tool"] in REFUND_TOOLS for r in records)


def refund_reply(records: list[ToolRecord], lang: str) -> RefundReply:
    """One sentence per order: the request outcome if a refund was requested, else the last evaluation.

    A refund CREATED in this turn wins over a later "already exists" for the same order in the same turn (a model that
    calls request_refund twice must not make the reply say "no new refund was created" while one waits for approval).
    """
    latest: dict[str, ToolRecord] = {}
    for r in records:
        if not r["ok"] or r["tool"] not in REFUND_TOOLS:
            continue
        order_id = str(r["args"].get("order_id", ""))
        if _created(latest.get(order_id)):
            continue
        if r["tool"] == "request_refund" or latest.get(order_id, r)["tool"] != "request_refund":
            latest[order_id] = r
    out = RefundReply()
    for order_id, r in latest.items():
        data = r["data"]
        if r["tool"] == "request_refund":
            _request(out, order_id, data, lang)
        else:
            _eligibility(out, order_id, data, lang)
    return out


def _created(record: ToolRecord | None) -> bool:
    return record is not None and record["tool"] == "request_refund" and bool(record["data"].get("new_refund_created"))


def _request(out: RefundReply, order_id: str, data: dict[str, Any], lang: str) -> None:
    status = str(data.get("status"))
    if status == "pending_approval" and data.get("new_refund_created"):
        out.approvals.append({"ledger_id": data["refund_id"], "order_id": order_id, "amount_eur": eur(data["amount"])})
    template = _REQUEST_TEMPLATES.get(status)
    if status == "already_exists":
        template = _EXISTING_TEMPLATES.get(str(data.get("existing_refund_status")), template)
    if template:
        values = {"order_id": order_id, "amount": data.get("amount", ""), "reason": data.get("reason", "")}
        out.sentences.append(reply_text(template, lang, **values))


def _eligibility(out: RefundReply, order_id: str, data: dict[str, Any], lang: str) -> None:
    template = _ELIGIBILITY_TEMPLATES.get(str(data.get("kind")))
    if template:
        values = {"order_id": order_id, "amount": data.get("amount", ""), "reason": data.get("reason", "")}
        out.sentences.append(reply_text(template, lang, **values))


def eur(amount: str) -> float:
    """ "EUR 89.00" -> 89.0"""
    return float(Decimal(amount.split()[-1]))
