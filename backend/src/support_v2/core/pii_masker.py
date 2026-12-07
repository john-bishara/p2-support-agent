"""Mask personal data in a customer message before it reaches the LLM, the logs or the cache.

Wraps v1 `support_agent.pii.mask` (names, e-mails, phone numbers, IBANs). v1 returns only the masked string, so the
spans are recovered by aligning the masked text back onto the original: every placeholder must cover a stretch of the
original that has the placeholder's shape. A span reports only its kind and the original length, never the value.
If the alignment fails, the lengths are reported as -1 (the masked text itself is still v1's output).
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
    masked = mask(text, names)
    kinds = _PLACEHOLDER.findall(masked)
    return MaskResult(text=masked, spans=_spans(text, masked, kinds))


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
