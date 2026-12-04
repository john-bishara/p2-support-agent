"""Model-free review steps shared by the server and the static browser demo.

The pipeline (pipeline.py) and the approve endpoint (app.py) call these functions; the GitHub Pages demo runs the
same file in the browser through Pyodide (browser_demo.py). Nothing here calls a model, the network or the clock
except through the approval store.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from . import grounding, policy_guard
from .approvals import ApprovalStore
from .config import Policy

AI_LABEL = "KI-generiert / AI-generated"
DISCLOSURE = {
    "de": "Diese Antwort wurde mit Unterstützung von KI erstellt und von einem Menschen geprüft.",
    "en": "This reply was drafted with the help of AI and reviewed by a person.",
}
NOT_SENDERS_ORDER = "needs human: order does not belong to sender"


def render_customer_reply(reply: str, lang: str) -> str:
    """Customer-facing template: the approved reply plus the AI-disclosure sentence (AI Act Art. 50)."""
    return f"{reply.rstrip()}\n\n—\n{DISCLOSURE.get(lang, DISCLOSURE['en'])}"


@dataclass
class DraftReview:
    ground: grounding.GroundingResult
    guard: policy_guard.GuardResult
    orders: dict[str, Any]  # the orders the draft was given, by order id
    reasons: list[str]  # every deterministic reason that keeps the draft from "ready to approve"


def review_draft(raw: str, tool_results: list[dict[str, Any]], policy: Policy, draft_source: str) -> DraftReview:
    """Grounding check, policy guard and the hand-off reasons that need no model. `draft_source` is where the draft
    came from ("none: ..." = no AI output)."""
    ground = grounding.check(raw, tool_results, policy)
    parsed = ground.draft
    orders = {tr["args"]["order_id"]: tr["result"] for tr in tool_results
              if tr["tool"] == "get_order" and tr["result"] is not None}
    guard = (policy_guard.check(parsed["reply"], parsed["actions"], policy, orders)
             if parsed is not None else policy_guard.GuardResult(False, []))
    reasons = ground.reasons + guard.reasons
    if draft_source.startswith("none"):
        reasons.insert(0, f"needs human: no AI output ({draft_source.removeprefix('none: ')})")
    if any(tr.get("note") == "order does not belong to sender" for tr in tool_results):
        reasons.append(NOT_SENDERS_ORDER)
    return DraftReview(ground, guard, orders, reasons)


def draft_record(message_id: str, parsed: dict[str, Any] | None, raw: str, tool_results: list[dict[str, Any]],
                 ground: grounding.GroundingResult, guard: policy_guard.GuardResult,
                 policy: Policy) -> dict[str, Any]:
    return {
        "id": f"draft-{message_id}", "label": AI_LABEL,
        "reply": parsed["reply"] if parsed else None,
        "actions": parsed["actions"] if parsed else [],
        "raw": None if parsed else raw[:2000],
        "tool_results_used": tool_results,
        "grounding": {"ok": ground.ok, "reasons": ground.reasons, "facts": ground.facts},
        "guard": {"ok": guard.ok if parsed else False, "reasons": guard.reasons},
        "required_role": (policy_guard.required_role(parsed["reply"], parsed["actions"], policy)
                          if parsed else "supervisor"),
    }


def queue_actions(store: ApprovalStore, message_id: str, intent: str, actions: list[dict[str, Any]],
                  orders: dict[str, Any], policy: Policy) -> list[int]:
    """Model actions are proposals. They are validated against order data and policy and refunds are capped at the
    order total; the required role then follows from the cumulative amount vs the refund cap (approvals.py)."""
    ids: list[int] = []
    seen: set[tuple[str, str]] = set()
    for a in actions:
        order = orders.get(a["order_id"])
        key = (a["type"], a["order_id"])
        if order is None or key in seen or not policy_guard.within_return_window(order, policy):
            continue
        seen.add(key)
        if a["type"] == "refund_request":
            if intent != "return_refund":
                continue
            amount = min(Decimal(str(a["amount_eur"])), Decimal(str(order["total_eur"])))
            req = store.create_request(message_id, "refund_request", {"order_id": a["order_id"], "amount_eur": amount})
        else:
            req = store.create_request(message_id, "return_label_request", {"order_id": a["order_id"]})
        ids.append(req["id"])
    return ids


@dataclass(frozen=True)
class Refusal:
    status_code: int
    message: str
    audit: dict[str, Any] | None = None  # detail of a "draft_approval_denied" audit event, if one is written


def reply_approval_refusal(message: dict[str, Any], role: str, store: ApprovalStore) -> Refusal | None:
    """Why `role` may not approve this message's reply now, or None if it may. Recomputed from the stored reply
    text, never trusted from the record."""
    if message["status"] != "ready_to_approve":
        return Refusal(409, f"draft is not approvable (status {message['status']})")
    reply, actions = message["draft"]["reply"], message["draft"]["actions"]
    # Supervisor whenever the reply states ANY amount above the cap, whatever the verb, or proposes a refund above it
    # (review finding 2).
    needed = policy_guard.required_role(reply, actions, store.policy)
    if store.role_rank(role) < store.policy.roles[needed]:
        cap = store.policy.refund_cap_eur
        shown = f"{cap:.0f}" if cap == cap.to_integral_value() else f"{cap:.2f}"  # €50, or €49.99: never rounded
        return Refusal(403, f"this reply states an amount above the €{shown} cap: "
                            "supervisor required",
                       {"message_id": message["id"], "role": role, "required_role": "supervisor"})
    # A reply that talks about a refund must not go out while its refund request is undecided, or after it was
    # rejected (review finding 10).
    if policy_guard.mentions_refund(reply):
        refunds = [a for a in store.list_requests()
                   if a["message_id"] == message["id"] and a["kind"] == "refund_request"]
        if any(a["status"] == "rejected" for a in refunds):
            return Refusal(409, "the refund request for this message was rejected: a reply about a refund cannot "
                                "be approved",
                           {"message_id": message["id"], "role": role, "reason": "refund request rejected"})
        if any(a["status"] in ("pending", "executing") for a in refunds):
            return Refusal(409, "decide the refund request for this message first")
    return None
