"""Mask personal data before any LLM request: names, emails, phone numbers, IBANs."""

from __future__ import annotations

import re
from collections.abc import Iterable

# Generic IBAN shape (any country, any case); _iban_like() then requires 15-34 characters, which keeps
# 12-character tracking IDs such as BL4410430017 intact.
_IBAN = re.compile(r"\b[A-Za-z]{2}\d{2}(?:[ ]?[A-Za-z0-9]{2,4}){3,8}\b")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
_PHONE = re.compile(r"(?<![\w#.,/€-])(?:\+|00|0)\d[\d \-/()]{5,}\d(?![\d,]\d|\w)")
_SALUTATION = re.compile(
    r"\b((?:Herrn?|Frau|Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Prof\.?)(?:\s+(?:Dr\.?|Prof\.?))*)\s+[A-ZÄÖÜ][a-zäöüß\-]+")


def _iban_like(match: re.Match[str]) -> str:
    compact = match.group(0).replace(" ", "")
    return "[IBAN]" if 15 <= len(compact) <= 34 else match.group(0)


def _phone_like(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return "[PHONE]" if len(digits) >= 7 else match.group(0)


def mask(text: str, names: Iterable[str] = ()) -> str:
    out = _IBAN.sub(_iban_like, text)
    out = _EMAIL.sub("[EMAIL]", out)
    out = _PHONE.sub(_phone_like, out)
    out = _SALUTATION.sub(lambda m: f"{m.group(1)} [NAME]", out)
    parts: set[str] = set()
    for name in names:
        name = name.strip()
        if not name:
            continue
        parts.add(name)
        parts.update(p for p in re.split(r"[\s\-]+", name) if len(p) > 2 and p[0].isupper())
    parts -= {"Outdoor", "Verein", "GmbH", "Beispiel"}
    # Longest first so a full name becomes one [NAME] token.
    for part in sorted(parts, key=len, reverse=True):
        out = re.sub(r"(?<![\w\[])" + re.escape(part) + r"(?![\w\]])", "[NAME]", out)
    out = re.sub(r"\[NAME\](?:\s+\[NAME\])+", "[NAME]", out)
    return out


def mask_customer(order: dict[str, object] | None) -> dict[str, object] | None:
    """Replace an order's customer block with placeholders (orders reach the LLM only through this)."""
    if order is None:
        return None
    masked = dict(order)
    if "customer" in masked:
        masked["customer"] = {"name": "[NAME]", "email": "[EMAIL]", "phone": "[PHONE]"}
    return masked
