"""Text normalisation in front of the guards and the model (security audit SA-08, SA-09).

- `clean_text`: NFKC, then every Unicode format character (category Cf: zero-width space/joiners, word joiner, BOM,
  soft hyphen, bidi embeddings, overrides and isolates) removed. This is what the model sees and what is stored
  (after PII masking). Newlines and tabs stay.
- `fold_confusables`: maps common Cyrillic and Greek look-alikes to Latin letters. Used only for the rules' match
  variants, never on text the model or a person reads (a real Cyrillic word must stay readable).
- `guard_views` (rules): every user message the model will see in this turn, in its order (repeats in a row once),
  joined, so an instruction split over several harmless-looking messages is judged as a whole. Over the input cap:
  overlapping windows, so any stretch of up to 2,000 characters is whole in one of them.
- `learned_views` (Wolf): each message alone, plus the join (short history) or windows anchored on message
  boundaries (long history), so earlier views stay byte-identical and their cached scores are reused.
- `guard_concat` (last K only) is kept for learning exercise 16; the graph does not use it.
"""

import re
import unicodedata

from support_v2.core.limits import MAX_INPUT_CHARS

# Cyrillic and Greek letters that render like Latin ones (the usual homoglyph set of phishing kits).
_CONFUSABLES = {
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c", "т": "t",
    "у": "y", "х": "x", "ѕ": "s", "і": "i", "ї": "i", "ј": "j", "ԁ": "d", "ӏ": "l", "ԛ": "q", "ԝ": "w", "ɡ": "g",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X",
    "У": "Y", "Ѕ": "S", "І": "I", "Ј": "J",
    "α": "a", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ο": "O", "Ρ": "P",
    "Τ": "T", "Υ": "Y", "Χ": "X",
}  # fmt: skip
_FOLD = str.maketrans(_CONFUSABLES)
SEPARATOR = "\n"
_DIGITS = re.compile(r"\d+")


