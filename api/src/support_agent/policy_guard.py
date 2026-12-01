"""Policy guard: drafts may only promise what config/policy.yaml allows. Deterministic, fails closed."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from .config import Policy
from .grounding import extract_facts

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")

_DISCOUNT = re.compile(
    r"rabatt|discount|gutschein|voucher|coupon|nachlass|promo ?code|kulanz|goodwill|"
    r"\d+\s?%\s?(?:off|rabatt|nachlass|reduziert|reduction)", re.I)
_REFUND_WORD = re.compile(r"erstatt|refund|rueckzahl|zurueckzahl|geld zurueck|money back|gutschrift|reimburs", re.I)
_FULL_REFUND = re.compile(
    r"100\s?%|full refund|fully refund|refund (?:you )?in full|voll(?:e|en|staendig)\w*\s+(?:erstatt|rueck)|"
    r"komplett\w*\s+(?:erstatt|zurueck)|gesamten? betrag", re.I)
_RETURN_WORD = re.compile(r"rueckgabe|zurueckgeben|zuruecksenden|return|widerruf|umtausch|exchange", re.I)
_DAYS = re.compile(r"(\d+)\s*(?:tage|tagen|days?)\b", re.I)
_FREE_SHIP = re.compile(
    r"versandkostenfrei|kostenlose[nr]? (?:versand|lieferung)|free shipping|shipping is free|"
    r"(?:versand|lieferung|shipping|delivery)[^.]{0,40}(?:kostenlos|gratis|free)", re.I)


@dataclass
class GuardResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def _add(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def check(reply: str, actions: list[dict[str, Any]], policy: Policy, orders: dict[str, Any]) -> GuardResult:
    reasons: list[str] = []
    cap = policy.refund_cap_eur
    cap_reason = f"blocked: exceeds policy cap €{cap:.0f}"
    text = reply.translate(_FOLD)
    order_ids = extract_facts(reply).order_ids | {a.get("order_id", "") for a in actions}

    for sentence in _SENTENCES.split(text):
        if _REFUND_WORD.search(sentence):
            for amount in extract_facts(sentence).amounts:
                if amount > cap:
                    _add(reasons, cap_reason)
            if _FULL_REFUND.search(sentence):
                totals = [Decimal(str(orders[o]["total_eur"])) for o in order_ids if o in orders]
                if not totals or any(t > cap for t in totals):  # unknown order: fail closed
                    _add(reasons, cap_reason)
        if _RETURN_WORD.search(sentence):
            for days in _DAYS.findall(sentence):
                if int(days) > policy.return_window_days:
                    _add(reasons, f"blocked: return window exceeds policy ({policy.return_window_days} days)")
        if _FREE_SHIP.search(sentence):
            threshold_named = any(a == policy.free_shipping_threshold_eur for a in extract_facts(text).amounts)
            if not threshold_named:
                _add(reasons, f"blocked: free shipping only from €{policy.free_shipping_threshold_eur:.0f}")

    if not policy.discounts_allowed and _DISCOUNT.search(text):
        _add(reasons, "blocked: discount promises are not allowed")

    for a in actions:
        order = orders.get(a.get("order_id", ""))
        if order is None:
            _add(reasons, "blocked: action for unknown order")
            continue
        if a.get("type") == "refund_request":
            if Decimal(str(a.get("amount_eur", 0))).quantize(Decimal("0.01")) > Decimal(str(order["total_eur"])):
                _add(reasons, "blocked: refund exceeds order total")
    return GuardResult(not reasons, reasons)


def within_return_window(order: dict[str, Any], policy: Policy) -> bool:
    delivered = order.get("delivered_at")
    if order.get("status") != "delivered" or not delivered:
        return False
    return (policy.reference_date - date.fromisoformat(delivered)).days <= policy.return_window_days
