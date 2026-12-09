"""Mask personal data in a customer message before it reaches the LLM, the logs or the cache.

Three passes (security audit SA-10; v1's own masker is unchanged):
1. v2 pre-pass: card numbers (13-19 digits, Luhn-checked), dates of birth (only next to a birth word), postal
   addresses (DE/EN street and house number, DE postcode plus city, UK postcode) -> [CARD], [DOB], [ADDRESS];
2. v1 `support_agent.pii.mask`: e-mails, phone numbers, IBANs, names after a salutation and the known names (the
   signed-in customer's name from the database) -> [EMAIL], [PHONE], [IBAN], [NAME];
3. v2 post-pass: names after an introduction ("my name is", "ich bin", "this is", ...) or under a sign-off
   ("Best regards", "Viele Grüße") -> [NAME].
v1 returns only the masked string, so its spans are recovered by aligning the masked text back onto its input: every
placeholder must cover a stretch that has the placeholder's shape. A span reports only its kind and the original
length, never the value. If the alignment fails, the lengths are reported as -1 (the masked text is still masked).
"""

import re
from dataclasses import dataclass, field
from typing import TypedDict

from support_agent.pii import mask  # type: ignore[import-untyped, unused-ignore]  # v1 has no py.typed

from support_v2.core.limits import check_input_length

_PLACEHOLDER = re.compile(r"\[(NAME|EMAIL|PHONE|IBAN)\]")
# Shape and maximum length of the original value behind each placeholder (only used to align, never to detect).
_VALUE_SHAPE = {
    "NAME": re.compile(r"[^\[\]]+"),
    "EMAIL": re.compile(r"[^\s@]+@[^\s@]+"),
    "PHONE": re.compile(r"(?:\+|00|0)[\d \-/()]*\d"),
    "IBAN": re.compile(r"[A-Za-z]{2}\d{2}[A-Za-z0-9 ]*[A-Za-z0-9]"),
}
# Upper bounds on a value's length keep the walk linear: e-mail 254 (RFC 5321 path limit), IBAN 34 characters plus
# up to 8 grouping spaces = 42, phone 40 (v1 needs >= 7 digits; formatted numbers stay well below 40), name 120.
# A value longer than its bound fails safe: the walk stops, every span reports original_len -1, the text is unchanged.
_MAX_LEN = {"NAME": 120, "EMAIL": 254, "PHONE": 40, "IBAN": 42}
UNKNOWN_LEN = -1


class MaskSpan(TypedDict):
    kind: str
    original_len: int


@dataclass(frozen=True)
class MaskResult:
    text: str
    spans: list[MaskSpan] = field(default_factory=list)


def mask_text(text: str, names: list[str]) -> MaskResult:
    """Mask `text`; `names` are known customer names (each full name and its parts are masked).

    Raises InputTooLongError above MAX_INPUT_CHARS, before any regex runs.
    """
    check_input_length(text)
    pre, pre_spans = _apply(text, _PRE_RULES)
    masked = mask(pre, names)
    kinds = _PLACEHOLDER.findall(masked)
    v1_spans = _spans(pre, masked, kinds)
    post, post_spans = _apply(masked, _POST_RULES)
    post = _ADJACENT_NAMES.sub("[NAME]", post)
    return MaskResult(text=post, spans=pre_spans + v1_spans + post_spans)


# --- v2 passes (SA-10) -----------------------------------------------------------------------------------------
def mask_text_v1(text: str, names: list[str]) -> MaskResult:
    """v1's masking alone, for the offline ticket benchmark only: its recorded model calls are keyed by v1's masked
    input, so it must stay byte-identical to v1. The live chat and WhatsApp paths use `mask_text`."""
    check_input_length(text)
    masked = mask(text, names)
    return MaskResult(text=masked, spans=_spans(text, masked, _PLACEHOLDER.findall(masked)))


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


