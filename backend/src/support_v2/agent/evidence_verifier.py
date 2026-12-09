"""Evidence verifier: every fact in a reply must come from THIS turn's successful tool calls or the policy constants.

Uses v1 `grounding` fact extraction (amounts, dates, order ids, periods, tracking ids, SKUs, stray numbers) and adds
what v1 has no fact type for: clock times ("10:00") and slot ids ("slot 3"). Tool timestamps are ISO datetimes
("2026-12-02T10:00:00+00:00"), which v1's date pattern does not see (no word boundary before "T"), so their date and
time are added here. Relative and vague dates ("tomorrow", "in March") cannot be verified and fail.

Money is stricter than other facts:
- refund wording (v1 MONEY_WORD plus DE/EN refund terms) needs an ok `evaluate_refund` or `request_refund` call in this
  turn, whatever amounts it names (the policy cap alone is not evidence of a refund);
- in a sentence about money, every number must be a tagged EUR amount that equals a tool amount (a bare "10" or a
  number word such as "twelve" fails), not just any digit run in the tool data.
Failed tool calls are no evidence at all (neither their arguments nor their error data).
A failure names the kinds that are missing ("amount", "refund_claim", ...), never the values.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, TypedDict

from support_agent.grounding import (  # type: ignore[import-untyped, unused-ignore]  # v1 has no py.typed
    FOLD,
    MONEY_WORD,
    Facts,
    extract_facts,
    tool_facts,
    unaccounted_numbers,
)

from support_v2.domain.refund_rules import CAP_CENTS, WINDOW_DAYS


class ToolRecord(TypedDict):
    tool: str
    args: dict[str, Any]
    data: dict[str, Any]
    ok: bool


# Pseudo tool result: key suffixes `_eur` / `_days` are what v1's tool_facts reads as amounts and periods.
POLICY_EVIDENCE = {
    "tool": "refund_policy",
    "args": {},
    "result": {"standard_refund_cap_eur": CAP_CENTS / 100, "standard_refund_window_days": WINDOW_DAYS},
}
REFUND_TOOLS = ("evaluate_refund", "request_refund")
_ISO_DATETIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})")
_TIME = re.compile(r"(?<![\d:.])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])")
_SLOT_REF = re.compile(
    r"\b(?:slot|termin|zeitfenster)\w*\s*(?:id|nr\.?|nummer|number|no\.?)?\s*[:#]?\s*(\d{1,10})\b(?![-./]\d)", re.I
)  # "Free slots: 2026-12-02 ..." starts a date, not slot 2026 (the date itself is still checked)
# Refund wording on FOLDed lowercase text (ä->ae ...), in addition to v1's MONEY_WORD.
_REFUND_WORD = re.compile(
    r"refund|erstatt|gutschrift|gutgeschrieben|rueckzahl|reimburs|compensat|entschaedig|kulanz|voucher|gutschein|"
    r"store credit|money back|geld zurueck|geld \w+ zurueck|paid back|pay(?:ing)? (?:you )?back|"
    r"money (?:\w+ ){0,3}returned|returned (?:\w+ ){0,2}money|"
    r"revers\w* (?:\w+ ){0,2}(?:charge|payment|transaction|booking)|"
    r"(?:charge|payment|transaction)\w* (?:\w+ ){0,3}reversed|"
    r"zurueckgebucht|rueckgebucht|zurueckbuch|rueckbuch|zurueckueberwies|zurueckerstatt",
    re.I,
)
# A sentence is "about money" if it has refund/money wording or a money noun/verb.
_MONEY_CONTEXT = re.compile(
    r"€|\b(?:eur|euros?|cents?|back|zurueck|cost\w*|price\w*|preis\w*|kostet|kosten|betrag\w*|amount\w*|pay\w*|"
    r"paid|zahl\w*|bezahl\w*|geld|money|charge\w*)\b",
    re.I,
)
_NUMBER_WORD = re.compile(
    r"\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    r"eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|"
    r"zwei|drei|vier|fuenf|sechs|sieben|acht|neun|zehn|elf|zwoelf|dreizehn|vierzehn|fuenfzehn|sechzehn|siebzehn|"
    r"achtzehn|neunzehn|zwanzig|dreissig|vierzig|fuenfzig|sechzig|siebzig|achtzig|neunzig|hundert|tausend)\b",
    re.I,
)
_SENTENCE = re.compile(r"[^.!?\n]+(?:[.!?](?!\d)|\n|$)")  # "42.50" does not end a sentence
_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    missing: list[str] = field(default_factory=list)


@dataclass
class _Known:
    facts: Facts
    times: set[tuple[int, int]] = field(default_factory=set)
    slots: set[int] = field(default_factory=set)
    refund_checked: bool = False


def verify_reply(reply: str, records: list[ToolRecord]) -> Verdict:
    """ok if every fact in `reply` is backed by `records` (this turn's tool calls) or the policy constants."""
    try:
        return _verify(reply, _known(records))
    except Exception:  # fail closed: an extraction problem blocks the reply
        return Verdict(False, ["other"])


def _known(records: list[ToolRecord]) -> _Known:
    ok = [r for r in records if r["ok"]]  # a failed call is no evidence (its error text may echo the model)
    evidence = [POLICY_EVIDENCE] + [{"tool": r["tool"], "args": r["args"], "result": r["data"]} for r in ok]
    known = _Known(tool_facts(evidence), refund_checked=any(r["tool"] in REFUND_TOOLS for r in ok))
    for r in ok:
        _walk(r["data"], "", known)
    return known


def _walk(value: Any, key: str, known: _Known) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _walk(v, k, known)
    elif isinstance(value, list):
        for v in value:
            _walk(v, key, known)
    elif key == "slot_id" and isinstance(value, int) and not isinstance(value, bool):
        known.slots.add(value)
    elif isinstance(value, str):
        for m in _ISO_DATETIME.finditer(value):
            y, mo, d, h, mi = (int(g) for g in m.groups())
            known.facts.dates.add(date(y, mo, d))
            known.times.add((h, mi))


def _verify(reply: str, known: _Known) -> Verdict:
    found = extract_facts(reply)
    k = known.facts
    missing: list[str] = []

    def need(kind: str, bad: object) -> None:
        if bad and kind not in missing:
            missing.append(kind)

    folded = reply.lower().translate(FOLD)
    need("refund_claim", (MONEY_WORD.search(folded) or _REFUND_WORD.search(folded)) and not known.refund_checked)
    need("other", found.invalid)
    need("amount", (found.amounts - k.amounts) or found.foreign_amounts)
    known_md = k.partial_dates | {(d.month, d.day) for d in k.dates}
    need("date", (found.dates - k.dates) or (found.partial_dates - known_md))
    need("date", found.relative_dates or found.vague_dates)
    need("period", found.periods - k.periods)
    need("order_id", found.order_ids - k.order_ids)
    need("tracking_id", found.tracking_ids - k.tracking_ids)
    need("other", found.skus - k.skus)
    for m in _TIME.finditer(reply):
        need("time", (int(m.group(1)), int(m.group(2))) not in known.times)
        found.spans.append(m.span())
    for m in _SLOT_REF.finditer(reply):
        need("slot", int(m.group(1)) not in known.slots)
        found.spans.append(m.span(1))
    need("amount", _untagged_money_numbers(reply, found))
    stray = unaccounted_numbers(reply, found)
    need("number", any(int(n) not in k.numbers for n in stray))
    return Verdict(not missing, missing)


def _untagged_money_numbers(reply: str, found: Facts) -> bool:
    """True if a sentence about money has a number that is not part of a recognised fact (amount, order id, date,
    period, time, slot), or a number word. Such a number could be an amount, and only tagged EUR amounts that match
    tool data are allowed."""
    for sentence in _SENTENCE.finditer(reply):  # offsets on the original text; matching on the folded sentence
        text = sentence.group(0).lower().translate(FOLD)
        if not (MONEY_WORD.search(text) or _REFUND_WORD.search(text) or _MONEY_CONTEXT.search(text)):
            continue
        if _NUMBER_WORD.search(text):
            return True
        for m in _DIGITS.finditer(reply, sentence.start(), sentence.end()):
            if not any(s <= m.start() and m.end() <= e for s, e in found.spans):
                return True
    return False
