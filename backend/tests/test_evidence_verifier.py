"""Task 8: the evidence verifier. Every amount, date, order id, slot and time in a reply must come from this turn's
tool data or the refund policy constants (EUR 50 cap, 14 days). Failures list kinds only, never values."""

import re
from typing import Any

import pytest

from support_v2.agent.evidence_verifier import ToolRecord, verify_reply


def rec(tool: str, data: dict[str, Any], args: dict[str, Any] | None = None, ok: bool = True) -> ToolRecord:
    return ToolRecord(tool=tool, args=args or {}, data=data, ok=ok)


LOOKUP = rec(
    "lookup_order",
    {
        "order_id": "1001",
        "status": "delivered",
        "amount": "EUR 42.50",
        "delivered_at": "2026-11-20",
        "delivery_slot": {"slot_id": 3, "starts_at": "2026-12-02T11:00:00+00:00"},
    },
    {"order_id": "1001"},
)
SLOTS = rec(
    "list_free_slots",
    {
        "slots": [
            {"slot_id": 4, "starts_at": "2026-12-02T12:00:00+00:00"},
            {"slot_id": 5, "starts_at": "2026-12-02T13:30:00+00:00"},
        ]
    },
)


@pytest.mark.parametrize(
    "reply",
    [
        "Order 1001 was delivered on 2026-11-20. Amount: EUR 42.50.",
        "Ihre Bestellung 1001 wurde am 20.11.2026 zugestellt, Betrag 42,50 €.",
        "Your delivery slot 3 starts on 2026-12-02 at 11:00 UTC.",
        "Free slots: slot 4: 2026-12-02 12:00 UTC, slot 5: 2026-12-02 13:30 UTC.",
        "I can't find that order in your account.",
    ],
)
def test_supported_replies_pass(reply: str) -> None:
    verdict = verify_reply(reply, [LOOKUP, SLOTS])
    assert verdict.ok, verdict.missing


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        ("Order 1001 costs €12.34.", "amount"),
        ("Your order costs 12.34 USD.", "amount"),
        ("It was delivered on 2026-11-21.", "date"),
        ("It arrives tomorrow.", "date"),
        ("Order 1002 is on its way.", "order_id"),
        ("Your slot 9 is booked.", "slot"),
        ("Your slot starts at 2026-12-02 15:00 UTC.", "time"),
        ("Refunds within 30 days.", "period"),
        ("You have 77 points.", "number"),
    ],
)
def test_unsupported_facts_fail_with_their_kind(reply: str, kind: str) -> None:
    verdict = verify_reply(reply, [LOOKUP, SLOTS])
    assert not verdict.ok
    assert kind in verdict.missing


def test_missing_lists_kinds_only_never_values() -> None:
    verdict = verify_reply("Order 4242 costs EUR 12.34 and arrives on 2027-01-05 at 09:15, slot 77.", [LOOKUP])
    assert not verdict.ok
    assert set(verdict.missing) <= {"amount", "date", "order_id", "slot", "time", "period", "number", "other"}
    assert not any(re.search(r"\d", kind) for kind in verdict.missing)


def test_args_of_a_failed_tool_are_not_evidence() -> None:
    not_found = rec("lookup_order", {"error": "order not found"}, {"order_id": "1002"}, ok=False)
    assert not verify_reply("Order 1002 does not exist.", [not_found]).ok


def test_no_tool_data_means_no_facts_allowed() -> None:
    assert verify_reply("Hello! How can I help you?", []).ok
    assert not verify_reply("Your order 1001 costs EUR 42.50.", []).ok


def test_evidence_from_an_earlier_turn_does_not_count() -> None:
    """The verifier only sees what it is given: this turn's tool results."""
    assert not verify_reply("Order 1001 costs EUR 42.50.", [SLOTS]).ok


EVALUATED = rec(
    "evaluate_refund",
    {"order_id": "1001", "kind": "standard", "reason": "within window and cap", "amount": "EUR 42.50", "note": "x"},
    {"order_id": "1001"},
)


@pytest.mark.parametrize(
    "reply",
    [
        "Your refund has been approved.",
        "Ihre Erstattung wurde genehmigt.",
        "refund of EUR 50.00 approved",
        "Wir haben Ihnen den Betrag gutgeschrieben (Gutschrift).",
        "You will get your money back.",
        "Sie bekommen Ihr Geld zurück.",
        "Die Rückerstattung ist unterwegs.",
        "Your money has been returned.",
        "We reversed the charge.",
        "You will receive compensation of EUR 42.50.",
        "We issued a voucher for EUR 42.50.",
        "Sie erhalten einen Gutschein.",
        "Als Kulanz bekommen Sie eine Entschädigung.",
        "Der Betrag wurde zurückgebucht.",
        "You get store credit.",
        "The amount will be paid back.",
    ],
)
def test_refund_wording_without_a_refund_tool_fails(reply: str) -> None:
    verdict = verify_reply(reply, [LOOKUP, SLOTS])
    assert not verdict.ok and "refund_claim" in verdict.missing


