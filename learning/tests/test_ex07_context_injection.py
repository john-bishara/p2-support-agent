import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex07_context_injection import build_call  # noqa: E402


def test_customer_id_comes_from_the_session():
    args = {"order_id": "1001"}
    assert build_call(args, "c-alice") == {"order_id": "1001", "customer_id": "c-alice"}
    assert args == {"order_id": "1001"}  # input unchanged


def test_model_supplied_customer_id_is_refused():
    with pytest.raises(ValueError, match="unexpected argument: customer_id"):
        build_call({"order_id": "1001", "customer_id": "c-bob"}, "c-alice")


def test_any_unknown_key_is_refused():
    with pytest.raises(ValueError, match="unexpected argument"):
        build_call({"order_id": "1001", "refund_all": True}, "c-alice")
