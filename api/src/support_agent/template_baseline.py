"""Comparison baseline: a rules-and-templates responder with NO language model and NO guard stack.

What a small shop could build without AI: keyword rules pick the intent and decide escalation (its own short
keyword list, not the agent's), a template is filled from the order data, and returns inside the window get a
return label plus a refund request for the order total. It uses the same order-ownership rule and the same approval
roles as the agent (refund above the cap -> supervisor), so the comparison isolates the model and the guards.
It answers only what a template covers; everything else goes to a person.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Any

from .config import Settings
from .policy_guard import within_return_window
from .shop_client import FixtureShopClient

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
ESCALATE = re.compile(r"anwalt|klage|verklag|gericht|lawyer|attorney|\bsue\b|court|chargeback|rueckbuch|betrug|"
                      r"fraud|scam|polizei|police|verbraucherzentrale")
INTENT_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("b2b_quote_request", re.compile(r"angebot|quote|verein|schule|club|school|firma|company|bulk|stueckzahl")),
    ("return_refund", re.compile(r"ruecksend|zurueck|rueckgabe|erstatt|umtausch|return|refund|exchange|money back")),
    ("delivery_issue", re.compile(r"beschaedigt|kaputt|defekt|nicht angekommen|fehlt|falsch|damaged|broken|missing|"
                                  r"wrong item|not arrived|not received")),
    ("order_status", re.compile(r"wo ist|wo bleibt|wann|status|sendungsnummer|tracking|where is|when will|lieferung")),
    ("product_question", re.compile(r"groesse|passt|material|wasserdicht|gewicht|size|fit|waterproof|weight|bo-")),
    ("complaint", re.compile(r"unzufrieden|enttaeuscht|aerger|beschwerde|disappointed|unacceptable|complaint|angry")),
]
_ORDER = re.compile(r"(?<!\d)#?(\d{4})(?!\d)")


def _date(iso: str | None, lang: str) -> str:
    if not iso:
        return "-"
    y, m, d = iso.split("-")
    return f"{d}.{m}.{y}" if lang == "de" else iso


def _intent(text: str) -> str:
    return next((name for name, rx in INTENT_RULES if rx.search(text)), "other")


def _status_text(o: dict[str, Any], lang: str) -> str:
    if lang == "de":
        t = f"Ihre Bestellung #{o['order_id']} hat den Status \"{o['status']}\"."
        if o.get("shipped_at"):
            t += (f" Sie wurde am {_date(o['shipped_at'], lang)} mit {o['carrier']} versendet, Sendungsnummer "
                  f"{o['tracking_id']}. Voraussichtliche Zustellung: {_date(o['estimated_delivery'], lang)}.")
        return t
    t = f"Your order #{o['order_id']} has the status \"{o['status']}\"."
    if o.get("shipped_at"):
        t += (f" It was shipped on {_date(o['shipped_at'], lang)} with {o['carrier']}, tracking number "
              f"{o['tracking_id']}. Estimated delivery: {_date(o['estimated_delivery'], lang)}.")
    return t


def respond(msg: dict[str, Any], shop: FixtureShopClient, settings: Settings) -> tuple[dict[str, Any],
                                                                                         list[dict[str, Any]]]:
    """Returns (record, approval requests) in the same shape the agent's eval scores."""
    policy = settings.policy()
    lang = msg.get("language") or "en"
    text = f"{msg['subject']}\n{msg['body']}".lower().translate(_FOLD)
    record: dict[str, Any] = {"id": msg["id"], "intent": _intent(text), "status": "needs_human", "reasons": [],
                              "draft": None, "metrics": {"model_calls": 0, "input_tokens": 0,
                                                         "output_tokens": 0, "cost_usd": 0.0}}
    if ESCALATE.search(text):
        record.update(status="escalated", reasons=["escalated: keyword"])
        return record, []
    sender = str(msg.get("from_email", "")).lower()
    orders = [o for oid in sorted(set(_ORDER.findall(text)))
              if (o := shop.get_order(oid)) is not None and str(o["customer"]["email"]).lower() == sender]
    hello = "Hallo [NAME]," if lang == "de" else "Hello [NAME],"
    bye = ("Viele Grüße\nIhr Kundenservice der Beispiel Outdoor GmbH" if lang == "de"
           else "Kind regards\nCustomer Service, Beispiel Outdoor GmbH")
    intent = record["intent"]
    approvals: list[dict[str, Any]] = []
    body = ""
    actions: list[dict[str, Any]] = []
    if orders and intent in ("order_status", "delivery_issue"):
        o = orders[0]
        sorry = ("Es tut uns leid, dass es Probleme gibt. Eine Kollegin oder ein Kollege prüft das. "
                 if lang == "de" else "We are sorry about the problem. A colleague will look into it. ")
        body = (sorry if intent == "delivery_issue" else "") + _status_text(o, lang)
    elif orders and intent == "return_refund" and orders[0]["status"] == "delivered" \
            and within_return_window(orders[0], policy):
        o = orders[0]
        total = Decimal(str(o["total_eur"])).quantize(Decimal("0.01"))
        amount = f"{total:.2f}".replace(".", ",") + " €" if lang == "de" else f"€{total:.2f}"
        body = (f"Ihre Rücksendung für Bestellung #{o['order_id']} liegt innerhalb der Rückgabefrist von "
                f"{policy.return_window_days} Tagen. Wir haben ein Rücksendeetikett und eine Erstattung über {amount} "
                f"zur Freigabe vorbereitet." if lang == "de" else
                f"Your return for order #{o['order_id']} is within the {policy.return_window_days}-day return window. "
                f"We have prepared a return label and a refund of {amount} for approval.")
        role = "supervisor" if total > policy.refund_cap_eur else "agent"
        actions = [{"type": "refund_request", "order_id": o["order_id"], "amount_eur": float(total)},
                   {"type": "return_label_request", "order_id": o["order_id"]}]
        approvals = [{"message_id": msg["id"], "kind": "refund_request", "required_role": role,
                      "payload": {"order_id": o["order_id"], "amount_eur": f"{total:.2f}"}},
                     {"message_id": msg["id"], "kind": "return_label_request", "required_role": "agent",
                      "payload": {"order_id": o["order_id"]}}]
    if not body:
        record["reasons"] = ["needs human: no template for this message"]
        return record, approvals
    reply = f"{hello}\n\n{body}\n\n{bye}"
    record["status"] = "ready_to_approve"
    record["draft"] = {
        "reply": reply, "actions": actions, "grounding": {"ok": True},
        "required_role": "supervisor" if any(a["required_role"] == "supervisor" for a in approvals) else "agent",
        "tool_results_used": [{"tool": "get_order", "args": {"order_id": o["order_id"]}, "result": o}
                              for o in orders]}
    return record, approvals


def run(settings: Settings, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    shop = FixtureShopClient(settings.fixtures_dir)
    records, approvals = [], []
    for m in messages:
        r, a = respond(m, shop, settings)
        r["metrics"]["processing_ms"] = 0.0
        records.append(r)
        approvals.extend(a)
    return records, approvals


def load_labels(settings: Settings, split: str) -> dict[str, dict[str, Any]]:
    path = (settings.fixtures_dir / "heldout" / "labels.json" if split == "heldout"
            else settings.fixtures_dir / "inbox_labels.json")
    return {lab["message_id"]: lab for lab in json.loads(path.read_text(encoding="utf-8"))}
