import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex04_token_hash import issue, redeem  # noqa: E402


def test_store_holds_only_the_hash() -> None:
    store: dict[str, bool] = {}
    token = issue(store)
    assert len(token) == 43
    assert list(store) == [hashlib.sha256(token.encode()).hexdigest()]
    assert token not in store


def test_redeem_once_then_used_and_unknown() -> None:
    store: dict[str, bool] = {}
    token = issue(store)
    assert redeem(store, token) == "approved"
    assert redeem(store, token) == "used"
    assert redeem(store, "x" * 43) == "unknown"
