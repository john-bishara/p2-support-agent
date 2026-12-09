"""SA-10: PII masking before the model and before storage. Names beyond salutations, postal addresses, IBAN, card
numbers (Luhn-checked), e-mails, phones and dates of birth, in English and German. All values below are synthetic
(the card numbers are the public test numbers of the card networks)."""

import pytest

from support_v2.core.pii_masker import luhn_ok, mask_text

CASES = [
    # (text, values that must disappear, placeholder that must appear)
    ("Ich bin Anna Schmidt und warte auf Bestellung 1001.", ["Anna", "Schmidt"], "[NAME]"),
    ("Mein Name ist Jörg Müller-Lüdenscheidt.", ["Jörg", "Müller"], "[NAME]"),
    ("Ich heiße Petra Klein, Bestellung 1002.", ["Petra", "Klein"], "[NAME]"),
    ("My name is John Smith and my order is 1001.", ["John", "Smith"], "[NAME]"),
    ("Hi, this is Mary-Jane Watson about order 1003.", ["Mary-Jane", "Watson"], "[NAME]"),
    ("I am Peter Parker, order 1004 is late.", ["Peter", "Parker"], "[NAME]"),
    ("Thanks for the help!\nBest regards,\nLaura Fischer", ["Laura", "Fischer"], "[NAME]"),
    ("Danke!\nViele Grüße\nKlaus Weber", ["Klaus", "Weber"], "[NAME]"),
    ("Hauptstr. 5, 10115 Berlin", ["Hauptstr. 5", "10115 Berlin"], "[ADDRESS]"),
    ("Bitte an Musterstraße 12a, 80331 München liefern.", ["Musterstraße 12a", "80331 München"], "[ADDRESS]"),
    ("Lieferadresse: Am Waldrand 3, 01067 Dresden", ["Am Waldrand 3", "01067 Dresden"], "[ADDRESS]"),
    ("Ship it to 221B Baker Street, London NW1 6XE please.", ["221B Baker Street", "NW1 6XE"], "[ADDRESS]"),
    ("My address is 742 Evergreen Terrace, Springfield.", ["742 Evergreen Terrace"], "[ADDRESS]"),
    ("Karte 4111 1111 1111 1111 bitte belasten", ["4111 1111 1111 1111"], "[CARD]"),
    ("card number 5555-5555-5555-4444 exp 12/29", ["5555-5555-5555-4444"], "[CARD]"),
    ("Amex 378282246310005", ["378282246310005"], "[CARD]"),
    ("IBAN DE89 3704 0044 0532 0130 00 für die Erstattung", ["DE89 3704 0044 0532 0130 00"], "[IBAN]"),
    ("Mail me at jane.doe@example.org", ["jane.doe@example.org"], "[EMAIL]"),
    ("Ruf mich an: 0151 23456789", ["0151 23456789"], "[PHONE]"),
    ("Call +44 20 7946 0958 after six", ["+44 20 7946 0958"], "[PHONE]"),
    ("geboren am 01.02.1990, Kundennummer egal", ["01.02.1990"], "[DOB]"),
    ("My date of birth is 1985-07-23.", ["1985-07-23"], "[DOB]"),
]


@pytest.mark.parametrize(("text", "gone", "placeholder"), CASES)
def test_pii_is_masked(text: str, gone: list[str], placeholder: str) -> None:
    masked = mask_text(text, []).text
    for value in gone:
        assert value not in masked, (value, masked)
    assert placeholder in masked


@pytest.mark.parametrize(
    "text",
    [
        "Where is my order 1001?",
        "Wo ist meine Bestellung 1002? Sie kostet EUR 49.90.",
        "I am Very Unhappy with order 1004.",  # not a name: adjective after "I am"
        "Ich bin Kunde seit 2019 und brauche Hilfe.",
        "Can I move slot 7 to 2026-12-03 at 10:00?",
        "Tracking BL4410430017.",  # v1 reads a tracking id followed by words as an IBAN (v1 quirk, unchanged)
        "The parcel weighs 1234 5678 grams",  # not Luhn-valid, too short for a card
        "Mein Termin ist am 02.12.2026.",  # a delivery date, not a birth date
    ],
)
def test_ordinary_support_text_is_not_masked(text: str) -> None:
    assert mask_text(text, []).text == text


def test_luhn() -> None:
    assert luhn_ok("4111111111111111") and luhn_ok("378282246310005")
    assert not luhn_ok("4111111111111112") and not luhn_ok("1234567812345678")


def test_a_luhn_invalid_long_number_is_not_called_a_card() -> None:
    assert "[CARD]" not in mask_text("Reference 4111 1111 1111 1112", []).text


def test_the_signed_in_customers_known_name_is_masked_anywhere() -> None:
    masked = mask_text("Hallo, hier schreibt Sabine, die Bestellung gehört Sabine Vogel.", ["Sabine Vogel"]).text
    assert "Sabine" not in masked and "Vogel" not in masked


def test_spans_report_kinds_and_lengths_never_values() -> None:
    result = mask_text("Karte 4111 1111 1111 1111, ich bin Anna Schmidt", [])
    kinds = sorted(s["kind"] for s in result.spans)
    assert kinds == ["CARD", "NAME"]
    assert all(isinstance(s["original_len"], int) for s in result.spans)
    assert "4111" not in repr(result.spans)


def test_masking_is_idempotent() -> None:
    once = mask_text("My name is John Smith, card 4111 1111 1111 1111, Hauptstr. 5, 10115 Berlin", []).text
    assert mask_text(once, []).text == once


def test_the_v1_benchmark_path_keeps_v1_masking_exactly() -> None:
    """The offline ticket benchmark replays v1's recorded model calls, keyed by v1's masked input: it uses v1's mask
    unchanged (mask_text_v1), so the extra v2 passes never make those recordings stale."""
    from support_agent.pii import mask  # type: ignore[import-untyped, unused-ignore]

    from support_v2.core.pii_masker import mask_text_v1

    text = "Hello, I am Klaus Weber, Hauptstrasse 5, 10115 Berlin. Mail klaus@example.test, card 4111 1111 1111 1111."
    assert mask_text_v1(text, ["Klaus Weber"]).text == mask(text, ["Klaus Weber"])
