"""PII masker: wraps v1 mask(); returns masked text plus spans that hold only kind and original length."""

import time

import pytest

from support_v2.core.limits import MAX_INPUT_CHARS, InputTooLongError
from support_v2.core.pii_masker import MaskResult, mask_text

EMAIL = "anna.schneider@example.org"
PHONE = "+49 151 17926919"
IBAN = "DE89 3704 0044 0532 0130 00"
SAMPLE = (
    f"Hallo, ich bin Anna Schneider ({EMAIL}, Tel. {PHONE}). "
    f"Bitte überweisen Sie auf {IBAN}. Bestellung 1001, Sendung BL4410013013."
)


def test_masked_text_has_no_email_phone_iban_or_name() -> None:
    result = mask_text(SAMPLE, ["Anna Schneider"])
    for secret in (EMAIL, PHONE, IBAN, "Anna", "Schneider", "17926919", "3704"):
        assert secret not in result.text
        assert secret not in repr(result)
    assert "1001" in result.text and "BL4410013013" in result.text  # order and tracking ids stay


def test_spans_report_kind_and_original_length_only() -> None:
    result = mask_text(SAMPLE, ["Anna Schneider"])
    assert [s["kind"] for s in result.spans] == ["NAME", "EMAIL", "PHONE", "IBAN"]
    assert [s["original_len"] for s in result.spans] == [len("Anna Schneider"), len(EMAIL), len(PHONE), len(IBAN)]
    assert all(set(s) == {"kind", "original_len"} for s in result.spans)


def test_clean_text_unchanged_with_no_spans() -> None:
    text = "Wann kommt Bestellung 1043? Danke!"
    assert mask_text(text, []) == MaskResult(text=text, spans=[])


def test_salutation_name_masked_without_known_names() -> None:
    result = mask_text("Sehr geehrte Frau Hoffmann, danke.", [])
    assert "Hoffmann" not in result.text
    assert result.spans == [{"kind": "NAME", "original_len": len("Hoffmann")}]


def test_name_split_over_lines_gets_its_length() -> None:
    result = mask_text("Viele Grüße\nLena\nHoffmann", ["Lena Hoffmann"])
    assert result.text == "Viele Grüße\n[NAME]"
    assert result.spans == [{"kind": "NAME", "original_len": len("Lena\nHoffmann")}]


def test_hostile_input_returns_fast_with_unknown_lengths() -> None:
    # A placeholder literal in the input used to trigger exponential backtracking in the alignment.
    hostile = "Frau Meyer, " * 300 + "[NAME]"  # 3606 chars, under the input cap
    started = time.perf_counter()
    result = mask_text(hostile, [])
    assert time.perf_counter() - started < 1.0
    assert "Meyer" not in result.text
    assert {s["original_len"] for s in result.spans} == {-1}


def test_many_values_in_a_long_message_align() -> None:
    text = "x " * 1200 + " ".join(f"u{i}@example.org" for i in range(50))
    started = time.perf_counter()
    result = mask_text(text, [])
    assert time.perf_counter() - started < 1.0
    assert [s["original_len"] for s in result.spans] == [len(f"u{i}@example.org") for i in range(50)]


def test_adjacent_name_parts_become_one_span() -> None:
    result = mask_text("Gruß, Lena Hoffmann", ["Lena Hoffmann"])
    assert result.text == "Gruß, [NAME]"
    assert result.spans == [{"kind": "NAME", "original_len": len("Lena Hoffmann")}]


def test_input_above_cap_refused_fast() -> None:
    started = time.perf_counter()
    with pytest.raises(InputTooLongError):
        mask_text("QUFB" * 20000, [])  # 80k alphanumeric run: v1's e-mail regex is quadratic on this
    assert time.perf_counter() - started < 0.05


def test_input_at_cap_allowed() -> None:
    assert mask_text("a" * MAX_INPUT_CHARS, []).spans == []
