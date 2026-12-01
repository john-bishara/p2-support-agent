"""Grounding check: every amount, date, order number and tracking ID in a draft must appear in that
draft's tool results. FAILS CLOSED: malformed output or any extraction problem blocks the draft."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any

ACTION_TYPES = {"refund_request", "return_label_request"}
FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
# Refund / money-movement wording, matched on FOLDed text. Shared with the policy guard.
MONEY_WORD = re.compile(
    r"erstatt|refund|rueckzahl|zurueckzahl|zurueckueberweis|ueberweisen \w+ zurueck|geld zurueck|money back|"
    r"gutschrift|gutschreib|reimburs|pay (?:you )?back|erhalten [^.]{0,30}zurueck|credit(?!\s*card)|back to your|"
    r"zurueckbuch|rueckbuch|return the money|geld (?:wieder|zurueck)|"
    # Any other money-movement wording (review finding 2: "überweisen", "transfer", "send ... back").
    r"ueberweis|transfer|auszahl|ausbezahl|ausgezahlt|pay(?:ing)? out|payout|wire|send\b[^.]{0,40}\bback|"
    r"back to you|zurueckerhalten|zurueckbekommen|bekommen [^.]{0,30}zurueck|on your account|auf ihr konto|"
    r"your (?:card|bank)|ihre (?:karte|bank)", re.I)
# Field binding (review finding 6): a date next to delivery wording must be a delivery date, etc.
_DATE_ROLES: tuple[tuple[str, re.Pattern[str], tuple[str, ...]], ...] = (
    ("delivery", re.compile(r"zugestellt|zustell\w*|geliefert|lieferung|liefertermin|ankunft|ankomm\w*|kommt\b|"
                            r"eintreff\w*|trifft|delivered|deliver\w*|arriv\w*", re.I),
     ("estimated_delivery", "delivered_at")),
    ("shipping", re.compile(r"versendet|versandt|verschickt|versand\b|shipped|dispatched|ship\b|"
                            r"uebergeben|handed over", re.I), ("shipped_at",)),
    ("order", re.compile(r"bestellt|aufgegeben|ordered|placed|bestelldatum|order date", re.I), ("created_at",)),
)
_ORDER_MONEY_TOOLS = ("get_order", "policy_config")

MONTHS = {
    "januar": 1, "january": 1, "februar": 2, "february": 2, "maerz": 3, "märz": 3, "march": 3,
    "april": 4, "mai": 5, "may": 5, "juni": 6, "june": 6, "juli": 7, "july": 7, "august": 8,
    "september": 9, "oktober": 10, "october": 10, "november": 11, "dezember": 12, "december": 12,
    # abbreviations (review finding 3: "Dec 5, 2026", "am 5. Dez.")
    "jan": 1, "jän": 1, "feb": 2, "mär": 3, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9,
    "sept": 9, "okt": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12,
}
_MONTH_ALT = "(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")(?![a-zäöü])\.?"
_MONTH_KEY = re.compile(r"[a-zäöü]+")
# Bare month names outside a recognised date ("im Dezember") cannot be verified: fail closed. English "may" is
# excluded (modal verb); abbreviations are only read next to a day number.
_MONTH_BARE = re.compile(r"\b(?:januar|january|februar|february|märz|maerz|march|april|mai|juni|june|juli|july|"
                         r"august|september|oktober|october|november|dezember|december)\b", re.I)

_ORDER_HASH = re.compile(r"#\s?(\d{4})\b")
_ORDER_WORD = re.compile(
    r"\b(?:bestellnummer|bestellnr\.?|bestell-nr\.?|bestellung|auftragsnummer|auftragsnr\.?|auftrag|order-nr\.?|"
    r"order)(?:\s*(?:nr\.?|no\.?|number|nummer))?\s*[:#]?\s*#?\s*(\d{4})\b", re.I)
_TRACKING = re.compile(r"\b[A-Z]{2,3}\d{8,14}\b")
_NUM = r"(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
# Currency words/symbols WITHOUT word-boundary dependence ("EUR500", "500EUR", "500,- €"), review finding 1.
_EUR = r"(?:€|(?<![a-z])eur(?:o|os)?(?![a-z]))"
_FOREIGN = r"(?:\$|£|¥|(?<![a-z])(?:usd|chf|gbp|dollars?|franken|pfund|pounds?)(?![a-z]))"
_DASH = r"(?:,-|,–|\.-)?"
_AMOUNT_PRE = re.compile(_EUR + r"\s*" + _NUM + _DASH, re.I)
_AMOUNT_POST = re.compile(_NUM + _DASH + r"\s*" + _EUR, re.I)
_AMOUNT_DASH = re.compile(r"(?<![\d.,])" + _NUM + r"(?:,-|,–)(?![\d-])")  # "500,-" is a euro amount in DE
_FOREIGN_PRE = re.compile(_FOREIGN + r"\s*" + _NUM, re.I)
_FOREIGN_POST = re.compile(_NUM + r"\s*" + _FOREIGN, re.I)
_SKU = re.compile(r"\bBO-[A-Z]{2,6}-\d{3}\b")
_DIGITS = re.compile(r"\d+")
# Percentages are policy claims, not facts: the policy guard blocks every one of them (discounts), so the
# grounding backstop does not count them as stray numbers.
_PERCENT = re.compile(r"\d+(?:[.,]\d+)?\s*(?:%|(?:prozent|percent|per cent)(?![a-z]))", re.I)
_DATE_DMY = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4}|\d{2})\b")
# "26.11." (no year). Day/month ranges are enforced and prices are excluded, so "€24.90." at the end of a
# sentence is an amount, not day 24 / month 90.
_DATE_DM = re.compile(
    r"(?<![\d.,€])(?<!€ )(0?[1-9]|[12]\d|3[01])\.(0?[1-9]|1[0-2])\.(?![\d/])(?!\s?(?:€|eur\b|euro))", re.I)
_DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_YMD_SLASH = re.compile(r"\b(\d{4})/(\d{1,2})/(\d{1,2})\b")
_DATE_D_MONTH = re.compile(
    r"\b(\d{1,2})(?:\.|st|nd|rd|th)?\s+(?:of\s+)?(" + _MONTH_ALT + r")\s+(\d{4})\b", re.I)
_DATE_D_MONTH_NOYEAR = re.compile(
    r"\b(\d{1,2})(?:\.|st|nd|rd|th)?\s+(?:of\s+)?(" + _MONTH_ALT + r")(?!\s+\d{4})", re.I)
_DATE_MONTH_D = re.compile(r"\b(" + _MONTH_ALT + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I)
_DATE_MONTH_D_NOYEAR = re.compile(
    r"\b(" + _MONTH_ALT + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!,?\s+\d{4})(?![.,:/]\d)", re.I)
# "05.12" / "5/12" without a trailing dot or year (review finding 3). Prices and measures are excluded; any
# other d.d pair is read as day.month and an impossible one blocks the draft as unparsable (fail closed).
_DATE_DM_BARE = re.compile(
    r"(?<![\d.,€$/])(?<!€ )(?<!\$ )(\d{1,2})[./](\d{1,2})(?![\d/]|[.,]\d)"
    r"(?!\s?(?:€|eur|euro|%|kg|g\b|l\b|cm|mm|m\b|uhr))", re.I)
# Time periods ("2–4 Werktage", "within 2 business days", "60-day"): each must match a period in tool data.
_PERIOD = re.compile(
    r"\b(?:(\d+)\s*(?:[-–]|bis|to)\s*)?(\d+)[\s-]*(werktag\w*|arbeitstag\w*|business[\s-]days?|"
    r"working[\s-]days?|bank(?:ing)?[\s-]days?|tag(?:e|en)?\b|days?\b|wochen?\b|weeks?\b|monat(?:e|en)?\b|"
    r"months?\b|stunden\b|hours?\b)", re.I)
_PERIOD_UNIT = (("werktag", "workday"), ("arbeitstag", "workday"), ("business", "workday"),
                ("working", "workday"), ("bank", "workday"), ("tag", "day"), ("day", "day"), ("woche", "week"),
                ("week", "week"), ("monat", "month"), ("month", "month"), ("stunde", "hour"), ("hour", "hour"))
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
    skus: set[str] = field(default_factory=set)
    foreign_amounts: set[str] = field(default_factory=set)
    percentages: set[str] = field(default_factory=set)
    # Dates without a year as (month, day): grounded by any tool date with that month and day (no reference year).
    partial_dates: set[tuple[int, int]] = field(default_factory=set)
    periods: set[tuple[int, int, str]] = field(default_factory=set)
    vague_dates: set[str] = field(default_factory=set)
    # Every number that appears anywhere in tool data (backstop evidence for otherwise unrecognised numbers).
    numbers: set[int] = field(default_factory=set)
    # Character spans of every recognised fact; digits outside them are checked by the backstop.
    spans: list[tuple[int, int]] = field(default_factory=list)
    # Position of each date / amount in the text, for field binding (finding 6).
    dated: list[tuple[int, int, date | tuple[int, int]]] = field(default_factory=list)
    amount_at: list[tuple[int, int, Decimal]] = field(default_factory=list)

    def merge(self, other: Facts) -> None:
        for name in ("amounts", "dates", "order_ids", "tracking_ids", "relative_dates", "invalid", "skus",
                     "foreign_amounts", "numbers", "partial_dates", "periods"):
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


def _add_date(facts: Facts, y: int, m: int, d: int, raw: str, at: re.Match[str] | None = None) -> None:
    try:
        value = date(y, m, d)
    except ValueError:
        facts.invalid.add(raw)
        return
    facts.dates.add(value)
    if at is not None:
        facts.dated.append((at.start(), at.end(), value))


def _add_partial(facts: Facts, m: int, d: int, raw: str, at: re.Match[str] | None = None) -> None:
    try:
        date(2000, m, d)  # leap year: 29.02. is valid
    except ValueError:
        facts.invalid.add(raw)
        return
    facts.partial_dates.add((m, d))
    if at is not None:
        facts.dated.append((at.start(), at.end(), (m, d)))


def _month(word: str) -> int:
    key = _MONTH_KEY.search(word.lower())
    return MONTHS[key.group(0)] if key else 0


def _span(f: Facts, m: re.Match[str]) -> None:
    f.spans.append(m.span())


def _covered(f: Facts, m: re.Match[str]) -> bool:
    return any(s <= m.start() and m.end() <= e for s, e in f.spans)


def _period(m: re.Match[str]) -> tuple[int, int, str]:
    unit = next(u for prefix, u in _PERIOD_UNIT if m.group(3).lower().startswith(prefix))
    hi = int(m.group(2))
    return (int(m.group(1)) if m.group(1) else hi, hi, unit)


def extract_facts(text: str) -> Facts:
    f = Facts()
    for rx in (_ORDER_HASH, _ORDER_WORD):
        for m in rx.finditer(text):
            f.order_ids.add(m.group(1))
            _span(f, m)
    for m in _TRACKING.finditer(text):
        f.tracking_ids.add(m.group(0))
        _span(f, m)
    for m in _PERCENT.finditer(text):
        f.percentages.add(m.group(0))
        _span(f, m)
    for m in _SKU.finditer(text):
        f.skus.add(m.group(0))
        _span(f, m)
    for rx in (_FOREIGN_PRE, _FOREIGN_POST):
        for m in rx.finditer(text):
            f.foreign_amounts.add(m.group(0))
            _span(f, m)
    for rx in (_AMOUNT_PRE, _AMOUNT_POST, _AMOUNT_DASH):
        for m in rx.finditer(text):
            _span(f, m)
            try:
                value = parse_number(m.group(1))
            except InvalidOperation:
                f.invalid.add(m.group(0))
                continue
            f.amounts.add(value)
            f.amount_at.append((m.start(), m.end(), value))
    for m in _DATE_DMY.finditer(text):
        _span(f, m)
        year = int(m.group(3))
        _add_date(f, year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1)), m.group(0), m)
    for m in _DATE_YMD_SLASH.finditer(text):
        _span(f, m)
        _add_date(f, int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(0), m)
    for m in _DATE_ISO.finditer(text):
        _span(f, m)
        _add_date(f, int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(0), m)
    for m in _DATE_D_MONTH.finditer(text):
        _span(f, m)
        _add_date(f, int(m.group(3)), _month(m.group(2)), int(m.group(1)), m.group(0), m)
    for m in _DATE_MONTH_D.finditer(text):
        _span(f, m)
        _add_date(f, int(m.group(3)), _month(m.group(1)), int(m.group(2)), m.group(0), m)
    for m in _DATE_D_MONTH_NOYEAR.finditer(text):
        if not _covered(f, m):
            _span(f, m)
            _add_partial(f, _month(m.group(2)), int(m.group(1)), m.group(0), m)
    for m in _DATE_MONTH_D_NOYEAR.finditer(text):
        if not _covered(f, m):
            _span(f, m)
            _add_partial(f, _month(m.group(1)), int(m.group(2)), m.group(0), m)
    for rx in (_DATE_DM, _DATE_DM_BARE):
        for m in rx.finditer(text):
            if not _covered(f, m):
                _span(f, m)
                _add_partial(f, int(m.group(2)), int(m.group(1)), m.group(0), m)
    for m in _MONTH_BARE.finditer(text):
        if not _covered(f, m):
            f.vague_dates.add(m.group(0))
            _span(f, m)
    for m in _PERIOD.finditer(text):
        f.periods.add(_period(m))
        _span(f, m)
    for m in _RELATIVE.finditer(text):
        f.relative_dates.add(m.group(0))
        _span(f, m)
    return f


def unaccounted_numbers(text: str, facts: Facts) -> list[str]:
    """Digit runs that no recognised fact covers (fail-closed backstop for notations the patterns miss)."""
    covered = [False] * len(text)
    for start, end in facts.spans:
        for i in range(start, end):
            covered[i] = True
    return [m.group(0) for m in _DIGITS.finditer(text) if not any(covered[m.start():m.end()])]


_FENCE = re.compile(r"\s*```(?:json)?[ \t]*\n?(.*?)\n?```\s*", re.S | re.I)


def strip_fences(raw: str) -> str:
    """Models often wrap JSON in a ```json fence: unwrap exactly that (nothing else is tolerated)."""
    m = _FENCE.fullmatch(raw or "")
    return m.group(1) if m else raw


def parse_draft(raw: str) -> dict[str, Any] | None:
    """Strict schema: {"reply": non-empty str, "actions": [ {type, order_id, amount_eur?} ]}. Else None."""
    try:
        data = json.loads(strip_fences(raw))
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
        if float(value).is_integer():
            facts.numbers.add(int(value))
        if key.endswith("_days") and float(value).is_integer():
            facts.periods.add((int(value), int(value), "day"))
    elif isinstance(value, str):
        facts.numbers.update(int(d) for d in _DIGITS.findall(value))
        facts.skus.update(_SKU.findall(value))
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
            sub.foreign_amounts.clear()
            sub.vague_dates.clear()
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


def _ledger(found: Facts, tool_results: list[dict[str, Any]], stray_numbers: list[str]
            ) -> list[dict[str, Any]]:
    """Evidence ledger for reviewers: each fact in the draft and the tool result that backs it (or None)."""
    per_tool = [(tr.get("tool", "?"), tool_facts([tr])) for tr in tool_results]
    rows: list[dict[str, Any]] = []
    kinds: list[tuple[str, str, list[Any]]] = [
        ("order number", "order_ids", sorted(found.order_ids)),
        ("tracking ID", "tracking_ids", sorted(found.tracking_ids)),
        ("product number", "skus", sorted(found.skus)),
        ("amount", "amounts", sorted(found.amounts)),
        ("date", "dates", sorted(found.dates)),
    ]
    for label, attr, values in kinds:
        for v in values:
            source = next((tool for tool, f in per_tool if v in getattr(f, attr)), None)
            shown = f"€{v}" if attr == "amounts" else (v.isoformat() if attr == "dates" else f"{v}")
            rows.append({"kind": label, "value": shown, "source": source, "grounded": source is not None})
    for month, day in sorted(found.partial_dates):
        source = next((tool for tool, f in per_tool
                       if (month, day) in f.partial_dates | {(d.month, d.day) for d in f.dates}), None)
        rows.append({"kind": "date", "value": f"--{month:02d}-{day:02d}", "source": source,
                     "grounded": source is not None})
    for period in sorted(found.periods):
        source = next((tool for tool, f in per_tool if period in f.periods), None)
        lo, hi, unit = period
        shown = f"{lo}–{hi} {unit}s" if lo != hi else f"{hi} {unit}s"
        rows.append({"kind": "time period", "value": shown, "source": source, "grounded": source is not None})
    for vague in sorted(found.vague_dates):
        rows.append({"kind": "date", "value": vague, "source": None, "grounded": False})
    for rel in sorted(found.relative_dates):
        rows.append({"kind": "relative date", "value": rel, "source": None, "grounded": False})
    for amt in sorted(found.foreign_amounts):
        rows.append({"kind": "non-EUR amount", "value": amt, "source": None, "grounded": False})
    for n in sorted(set(stray_numbers)):
        source = next((tool for tool, f in per_tool if int(n) in f.numbers), None)
        rows.append({"kind": "number", "value": n, "source": source, "grounded": source is not None})
    return rows


def _field_values(tool_results: list[dict[str, Any]]) -> tuple[dict[str, set[date]], set[Decimal]]:
    """Dates per field name (created_at, shipped_at, estimated_delivery, delivered_at) and the money values that
    may back a refund amount: the order's own _eur fields and the configured policy amounts."""
    dates: dict[str, set[date]] = {}
    money: set[Decimal] = set()

    def walk(value: Any, key: str, tool: str) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k, tool)
        elif isinstance(value, list):
            for v in value:
                walk(v, key, tool)
        elif isinstance(value, str) and (m := _DATE_ISO.fullmatch(value)):
            try:
                dates.setdefault(key, set()).add(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            except ValueError:
                pass
        elif (isinstance(value, int | float) and not isinstance(value, bool) and key.endswith("_eur")
              and tool in _ORDER_MONEY_TOOLS):
            money.add(Decimal(str(value)).quantize(Decimal("0.01")))

    for tr in tool_results:
        walk(tr.get("result"), "result", str(tr.get("tool", "")))
    return dates, money


def _segments(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sentence-like segments. A '.' inside a recognised fact ("27.11.2026", "Nov. 13") is not a boundary."""
    inside = {i for s, e in spans for i in range(s, e)}
    bounds = [0, *(m.end() for m in re.finditer(r"[.!?;](?=\s)|\n", text) if m.start() not in inside), len(text)]
    return list(pairwise(bounds))


def _distance(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(0, b[0] - a[1], a[0] - b[1])


def binding_reasons(reply: str, found: Facts, tool_results: list[dict[str, Any]]) -> list[str]:
    """Review finding 6: a value present SOMEWHERE in tool data is not enough. A date next to delivery wording
    must be the order's estimated or actual delivery date (likewise shipping / order date), and an amount in a
    refund / money-movement sentence must be one of the order's own amounts or a configured policy amount.
    The nearest role keyword within the same sentence decides; no keyword = no binding (any tool date counts)."""
    fields, money = _field_values(tool_results)
    reasons: list[str] = []
    segments = _segments(reply, found.spans)
    for start, end, value in found.dated:
        seg = next(((s, e) for s, e in segments if s <= start < e), (0, len(reply)))
        best: tuple[int, str, tuple[str, ...]] | None = None
        for role, rx, keys in _DATE_ROLES:
            for m in rx.finditer(reply, seg[0], seg[1]):
                d = _distance((start, end), m.span())
                if best is None or d < best[0]:
                    best = (d, role, keys)
        if best is None:
            continue

        def has(pool: set[date], v: date | tuple[int, int] = value) -> bool:
            return v in pool if isinstance(v, date) else v in {(a.month, a.day) for a in pool}

        if not has(set().union(*fields.values())):
            continue  # not in any tool date: already blocked as "date not found"
        if not has(set().union(*(fields.get(k, set()) for k in best[2]))):
            reason = f"Blocked: {best[1]} date does not match order data"
            if reason not in reasons:
                reasons.append(reason)
    for start, _end, amount in found.amount_at:
        seg = next(((s, e) for s, e in segments if s <= start < e), (0, len(reply)))
        if MONEY_WORD.search(reply[seg[0]:seg[1]].translate(FOLD)) and amount not in money:
            reason = "Blocked: refund amount does not match order data"
            if reason not in reasons:
                reasons.append(reason)
    return reasons


def policy_evidence(policy: Any) -> dict[str, Any]:
    """The shop's configured policy values (config/policy.yaml) as a pseudo tool result: a reply may state the
    return window, the refund cap, the free-shipping threshold and the standard shipping fee."""
    return {"tool": "policy_config", "args": {}, "result": {
        "return_window_days": policy.return_window_days, "refund_cap_eur": float(policy.refund_cap_eur),
        "free_shipping_threshold_eur": float(policy.free_shipping_threshold_eur),
        "standard_shipping_eur": float(policy.standard_shipping_eur)}}


def check(raw: str, tool_results: list[dict[str, Any]], policy: Any = None) -> GroundingResult:
    if policy is not None:
        tool_results = [*tool_results, policy_evidence(policy)]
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
        known_md = known.partial_dates | {(d.month, d.day) for d in known.dates}
        if found.dates - known.dates or found.partial_dates - known_md:
            reasons.append("Blocked: date not found in order data")
        if found.vague_dates:
            reasons.append("Blocked: date cannot be verified")
        if found.periods - known.periods:
            reasons.append("Blocked: time period not found in tool data")
        if found.order_ids - known.order_ids:
            reasons.append("Blocked: order number not found in tool data")
        if found.tracking_ids - known.tracking_ids:
            reasons.append("Blocked: tracking ID not found in tool data")
        if found.relative_dates:
            reasons.append("Blocked: relative date cannot be verified")
        if found.foreign_amounts:
            reasons.append("Blocked: amount in a currency other than EUR")
        if found.skus - known.skus:
            reasons.append("Blocked: product number not found in tool data")
        reasons.extend(binding_reasons(draft["reply"], found, tool_results))  # field binding (finding 6)
        stray = unaccounted_numbers(draft["reply"], found)
        if any(int(n) not in known.numbers for n in stray):
            reasons.append("Blocked: number not found in tool data")
        return GroundingResult(not reasons, reasons, draft, _ledger(found, tool_results, stray))
    except Exception as exc:
        return GroundingResult(False, [f"Blocked: grounding check error ({type(exc).__name__})"])
