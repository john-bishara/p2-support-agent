import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex11_event_reducer import fold_turn  # noqa: E402


def ev(event_type, /, **payload):
    return {"type": event_type, "payload": payload}


TURN = [
    ev("guardrail_event", kind="pii_masked", counts={"EMAIL": 1}),
    ev("tool_result", tool="lookup_order", ok=True, needs_human=False, summary="s"),
    ev("token", text="Order 1014 "),
    ev("token", text="is delivered."),
    ev("done", status="answered", cost_usd=0.0012, cache_hit=False, source="model"),
]


def test_tokens_are_joined_in_order():
    assert fold_turn(TURN)["reply"] == "Order 1014 is delivered."


def test_cost_is_the_sum_of_done_costs():
    assert fold_turn(TURN + [ev("done", status="answered", cost_usd=0.0003, cache_hit=False, source="x")])[
        "cost_usd"
    ] == pytest.approx(0.0015)


def test_tools_and_pii_counts_are_collected():
    out = fold_turn(TURN)
    assert out["tools"] == ["lookup_order"]
    assert out["pii_counts"] == {"EMAIL": 1}
    assert out["cache_hit"] is False


def test_cache_hit_is_flagged():
    assert fold_turn([ev("cache_hit", kind="policy", faq_id="f", score=0.97)])["cache_hit"] is True


def test_unknown_events_are_ignored():
    out = fold_turn([ev("debug", text="x"), ev("token", text="hi")])
    assert out == {"reply": "hi", "cache_hit": False, "cost_usd": 0.0, "tools": [], "pii_counts": {}}
