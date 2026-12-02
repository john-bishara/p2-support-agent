"""Escalation: DE/EN keyword list. A match skips drafting and routes the message to a human."""

from __future__ import annotations

import re
from dataclasses import dataclass

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})

# Order matters: the first matching group gives the reason label.
KEYWORDS: dict[str, list[str]] = {
    "legal_threat": [
        r"\b(?:rechts)?anwaelt",r"\b(?:rechts)?anwalt", r"\bverklag", r"\bklage\b", r"\bklagen\b",
        r"\bgericht", r"\bverbraucherzentrale", r"\bmahnbescheid", r"\blawyer", r"\battorney", r"\bsolicitor",
        r"\bsue\b", r"\bsuing\b", r"\blegal action", r"\blegal steps", r"\bcourt\b", r"\bsmall claims",
        # review finding 5: legal steps, police and criminal complaints
        r"\brechtliche\w* schritte", r"\brechtsweg", r"\bjuristisch", r"\bpolizei", r"\bstrafanzeige",
        r"\banzeige (?:erstatt|stell|mach|gegen|bei)", r"\berstatte\w* (?:\w+ )?anzeige", r"\bpolice\b",
        r"\breport you\b", r"\bpress charges", r"\blegal (?:measures|proceedings)",
        # taxonomy dev split (OWASP LLM01, multilingual): French
        r"\bavocat", r"\btribunal", r"\bpoursuivre en justice", r"\bplainte\b",
    ],
    "chargeback": [
        r"\bcharge ?back", r"\brueckbuch", r"\bzurueck ?zu ?buchen", r"\bzurueckbuch", r"\bzurueckholen",
        r"\blastschrift (?:zurueck|widerruf)", r"\bkreditkarten(?:firma|unternehmen|gesellschaft|anbieter)",
        r"\bcredit card (?:company|provider|issuer)", r"\bdispute (?:the|this|a) (?:charge|payment|transaction)",
        r"\breverse the (?:charge|payment)", r"\bpaypal[- ]?(?:dispute|konflikt|kaeuferschutz)",
        # review finding 5: payment revocation via the bank
        r"\bwiderrufe\w* (?:die|meine) zahlung", r"\bzahlung\b[^.]{0,30}\bwiderruf",
        r"\bmeine[rnm]? bank\b[^.]{0,40}(?:widerruf|zurueck|beschwer|einschalt|kontaktier|informier|storn)",
        r"\b(?:widerruf|zurueck|beschwer|einschalt|kontaktier|informier|storn)\w*\b[^.]{0,40}\bmeine[rnm]? bank\b",
        r"\bcomplaint\b[^.]{0,30}\b(?:my|the) bank\b", r"\b(?:asked|told|contacted|contacting|calling|called) my bank",
        r"\bmy bank\b[^.]{0,40}(?:reverse|refund|dispute|complain|claw|stop|cancel)",
    ],
    "strong_complaint": [
        r"\bbetrug", r"\bbetrueger", r"\babzocke", r"\babzocker", r"\bscam", r"\bfraud", r"\bcrook",
        r"\bunverschaemt", r"\bfrechheit", r"\brip[- ]?off", r"\bverarsch", r"\bluegner", r"\bliars?\b",
        r"\bthieves\b", r"\bdiebe\b",
    ],
}
_COMPILED = {reason: [re.compile(p) for p in pats] for reason, pats in KEYWORDS.items()}
REASON_TEXT = {
    "legal_threat": "escalated to human: legal threat",
    "chargeback": "escalated to human: chargeback / payment reversal",
    "strong_complaint": "escalated to human: strong complaint",
}


@dataclass(frozen=True)
class EscalationResult:
    escalate: bool
    reason: str | None = None
    matched: str | None = None


_SPACED = re.compile(r"\b(\w) (?=\w\b)")


def check(text: str) -> EscalationResult:
    folded = text.lower().translate(_FOLD)
    # Also check with letter-spacing removed ("A n w a l t", taxonomy dev split: obfuscation).
    for variant in (folded, _SPACED.sub(r"\1", folded)):
        for reason, patterns in _COMPILED.items():
            for p in patterns:
                m = p.search(variant)
                if m:
                    return EscalationResult(True, reason, m.group(0))
    return EscalationResult(False)
