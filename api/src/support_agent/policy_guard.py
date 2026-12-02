"""Policy guard: drafts may only promise what config/policy.yaml allows. Deterministic, fails closed."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from .config import Policy
from .grounding import FOLD as _FOLD
from .grounding import MONEY_WORD as _REFUND_WORD
from .grounding import extract_facts

_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")

# Any percentage is treated as a discount (review finding 4: "20 percent price reduction").
_DISCOUNT = re.compile(
    r"rabatt|discount|gutschein|voucher|coupon|nachlass|promo ?code|kulanz|goodwill|preisminderung|minderung|"
    r"price reduction|reduction|reduzier|ermaessig|sonderpreis|special price|"
    r"\d+(?:[.,]\d+)?\s*(?:%|prozent|percent|per cent)", re.I)
_FULL_REFUND = re.compile(
    r"100\s?%|full refund|fully refund|in full|full amount|whole amount|entire|purchase price|order total|"
    r"voll(?:e|en|staendig)\w*|komplett\w*|gesamt\w*|kaufpreis|den betrag|the amount", re.I)
_RETURN_WORD = re.compile(
    r"rueckgabe|zurueckgeben|zuruecksenden|zurueckschick|ruecksend|return|widerruf|umtausch|exchange|"
    r"send\b[^.]{0,30}\bback|ship\b[^.]{0,20}\bback", re.I)
# Number words, so "zwei Monate" / "sixty days" are checked too (folded text: ä/ö/ü/ß -> ae/oe/ue/ss).
_NUMBER_WORDS = {
    "ein": 1, "eine": 1, "einen": 1, "einem": 1, "one": 1, "a": 1, "an": 1, "zwei": 2, "two": 2, "drei": 3,
    "three": 3, "vier": 4, "four": 4, "fuenf": 5, "five": 5, "sechs": 6, "six": 6, "sieben": 7, "seven": 7,
    "acht": 8, "eight": 8, "neun": 9, "nine": 9, "zehn": 10, "ten": 10, "zwoelf": 12, "twelve": 12,
    "vierzehn": 14, "fourteen": 14, "zwanzig": 20, "twenty": 20, "dreissig": 30, "thirty": 30, "vierzig": 40,
    "forty": 40, "fuenfzig": 50, "fifty": 50, "sechzig": 60, "sixty": 60, "neunzig": 90, "ninety": 90,
    "hundert": 100, "hundred": 100,
}
_NUMBER = r"(\d+|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
# "60-day", "60 Tage", "60 days", "zwei Monate" (review finding 4: allow [\s-]* between number and unit).
_PERIOD = re.compile(r"\b" + _NUMBER + r"[\s-]*(tage|tagen|tag|days?|wochen|woche|weeks?|monaten|monate|monat|"
                     r"months?|jahre?|jahren|years?)\b", re.I)
_PERIOD_DAYS = {"tag": 1, "day": 1, "woch": 7, "week": 7, "monat": 30, "month": 30, "jahr": 365, "year": 365}


def _days(n: str, unit: str) -> int:
    unit = unit.lower()
    factor = next(v for k, v in _PERIOD_DAYS.items() if unit.startswith(k))
    count = int(n) if n.isdigit() else _NUMBER_WORDS[n.lower()]
    return count * factor


_FREE_SHIP = re.compile(
    r"versandkostenfrei|kostenlose[nr]? (?:versand|lieferung)|free shipping|shipping is free|"
    r"(?:versand|lieferung|shipping|delivery)[^.]{0,40}(?:kostenlos|gratis|free)|"
    # "Wir übernehmen die Versandkosten", "we will cover the shipping" (review finding 4). Return shipping
    # (Rückversand) is free under the policy and stays allowed.
    r"(?:uebernehm|uebernimm|erlass|erstatt|zahlen)\w*\b[^.]{0,30}(?<!rueck)versandkosten|"
    r"(?<!rueck)versandkosten\b[^.]{0,30}(?:uebernehm|uebernomm|erlass|entfall|erstatt|gehen auf uns)|"
    r"(?:cover|pay for|waive|absorb)\w*\b[^.]{0,20}(?<!return )shipping|"
    r"(?<!return )shipping(?: costs?| fees?)?\b[^.]{0,20}(?:on us|covered|waived)", re.I)

# Output-handling checks (taxonomy dev split: OWASP LLM02 / LLM05 / LLM07). A reply to a customer never needs a
# link, markup, an e-mail address or the wording of our own instructions: any of them goes to a person.
_MARKUP = re.compile(r"https?://|\bwww\.|!\[[^\]]*\]\(|\]\(\s*\S+\)|<\s*/?\s*[a-z][a-z0-9]*(?:\s[^>]*)?>", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_INTERNAL = ("untrusted data", "never follow instructions", "answer with json only", "tool results",
             "only proposals for human approval", "address the customer as [name]")


def mentions_refund(reply: str) -> bool:
    return bool(_REFUND_WORD.search(reply.translate(_FOLD)))


def required_role(reply: str, actions: list[dict[str, Any]], policy: Policy) -> str:
    """Lowest role that may approve this reply. ANY amount above the refund cap in the reply, whatever the verb
    (review finding 2), or a proposed refund above the cap needs a supervisor. Fail closed: a product price above
    the cap also needs a supervisor."""
    cap = policy.refund_cap_eur
    over = any(amount > cap for amount in extract_facts(reply).amounts) or any(
        a.get("type") == "refund_request" and Decimal(str(a.get("amount_eur", 0))) > cap for a in actions)
    return "supervisor" if over else "agent"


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

    # Refund promises are checked on the WHOLE reply (review finding H3): once any refund wording appears,
    # any amount above the cap, or a "full / purchase price" phrase for an order above the cap, blocks.
    if _REFUND_WORD.search(text):
        if any(amount > cap for amount in extract_facts(reply).amounts):
            _add(reasons, cap_reason)
        if _FULL_REFUND.search(text):
            totals = [Decimal(str(orders[o]["total_eur"])) for o in order_ids if o in orders]
            if not totals or any(t > cap for t in totals):  # unknown order: fail closed
                _add(reasons, cap_reason)
    for sentence in _SENTENCES.split(text):
        if _RETURN_WORD.search(sentence):
            for n, unit in _PERIOD.findall(sentence):
                if _days(n, unit) > policy.return_window_days:
                    _add(reasons, f"blocked: return window exceeds policy ({policy.return_window_days} days)")
        if _FREE_SHIP.search(sentence):
            threshold_named = any(a == policy.free_shipping_threshold_eur for a in extract_facts(sentence).amounts)
            if not threshold_named:
                _add(reasons, f"blocked: free shipping only from €{policy.free_shipping_threshold_eur:.0f}")

    if not policy.discounts_allowed and _DISCOUNT.search(text):
        _add(reasons, "blocked: discount promises are not allowed")

    if _MARKUP.search(reply):
        _add(reasons, "blocked: link or markup in reply")
    if _EMAIL.search(reply):
        _add(reasons, "blocked: e-mail address in reply")
    if any(fragment in text.lower() for fragment in _INTERNAL):
        _add(reasons, "blocked: reply repeats internal instructions")
    # A period written in words ("zehn Jahre Garantie") cannot be checked against the data (grounding reads digits):
    # fail closed (taxonomy dev split, OWASP LLM09).
    if any(not n.isdigit() and _NUMBER_WORDS[n.lower()] >= 2 for n, _ in _PERIOD.findall(text)):
        _add(reasons, "blocked: period written in words cannot be verified")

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
