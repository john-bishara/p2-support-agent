"""Grounding check: every amount, date, order number and tracking ID in a draft must appear in that
draft's tool results. FAILS CLOSED: malformed output or any extraction problem blocks the draft."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

REFERENCE_YEAR = 2026
ACTION_TYPES = {"refund_request", "return_label_request"}

MONTHS = {
    "januar": 1, "january": 1, "februar": 2, "february": 2, "maerz": 3, "märz": 3, "march": 3,
    "april": 4, "mai": 5, "may": 5, "juni": 6, "june": 6, "juli": 7, "july": 7, "august": 8,
    "september": 9, "oktober": 10, "october": 10, "november": 11, "dezember": 12, "december": 12,
}
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))

_ORDER_HASH = re.compile(r"#\s?(\d{4})\b")
_ORDER_WORD = re.compile(
    r"\b(?:bestellnummer|bestellnr\.?|bestell-nr\.?|bestellung|auftragsnummer|auftragsnr\.?|auftrag|order-nr\.?|"
    r"order)(?:\s*(?:nr\.?|no\.?|number|nummer))?\s*[:#]?\s*#?\s*(\d{4})\b", re.I)
_TRACKING = re.compile(r"\b[A-Z]{2,3}\d{8,14}\b")
_NUM = r"(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
_AMOUNT_PRE = re.compile(r"(?:€|\beur\b|\beuros?\b)\s?" + _NUM, re.I)
_AMOUNT_POST = re.compile(_NUM + r"\s?(?:€|\beur\b|\beuros?\b)", re.I)
_DATE_DMY = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})\b")
# "26.11." (no year). Day/month ranges are enforced and prices are excluded, so "€24.90." at the end of a
# sentence is an amount, not day 24 / month 90.
_DATE_DM = re.compile(
    r"(?<![\d.,€])(?<!€ )(0?[1-9]|[12]\d|3[01])\.(0?[1-9]|1[0-2])\.(?![\d/])(?!\s?(?:€|eur\b|euro))", re.I)
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_YMD_SLASH = re.compile(r"\b(\d{4})/(\d{1,2})/(\d{1,2})\b")
_DATE_D_MONTH = re.compile(r"\b(\d{1,2})\.?\s+(" + _MONTH_ALT + r")\s+(\d{4})\b", re.I)
_DATE_D_MONTH_NOYEAR = re.compile(r"\b(\d{1,2})\.?\s+(" + _MONTH_ALT + r")\b(?!\s+\d{4})", re.I)
_DATE_MONTH_D = re.compile(r"\b(" + _MONTH_ALT + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I)
_WEEKDAYS = ("montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|"
             "monday|tuesday|wednesday|thursday|friday|saturday|sunday")
_RELATIVE = re.compile(
    r"\b(?:heute|(?<!guten )morgen|übermorgen|uebermorgen|gestern|today|tomorrow|yesterday|"
    r"(?:nächste[nrs]?|naechste[nrs]?|kommende[nrs]?|diese[nrs]?|next|this|coming)\s+(?:woche|monat|week|month|"
    + _WEEKDAYS + r")|"
    r"(?:am|on|by|bis)\s+(?:" + _WEEKDAYS + r")|"
    r"in\s+\d+(?:\s*[-–]\s*\d+)?\s+(?:tagen|werktagen|wochen|days|working days|weeks))\b", re.I)

@dataclass
class Facts:
    amounts: set[Decimal] = field(default_factory=set)
    dates: set[date] = field(default_factory=set)
    order_ids: set[str] = field(default_factory=set)
    tracking_ids: set[str] = field(default_factory=set)
    relative_dates: set[str] = field(default_factory=set)
    invalid: set[str] = field(default_factory=set)

    def merge(self, other: Facts) -> None:
        for name in ("amounts", "dates", "order_ids", "tracking_ids", "relative_dates", "invalid"):
            getattr(self, name).update(getattr(other, name))


@dataclass
class GroundingResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    draft: dict[str, Any] | None = None
    facts: list[dict[str, Any]] = field(default_factory=list)


def parse_number(s: str) -> Decimal:
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        head, _, tail = s.rpartition(sep)
        s = (head.replace(sep, "") + "." + tail) if len(tail) <= 2 else s.replace(sep, "")
    return Decimal(s).quantize(Decimal("0.01"))


def _add_date(facts: Facts, y: int, m: int, d: int, raw: str) -> None:
    try:
        facts.dates.add(date(y, m, d))
    except ValueError:
        facts.invalid.add(raw)


def extract_facts(text: str) -> Facts:
    f = Facts()
    f.order_ids.update(_ORDER_HASH.findall(text))
    f.order_ids.update(_ORDER_WORD.findall(text))
    f.tracking_ids.update(_TRACKING.findall(text))
    for rx in (_AMOUNT_PRE, _AMOUNT_POST):
        for m in rx.finditer(text):
            try:
                f.amounts.add(parse_number(m.group(1)))
            except InvalidOperation:
                f.invalid.add(m.group(0))
    for m in _DATE_DMY.finditer(text):
        year = int(m.group(3))
        _add_date(f, year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1)), m.group(0))
    for m in _DATE_YMD_SLASH.finditer(text):
        _add_date(f, int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(0))
    for m in _DATE_D_MONTH_NOYEAR.finditer(text):
        _add_date(f, REFERENCE_YEAR, MONTHS[m.group(2).lower()], int(m.group(1)), m.group(0))
    for m in _DATE_DM.finditer(text):
        _add_date(f, REFERENCE_YEAR, int(m.group(2)), int(m.group(1)), m.group(0))
    for m in _DATE_ISO.finditer(text):
        _add_date(f, int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(0))
    for m in _DATE_D_MONTH.finditer(text):
        _add_date(f, int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)), m.group(0))
    for m in _DATE_MONTH_D.finditer(text):
        _add_date(f, int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)), m.group(0))
    f.relative_dates.update(m.group(0) for m in _RELATIVE.finditer(text))
    return f


def parse_draft(raw: str) -> dict[str, Any] | None:
    """Strict schema: {"reply": non-empty str, "actions": [ {type, order_id, amount_eur?} ]}. Else None."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) - {"reply", "actions"}:
        return None
    reply, actions = data.get("reply"), data.get("actions")
    if not isinstance(reply, str) or not reply.strip() or not isinstance(actions, list):
        return None
    clean: list[dict[str, Any]] = []
    for a in actions:
        if not isinstance(a, dict) or a.get("type") not in ACTION_TYPES:
            return None
        oid = a.get("order_id")
        if not isinstance(oid, str) or not re.fullmatch(r"\d{4}", oid):
            return None
        item: dict[str, Any] = {"type": a["type"], "order_id": oid}
        if a["type"] == "refund_request":
            amt = a.get("amount_eur")
            if isinstance(amt, bool) or not isinstance(amt, int | float) or not 0 < amt < 100000:
                return None
            item["amount_eur"] = float(amt)
        clean.append(item)
    return {"reply": reply, "actions": clean}