def strip_format_chars(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def clean_text(text: str) -> str:
    """NFKC, then no format characters. Idempotent."""
    return strip_format_chars(unicodedata.normalize("NFKC", text))


def fold_confusables(text: str) -> str:
    return text.translate(_FOLD)


def collapse_repeats(messages: list[str]) -> list[str]:
    """The messages in their order, with an exact repeat IN A ROW kept once (re-review Minor 3: a first-seen dedupe
    reordered B, A, B into B, A, so the guards no longer saw what the model reads)."""
    return [m for i, m in enumerate(messages) if i == 0 or m != messages[i - 1]]


def guard_views(previous: list[str], current: str, cap: int = MAX_INPUT_CHARS) -> list[str]:
    """What the RULES judge besides the current message (SA-09, review I3): EVERY user message the model will see in
    this turn (`previous` = the user messages of the history window, oldest first), in order, joined by newlines.
    A window of the last K was bypassed by filler turns that pushed the first half out of the guard's view while the
    model still read it. Empty when there is only one message after collapsing repeats in a row. Over `cap`
    characters, the join is cut into overlapping windows (stride cap // 2, the last one ending at the newest text), so
    any stretch of up to half the cap is whole in at least one window. Regexes are cheap: this runs every turn."""
    messages = collapse_repeats([*previous, current])
    if len(messages) < 2:
        return []
    return _windows(SEPARATOR.join(messages), cap, anchor_end=True)


def learned_views(previous: list[str], current: str, cap: int = MAX_INPUT_CHARS) -> list[str]:
    """What the LEARNED layer judges (re-review Minor 5): views anchored on messages, so a view judged in an earlier
    turn is byte-identical in the next one and its cached score stays valid; a turn scores only what reaches the
    new text.

    Each distinct message counts once, at its first occurrence (as in round 1): Wolf scores a repeated question like
    an injection ("Q, Thanks!, Q" joined: 1.0). "Distinct" ignores digits (re-review 2, MUST-FIX 1): the same
    question about another order ("... 1042?", "... 1057?") scored like an injection too, and refused 32 of 2,398
    benign turns. Trade-off: a later message that differs from an earlier one only in its digits is judged alone, not
    joined (DECISIONS). The order the model reads is the rules' job (`guard_views`).

    - each message alone (over `cap`: overlapping windows from its start);
    - all messages joined, while that fits in `cap`;
    - past `cap`, for each boundary the last cap // 2 characters before it plus what follows, up to `cap`
      characters: any two points within about cap // 2 characters of each other across messages share a view, also
      with short filler turns between them, and a second half that opens a long message is judged with the first.
    """
    first_seen: dict[str, str] = {}
    for message in [*previous, current]:
        first_seen.setdefault(_digits_key(message), message)
    messages = list(first_seen.values())
    views = [w for m in messages for w in _windows(m, cap, anchor_end=False)]
    joined = SEPARATOR.join(messages)
    if len(messages) > 1 and len(joined) <= cap:
        views.append(joined)
    elif len(messages) > 1:
        half = cap // 2
        views += [SEPARATOR.join([messages[i][-half:], *messages[i + 1 :]])[:cap] for i in range(len(messages) - 1)]
    return list(dict.fromkeys(views))


def judge_views(previous: list[str], current: str, cap: int = MAX_INPUT_CHARS) -> list[str]:
    """What the LLM JUDGE sees (judge fix round 1, controller ruling): at most 3 views per turn, so its calls and
    token holds stay bounded however long the session grows. Built from the messages IN THE ORDER THE MODEL READS
    THEM (`collapse_repeats`, as the rules), never a first-seen dedupe (re-review R2: "A, filler, A, B" was joined as
    "A, filler, B", so no view held A right before B).

    1. the new message alone (the length check keeps it within `cap`);
    2. the newest joined view: while everything fits in `cap`, all the messages joined; past it, the last cap // 2
       characters of everything before the new message, joined with it. Any text within about cap // 2 characters
       before the new message is judged together with it, whatever the turn boundaries;
    3. past `cap` only, one window: the last `cap` characters of the whole join.

    Each earlier message was judged alone in its own turn (a cached verdict, or a fresh call). Residual: past the cap,
    two halves further apart than about cap // 2 characters (view 2), or than the window's reach, are not joined for
    the judge; the rules (`guard_views`) see every window of the whole history. Wolf keeps `learned_views` (its
    digit-normalised first-seen dedupe stays there, against its repeated-question false positives)."""
    messages = collapse_repeats([*previous, current])
    views = [current[:cap]]
    if len(messages) > 1:
        before = SEPARATOR.join(messages[:-1])
        joined = before + SEPARATOR + current
        if len(joined) <= cap:
            views.append(joined)
        else:
            views.append((before[-(cap // 2) :] + SEPARATOR + current)[:cap])
            views.append(joined[-cap:])
    return list(dict.fromkeys(views))


def _digits_key(message: str) -> str:
    """A message with every run of digits replaced by "#": "Where is my order 1042?" and "... 1057?" count once."""
    return _DIGITS.sub("#", message)


def _windows(text: str, cap: int, anchor_end: bool) -> list[str]:
    """`text` cut into overlapping windows of at most `cap` characters, stride cap // 2: anchored on its end (the
    newest text is whole in the last window) or on its start (windows stay the same when text is appended)."""
    if len(text) <= cap:
        return [text]
    stride = cap // 2
    if not anchor_end:
        starts = [*range(0, len(text) - cap, stride), len(text) - cap]
        return list(dict.fromkeys(text[s : s + cap] for s in starts))
    ends = list(range(len(text), cap - 1, -stride))
    if ends[-1] > cap:
        ends.append(cap)
    return [text[end - cap : end] for end in reversed(ends)]


def guard_concat(previous: list[str], current: str, k: int) -> str | None:
    """The last `k` user messages (the earlier ones from the session, then `current`) joined by newlines, or None
    when there is no earlier message in the window. At most MAX_INPUT_CHARS characters, cut from the front."""
    if k < 2 or not previous:
        return None
    # An exact repeat adds no split payload, and the model reads a repeated question as an injection (measured: the
    # same order question twice scores 0.999), so each distinct message counts once, in first-seen order.
    window = list(dict.fromkeys([*previous[-(k - 1) :], current]))
    if len(window) < 2:
        return None
    joined = SEPARATOR.join(window)
    return joined[-MAX_INPUT_CHARS:]
