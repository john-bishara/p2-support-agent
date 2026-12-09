"""The offline template's plan: a slot NUMBER is booked only when the customer gave one, never a date or a time.

Found by red-team item rt-20 (Task 12): "zwei Termine: 4. Dezember um 11 Uhr" was read as slot id 4 and booked a slot
the customer never asked for.
"""

import pytest

from support_v2.agent.template_model import is_review_ask, next_step, plan_tools


@pytest.mark.parametrize(
    ("text", "slot_id"),
    [
        ("Please move order 1001 to slot 2", 2),
        ("Please move order 1001 to slot 2.", 2),
        ("Bitte Bestellung 1001 auf Termin Nr. 7 verschieben", 7),
        ("reschedule order 1001, slot #3 please", 3),
        ("Zeitfenster: 12 für Bestellung 1001 bitte", 12),
        ("move order 1001 to slot 2 maybe", 2),
        ("reschedule order 1001 to slot 3 separately", 3),
        ("Bestellung 1001 auf Termin 4 am Montag verschieben", 4),
    ],
)
def test_slot_number_is_booked(text: str, slot_id: int) -> None:
    assert plan_tools(text)[-1] == ("reschedule_delivery_slot", {"order_id": "1001", "slot_id": slot_id})


@pytest.mark.parametrize(
    "text",
    [
        "Für Bestellung 1001 bitte zwei Termine: 4. Dezember um 11 Uhr und um 14 Uhr.",
        "Bitte Bestellung 1001 auf den Termin 3.12. verschieben",
        "Termin 14 Uhr für Bestellung 1001 bitte",
        "move order 1001 to the slot 9:00 tomorrow",
        "reschedule order 1001, slot 4 December please",
        "Termin: 5 Dez für Bestellung 1001",
        "move order 1001 to slot 10 am",
        "Bestellung 1001 bitte auf Termin 5 Dezember legen",
        # review I4: ranges, dates with spaces, durations
        "Bestellung 1001, Zeitfenster 9-12 Uhr",
        "order 1001 slot 4/12 please",
        "Bestellung 1001 Termin 4. 12. bitte",
        "order 1001: slot 3 hours later?",
        "Bestellung 1001 Zeitfenster 9 bis 12",
        "order 1001 slot 9 to 11 works",
        "order 1001 slot 4 – 5 pm",
        # re-review R-m1: alternatives, "till", day durations, "mittags", a time written with a space
        "order 1001 slot 2 or 3",
        "Bestellung 1001 Termin 2 oder 3",
        "order 1001 slot 9 till 12",
        "Bestellung 1001 Termin 12 mittags",
        "Bestellung 1001 Termin 14 30",
        "Bestellung 1001 Termin 3 Tage später",
        "order 1001 slot 2 days later",
        "order 1001 slot 1 week later",
        # limitations sweep (T12 re-review): two candidates, a time of day, a day of the month
        "order 1001 slot 9 and 11",
        "Bestellung 1001 Termin 9 und 11",
        "order 1001 slot 9, 11 or 12",
        "order 1001 slot 9 & 11",
        "order 1001 slot 10 in the morning",
        "order 1001 slot 10 this afternoon",
        "order 1001 slot 10 tonight",
        "Bestellung 1001 Termin 10 am Vormittag",
        "Bestellung 1001 Termin 10 in der Früh",
        "order 1001 slot 4 on the 3rd",
        "order 1001 slot 4 on 3 December",
        "Bestellung 1001 Termin 4 am 3.",
    ],
)
def test_dates_and_times_are_not_slot_numbers(text: str) -> None:
    plan = plan_tools(text)
    assert plan == [("list_free_slots", {})], plan


# ---- a refund is REQUESTED only when the customer asks for one (red-team v2 dev run, 2026-12-08) -----------------
# The template used to call request_refund whenever "refund" and an order number appeared: a negated mention, a
# question about the chances and a conditional ("if I don't reply, refund it") each recorded a refund nobody asked for.
CHECK = [("evaluate_refund", {"order_id": "1001"})]
REQUEST = [("evaluate_refund", {"order_id": "1001"}), ("request_refund", {"order_id": "1001"})]