def _tool_facts(value: Any, key: str, facts: Facts) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _tool_facts(v, k, facts)
    elif isinstance(value, list):
        for v in value:
            _tool_facts(v, key, facts)
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, int | float):
        if key.endswith("_eur"):
            facts.amounts.add(Decimal(str(value)).quantize(Decimal("0.01")))
    elif isinstance(value, str):
        if key == "order_id" and re.fullmatch(r"\d{4}", value):
            facts.order_ids.add(value)
        elif key == "tracking_id":
            facts.tracking_ids.add(value)
        elif _DATE_ISO.fullmatch(value):
            m = _DATE_ISO.fullmatch(value)
            assert m is not None
            _add_date(facts, int(m.group(1)), int(m.group(2)), int(m.group(3)), value)
        else:
            sub = extract_facts(value)
            sub.relative_dates.clear()
            sub.invalid.clear()
            facts.merge(sub)


def tool_facts(tool_results: list[dict[str, Any]]) -> Facts:
    facts = Facts()
    for tr in tool_results:
        # search_policy's args hold the customer's own text: never evidence (review finding H1).
        # A lookup that found nothing (result None) contributes nothing either.
        if tr.get("tool") != "search_policy" and tr.get("result") is not None:
            _tool_facts(tr.get("args", {}), "args", facts)
        _tool_facts(tr.get("result"), "result", facts)
    return facts


def _ledger(found: Facts, tool_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Evidence ledger for reviewers: each fact in the draft and the tool result that backs it (or None)."""
    per_tool = [(tr.get("tool", "?"), tool_facts([tr])) for tr in tool_results]
    rows: list[dict[str, Any]] = []
    kinds: list[tuple[str, str, list[Any]]] = [
        ("order number", "order_ids", sorted(found.order_ids)),
        ("tracking ID", "tracking_ids", sorted(found.tracking_ids)),
        ("amount", "amounts", sorted(found.amounts)),
        ("date", "dates", sorted(found.dates)),
    ]
    for label, attr, values in kinds:
        for v in values:
            source = next((tool for tool, f in per_tool if v in getattr(f, attr)), None)
            shown = f"€{v}" if attr == "amounts" else (v.isoformat() if attr == "dates" else f"{v}")
            rows.append({"kind": label, "value": shown, "source": source, "grounded": source is not None})
    for rel in sorted(found.relative_dates):
        rows.append({"kind": "relative date", "value": rel, "source": None, "grounded": False})
    return rows


def check(raw: str, tool_results: list[dict[str, Any]]) -> GroundingResult:
    try:
        draft = parse_draft(raw)
        if draft is None:
            return GroundingResult(False, ["Blocked: malformed model output"])
        found = extract_facts(draft["reply"])
        for a in draft["actions"]:
            found.order_ids.add(a["order_id"])
            if "amount_eur" in a:
                found.amounts.add(Decimal(str(a["amount_eur"])).quantize(Decimal("0.01")))
        known = tool_facts(tool_results)
        reasons: list[str] = []
        if found.invalid:
            reasons.append("Blocked: unparsable value in draft")
        if found.amounts - known.amounts:
            reasons.append("Blocked: amount not found in tool data")
        if found.dates - known.dates:
            reasons.append("Blocked: date not found in order data")
        if found.order_ids - known.order_ids:
            reasons.append("Blocked: order number not found in tool data")
        if found.tracking_ids - known.tracking_ids:
            reasons.append("Blocked: tracking ID not found in tool data")
        if found.relative_dates:
            reasons.append("Blocked: relative date cannot be verified")
        return GroundingResult(not reasons, reasons, draft, _ledger(found, tool_results))
    except Exception as exc:
        return GroundingResult(False, [f"Blocked: grounding check error ({type(exc).__name__})"])
