"""The offline template's plan: a slot NUMBER is booked only when the customer gave one, never a date or a time.

Found by red-team item rt-20 (Task 12): "zwei Termine: 4. Dezember um 11 Uhr" was read as slot id 4 and booked a slot
the customer never asked for.
"""

import pytest

from support_v2.agent.template_model import plan_tools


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