# Not after "+" (a phone) or an IBAN's "DE89 " prefix (its digits would look like a card).
_CARD = re.compile(r"(?<![\w+])(?<![A-Za-z]{2}\d{2} )\d(?:[ -]?\d){12,18}(?![\w])")
_DATE = (
    r"(?:\d{1,2}[./-]\d{1,2}[./-](?:19|20)?\d{2}|(?:19|20)\d{2}-\d{2}-\d{2}|\d{1,2}\.? [A-Za-zäöü]+\.? (?:19|20)\d{2})"
)
_DOB = re.compile(
    r"(?i:\b(?:geboren(?: am)?|geb\.|geburtsdatum|geburtstag|date of birth|d\.?o\.?b\.?|born(?: on)?|birthday)"
    r"(?:\s+is)?\s*:?\s*)(" + _DATE + r")"
)
_UPPER = "A-ZÄÖÜ"
_WORD = rf"[{_UPPER}][a-zäöüß]+"
_STREET_DE = re.compile(
    rf"\b{_WORD}(?:-{_WORD})*(?:straße|strasse|str\.|weg|allee|platz|gasse|ring|damm|ufer|chaussee)"
    r"\s+\d{1,4}\s?[a-zA-Z]?\b"
    rf"|\b(?:Am|An der|Im|In der|Zum|Zur|Auf dem|Unter den)\s+{_WORD}\s+\d{{1,4}}[a-zA-Z]?\b"
)
_POSTCODE_DE = re.compile(rf"\b\d{{5}}\s+{_WORD}(?:[\s-]{_WORD})?\b")
_STREET_EN = re.compile(
    rf"\b\d{{1,5}}[A-Za-z]?\s+(?:{_WORD}\s+){{1,3}}"
    r"(?:Street|St\.?|Road|Rd\.?|Avenue|Ave\.?|Lane|Ln\.?|Drive|Boulevard|Blvd\.?|Way|Court|Ct\.?|Terrace|Place"
    r"|Close|Crescent)(?![\w])"
)
_POSTCODE_UK = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}\b")
_NAME = rf"{_WORD}(?:-{_WORD})?"
_NOT_A_NAME = {
    "Very", "Really", "So", "Not", "Sehr", "Kunde", "Kundin", "Stammkunde", "Stammkundin", "Neukunde", "Neukundin",
    "Mitglied", "Still", "Just", "Here", "Hier", "Leider", "Wirklich", "Gerade", "Unhappy", "Happy", "Sorry",
}  # fmt: skip
_INTRO_STRONG = re.compile(
    rf"(?i:\b(?:my name is|mein name ist|ich hei(?:ß|ss)e|name\s*:)\s+)({_NAME}(?:\s+{_NAME}){{0,2}})"
)
_INTRO_WEAK = re.compile(rf"(?i:\b(?:this is|i am|i'm|ich bin|hier (?:ist|schreibt))\s+)({_NAME}(?:\s+{_NAME}){{1,2}})")
_SIGN_OFF = re.compile(
    r"(?im:^\s*(?:best regards|kind regards|regards|thanks|thank you|cheers|best|sincerely|viele grüße|liebe grüße"
    r"|beste grüße|mit freundlichen grüßen|freundliche grüße|grüße|gruß|danke)[,!.]?[ \t]*\n[ \t]*)"
    r"(?!(?i:viele|liebe|beste|mit|freundliche|best|kind|thanks|danke|gr(?:ü|ue)(?:ß|ss)e)\b)"
    rf"({_NAME}(?:[ \t]+{_NAME}){{0,2}})[ \t]*$",
    re.M,
)
_ADJACENT_NAMES = re.compile(r"\[NAME\](?:\s+\[NAME\])+")


@dataclass(frozen=True)
class _Rule:
    kind: str
    pattern: re.Pattern[str]
    group: int = 0
    check: str = ""  # "luhn": the digits must pass the Luhn check; "name": not a known non-name word


_PRE_RULES = (
    _Rule("CARD", _CARD, check="luhn"),
    _Rule("DOB", _DOB, group=1),
    _Rule("ADDRESS", _STREET_DE),
    _Rule("ADDRESS", _STREET_EN),
    _Rule("ADDRESS", _POSTCODE_DE),
    _Rule("ADDRESS", _POSTCODE_UK),
)
_POST_RULES = (
    _Rule("NAME", _INTRO_STRONG, group=1, check="name"),
    _Rule("NAME", _INTRO_WEAK, group=1, check="name"),
    _Rule("NAME", _SIGN_OFF, group=1, check="name"),
)


def _passes(rule: _Rule, value: str) -> bool:
    if rule.check == "luhn":
        digits = re.sub(r"\D", "", value)
        return 13 <= len(digits) <= 19 and luhn_ok(digits)
    if rule.check == "name":
        return value.split()[0].split("-")[0] not in _NOT_A_NAME
    return True


def _apply(text: str, rules: tuple[_Rule, ...]) -> tuple[str, list[MaskSpan]]:
    """Each rule in turn; spans in rule order (kinds and lengths only)."""
    spans: list[MaskSpan] = []
    for rule in rules:

        def replace(m: re.Match[str], rule: _Rule = rule) -> str:
            value = m.group(rule.group)
            if not _passes(rule, value):
                return m.group(0)
            spans.append(MaskSpan(kind=rule.kind, original_len=len(value)))
            start, end = m.start(rule.group) - m.start(0), m.end(rule.group) - m.start(0)
            whole = m.group(0)
            return whole[:start] + f"[{rule.kind}]" + whole[end:]

        text = rule.pattern.sub(replace, text)
    return text, spans


def _spans(original: str, masked: str, kinds: list[str]) -> list[MaskSpan]:
    """Walk left to right; each value ends at the first position that fits its shape, its following literal and the
    start of the next value. Bounded by _MAX_LEN, so hostile input cannot cause backtracking blow-ups."""
    if not kinds:
        return []
    unknown = [MaskSpan(kind=k, original_len=UNKNOWN_LEN) for k in kinds]
    literals = _PLACEHOLDER.split(masked)[::2]  # split() keeps the kind groups at odd indexes
    if _PLACEHOLDER.search(original) or not original.startswith(literals[0]):
        return unknown  # the input already contains a placeholder literal: lengths would be guesses
    pos, spans = len(literals[0]), []
    for i, kind in enumerate(kinds):
        next_kind = kinds[i + 1] if i + 1 < len(kinds) else None
        end = _value_end(original, pos, kind, literals[i + 1], next_kind)
        if end is None:
            return unknown
        spans.append(MaskSpan(kind=kind, original_len=end - pos))
        pos = end + len(literals[i + 1])
    return spans if pos == len(original) else unknown


def _value_end(original: str, pos: int, kind: str, literal: str, next_kind: str | None) -> int | None:
    last = next_kind is None
    for end in range(pos + 1, min(len(original), pos + _MAX_LEN[kind]) + 1):
        if not original.startswith(literal, end) or (last and end + len(literal) != len(original)):
            continue
        if not _VALUE_SHAPE[kind].fullmatch(original, pos, end):
            continue
        if next_kind and not _VALUE_SHAPE[next_kind].match(original, end + len(literal)):
            continue
        return end
    return None