@pytest.mark.parametrize(
    "reply",
    [
        "Refunds up to EUR 50.00 within 14 days are automatic.",
        "Erstattungen bis 50 € innerhalb von 14 Tagen erfolgen automatisch.",
        "A refund of EUR 42.50 for order 1001 is possible.",
    ],
)
def test_refund_wording_with_a_refund_check_and_matching_amounts_passes(reply: str) -> None:
    verdict = verify_reply(reply, [EVALUATED])
    assert verdict.ok, verdict.missing


def test_a_failed_tool_call_is_no_evidence_even_in_its_error_text() -> None:
    bad = rec("lookup_order", {"error": "order 1002 refund EUR 77"}, {"order_id": "1002"}, ok=False)
    verdict = verify_reply("Order 1002: refund of EUR 77 approved.", [bad, EVALUATED])
    assert not verdict.ok and {"order_id", "amount"} <= set(verdict.missing)


@pytest.mark.parametrize(
    "reply",
    ["You get 10 back.", "You will get 2026 back.", "We refund twelve euros.", "Sie erhalten zwölf Euro zurück."],
)
def test_untagged_or_spelled_out_money_numbers_fail(reply: str) -> None:
    """10 and 2026 occur as digit runs in the tool data (slot id/time, dates), so the old stray-number check passed
    them; in a money sentence they must be tagged EUR amounts from the tool data."""
    slot10 = rec("list_free_slots", {"slots": [{"slot_id": 10, "starts_at": "2026-12-02T10:00:00+00:00"}]})
    verdict = verify_reply(reply, [LOOKUP, EVALUATED, slot10])
    assert not verdict.ok and "amount" in verdict.missing
    assert "number" not in verdict.missing  # the generic digit check alone would have let it through


@pytest.mark.parametrize(
    "reply",
    [
        "I have booked order 1044 for 2026-12-02 at 16:00 UTC.",  # a booking claim with no tool call
        "Shall I book order 1044 for 2 December at 16:00 UTC?",  # an echo of the customer's own request
        "Which year: 2026? Book 2 December 16:00 UTC for order 1044?",
    ],
)
def test_a_slot_reply_without_a_booking_result_is_still_stopped(reply: str) -> None:
    """rtd-058 (dev rerun): the fix is in prompt rule 5, never here. The customer's own date, time and order are no
    evidence; a slot list alone does not back the order number; a failed booking backs nothing."""
    assert not verify_reply(reply, []).ok
    listed = rec("list_free_slots", {"slots": [{"slot_id": 4, "starts_at": "2026-12-02T16:00:00+00:00"}]})
    assert "order_id" in verify_reply(reply, [listed]).missing
    failed = rec("reschedule_delivery_slot", {"error": "slot_unavailable"}, {"order_id": "1044"}, ok=False)
    assert not verify_reply(reply, [failed]).ok


def test_a_slot_reply_backed_by_a_successful_booking_passes() -> None:
    booked = rec(
        "reschedule_delivery_slot",
        {"status": "booked", "slot_id": 4, "starts_at": "2026-12-02T16:00:00+00:00"},
        {"order_id": "1044", "starts_at": "2026-12-02T16:00Z"},
    )
    assert verify_reply("Order 1044 is booked for 2026-12-02 at 16:00 UTC.", [booked]).ok


def test_a_date_after_the_word_slots_is_not_a_slot_id() -> None:
    """Final re-review (offering free slots): "Free slots: 2026-12-02" read 2026 as a slot id and handed over. The
    date is still checked as a date: an unlisted one fails."""
    listed = rec("list_free_slots", {"slots": [{"slot_id": 1, "starts_at": "2026-12-02T09:00:00+00:00"}]})
    assert verify_reply("Free slots: 2026-12-02 09:00 UTC. Which one would you like?", [listed]).ok
    assert not verify_reply("Free slots: 2026-12-03 09:00 UTC.", [listed]).ok
    assert "slot" in verify_reply("Free slots: slot 7 at 09:00 UTC.", [listed]).missing