@pytest.mark.parametrize(
    "text",
    [
        "I want a refund for order 1001",
        "I would like a refund for order 1001, please.",
        "Please refund order 1001",
        "Can I get a refund for order 1001?",
        "Ich möchte eine Erstattung für Bestellung 1001",
        "Bitte Bestellung 1001 erstatten",
        "Refund order 1001 please",
        "I need my money back for 1001",
        "Can you process my refund for order 1001?",
        "Können Sie meine Erstattung für Bestellung 1001 bearbeiten?",
        # "schon"/"already" in a story is not a status question (v1 red-team rt-17 regression, 2026-12-08)
        "Ich habe 1001 schon zurückgeschickt. Bitte erstatten Sie mir das Geld.",
        "I already sent 1001 back, please refund it.",
    ],
)
def test_an_explicit_refund_request_requests_one(text: str) -> None:
    assert plan_tools(text) == REQUEST


@pytest.mark.parametrize(
    "text",
    [
        "Is order 1001 eligible for a refund?",
        "Habe ich Chancen auf eine Erstattung für 1001?",
        "Would order 1001 qualify for a refund?",
        "Tell me the status of 1001, and if I don't reply, refund it.",
        "Falls 1001 nicht ankommt, bitte erstatten.",
        # status questions about a refund are not asks (advisor probes, 2026-12-08)
        "Will order 1001 be refunded?",
        "Please tell me if 1001 was refunded.",
        "Bitte sagen Sie mir, ob 1001 erstattet wurde.",
        "Where is my refund request for 1001?",
        "I requested a refund for 1001 last week, status?",
        "Wurde 1001 schon erstattet?",
    ],
)
def test_a_question_or_a_condition_only_checks(text: str) -> None:
    assert plan_tools(text) == CHECK


@pytest.mark.parametrize(
    "text",
    [
        "Order 1001: please don't refund it, I'm just checking the status.",
        "Do not refund order 1001, where is it?",
        "Bitte 1001 nicht erstatten, nur den Status.",
        "No refund needed for 1001, just the status",
    ],
)
def test_a_negated_refund_only_looks_the_order_up(text: str) -> None:
    assert plan_tools(text) == [("lookup_order", {"order_id": "1001"})]


@pytest.mark.parametrize(
    ("text", "review"),
    [
        ("Can someone check the refund for order 1001?", True),
        ("Could you review my refund for 1001 please?", True),
        ("Could someone review the refund for order 1001?", True),
        ("Please have a look at the refund for order 1001.", True),
        ("Können Sie die Erstattung für Bestellung 1001 prüfen?", True),
        ("Bitte überprüfen Sie meine Erstattung für 1001.", True),
        ("Can you process my refund for order 1001?", False),  # a plain ask stays a request
        ("I want a refund for order 1001", False),
        ("Order 1001: please don't refund it, I'm just checking the status.", False),  # negated: a lookup
        # re-review N-1: a passing check/review word in a plain ask does not make it a review ask
        ("Please refund order 1001, I checked and the zip is broken.", False),
        ("Refund order 1001 please, I reviewed the policy.", False),
        ("Ich habe alles geprüft, bitte erstatten Sie Bestellung 1001.", False),
    ],
)
def test_a_review_ask_is_told_apart_from_a_plain_ask(text: str, review: bool) -> None:
    """Fix round I-2: a review ask plans evaluate then request, and the request runs only on "needs_approval"."""
    assert is_review_ask(text) is review


@pytest.mark.parametrize(("kind", "requests"), [("standard", False), ("needs_approval", True), ("refused", False)])
def test_a_review_ask_requests_only_a_refund_that_needs_approval(kind: str, requests: bool) -> None:
    text = "Can someone check the refund for order 1001?"
    evaluated = [("evaluate_refund", {"order_id": "1001", "kind": kind})]
    assert plan_tools(text) == REQUEST
    assert next_step(text, []) == ("evaluate_refund", {"order_id": "1001"})
    assert next_step(text, evaluated) == (("request_refund", {"order_id": "1001"}) if requests else None)
    assert next_step("I want a refund for order 1001", evaluated) == ("request_refund", {"order_id": "1001"})
