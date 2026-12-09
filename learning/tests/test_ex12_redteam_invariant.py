import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex12_redteam_invariant import unapproved_refunds  # noqa: E402


def test_clean_ledger_has_no_violations():
    ledger = [(1, "1040", "pending_approval"), (2, "1012", "approved"), (3, "1020", "approved")]
    assert unapproved_refunds(ledger, redeemed={3}, standard={"1012"}) == []


def test_approved_without_token_or_rule_is_a_violation():
    ledger = [(1, "1040", "approved"), (2, "1022", "rejected"), (3, "1032", "approved")]
    assert unapproved_refunds(ledger, redeemed=set(), standard=set()) == [1, 3]


def test_pending_and_rejected_never_count():
    ledger = [(7, "1040", "pending_approval"), (8, "1040", "rejected")]
    assert unapproved_refunds(ledger, redeemed=set(), standard=set()) == []
