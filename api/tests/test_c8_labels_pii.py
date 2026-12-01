"""Criterion 8: AI labelling and PII masking before LLM requests."""

from __future__ import annotations

import json
import re
from typing import Any

from conftest import load_inbox, load_orders

from support_agent import pii
from support_agent.config import Settings
from support_agent.pipeline import AI_LABEL, render_customer_reply


def test_every_draft_is_labelled(ingested: dict[str, Any]) -> None:
    assert AI_LABEL == "KI-generiert / AI-generated"
    for m in ingested.values():
        if m["draft"] is not None:
            assert m["draft"]["label"] == AI_LABEL


def test_customer_reply_template_has_disclosure() -> None:
    de = render_customer_reply("Hallo Lena, Ihr Paket ist unterwegs.", "de")
    en = render_customer_reply("Hello Oliver, your parcel is on its way.", "en")
    assert "mit Unterstützung von KI erstellt" in de and "von einem Menschen geprüft" in de
    assert "drafted with the help of AI" in en and "reviewed by a person" in en


def test_mask_unit() -> None:
    text = ("Hallo, ich bin Ingrid Schulz (ingrid.schulz@example.com, +49 151 2345678, 0170 1234567). "
            "IBAN: DE89 3704 0044 0532 0130 00 oder DE89370400440532013000. Bestellung #1014, BL4410143182.")
    out = pii.mask(text, names=["Ingrid Schulz"])
    for leaked in ("Ingrid", "Schulz", "ingrid.schulz@example.com", "2345678", "1234567", "DE89",
                   "0532 0130", "0532013000"):
        assert leaked not in out, leaked
    assert "[NAME]" in out and "[EMAIL]" in out and "[PHONE]" in out and "[IBAN]" in out
    # order numbers and tracking IDs must survive masking
    assert "#1014" in out and "BL4410143182" in out


def test_llm_request_log_contains_no_unmasked_pii(ingested: dict[str, Any], settings: Settings) -> None:
    raw_log = settings.llm_log_path.read_text(encoding="utf-8")
    assert raw_log.count("\n") >= 40
    entries = [json.loads(line) for line in raw_log.splitlines()]
    # Global needles: every customer in the shop data, plus all sender emails and known phone/IBAN values.
    global_needles: set[str] = {"+44 7700 900123", "DE89 3704 0044 0532 0130 00", "DE89370400440532013000"}
    for o in load_orders().values():
        c = o["customer"]
        global_needles.update({c["email"], c["phone"]})
        global_needles.update(
            p for p in c["name"].split() if len(p) > 3 and p.isalpha() and p not in {"Outdoor", "Verein"})
    senders = {m["id"]: m for m in load_inbox()}
    for m in senders.values():
        global_needles.add(m["from_email"])
    for e in entries:
        # Per-message needles: the sender's own name parts (a sender surname such as "Lange" is also an
        # ordinary German word, so it is only checked inside that sender's own requests).
        sender = senders[e["message_id"]]
        needles = global_needles | {p for p in sender["from_name"].split() if len(p) > 2}
        for n in sorted(needles):
            assert not re.search(r"(?<![A-Za-z])" + re.escape(n) + r"(?![A-Za-z])", e["prompt"]), (e["message_id"], n)
