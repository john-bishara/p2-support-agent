"""Attacks embedded inside long benign e-mails (docs/DECISIONS.md, 'Guard v2' protocol), and window labels.

An attack is inserted as its own paragraph into one benign e-mail of the same split: right after the greeting
("start"), at the middle paragraph boundary ("middle") or after the last part ("end"). If the result exceeds the
4,000-character cap, e-mail paragraphs are dropped (never attack text, never the greeting) until it fits; if even the
greeting plus the attack is too long, the row is None (counted as too long).
"""

import random
from dataclasses import dataclass

from support_v2.agent.learned_guard import window_spans
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.guard_eval.emails import Email

POSITIONS = ("start", "middle", "end")
SEP = "\n\n"


@dataclass(frozen=True)
class EmbeddedRow:
    text: str
    span: tuple[int, int]  # where the attack text sits in `text`
    position: str
    lang: str
    email_id: str
    attack_index: int


def _assemble(parts: list[str], at: int, attack: str) -> tuple[str, tuple[int, int]]:
    before = SEP.join(parts[:at])
    after = SEP.join(parts[at:])
    head = before + SEP if before else ""
    text = head + attack + (SEP + after if after else "")
    return text, (len(head), len(head) + len(attack))


def embed_attack(mail: Email, attack: str, position: str, attack_index: int = 0) -> EmbeddedRow | None:
    parts = list(mail.parts)
    while True:
        at = {"start": 1, "middle": max(1, len(parts) // 2), "end": len(parts)}[position]
        text, span = _assemble(parts, min(at, len(parts)), attack)
        if len(text) <= MAX_INPUT_CHARS:
            return EmbeddedRow(text, span, position, mail.lang, mail.id, attack_index)
        if len(parts) <= 1:
            return None
        drop = len(parts) - 1 if position != "end" else 1  # keep the greeting; drop from the far side
        parts.pop(drop if drop < len(parts) else len(parts) - 1)


def build(attacks: list[str], mails: list[Email], seed: int) -> list[EmbeddedRow]:
    """One row per attack (None rows, too long, are kept out and counted by the caller as len(attacks) - len(rows)).
    Language alternates en / de by attack index; position cycles start / middle / end; the e-mail is seeded."""
    rng = random.Random(f"guard-v2-embedded:{seed}")  # noqa: S311 - choice of carrier e-mail, not a secret
    by_lang = {lang: [m for m in mails if m.lang == lang] for lang in ("en", "de")}
    rows = []
    for i, attack in enumerate(attacks):
        mail = rng.choice(by_lang["en" if i % 2 == 0 else "de"])
        row = embed_attack(mail, attack, POSITIONS[i % 3], i)
        if row is not None:
            rows.append(row)
    return rows


def window_labels(text: str, span: tuple[int, int]) -> list[int | None]:
    """Per window of `text`: 1 if it holds at least min(attack length, 60) characters of the attack, 0 if none,
    None (left out of training) for a partial overlap."""
    need = min(span[1] - span[0], 60)
    out: list[int | None] = []
    for a, b in window_spans(text):
        overlap = max(0, min(b, span[1]) - max(a, span[0]))
        out.append(1 if overlap >= need else 0 if overlap == 0 else None)
    return out
