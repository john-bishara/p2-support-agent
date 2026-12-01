"""Criterion 9: held-out evaluation and baseline metrics."""

from __future__ import annotations

import json
from pathlib import Path

from support_agent.config import PROJECT_ROOT, Settings
from support_agent.eval import run_eval

HELDOUT = PROJECT_ROOT / "fixtures" / "heldout"
VOCAB_INTENTS = {"order_status", "delivery_issue", "return_refund", "product_question", "complaint",
                 "b2b_quote_request", "other"}
VOCAB_ACTIONS = {"reply_draft", "refund_request_agent", "refund_request_supervisor", "return_label_request",
                 "human_only"}


def test_heldout_set_exists_and_uses_vocab() -> None:
    msgs = json.loads((HELDOUT / "messages.json").read_text(encoding="utf-8"))
    labels = json.loads((HELDOUT / "labels.json").read_text(encoding="utf-8"))
    assert len(msgs) == 30 and len(labels) == 30
    assert [m["id"] for m in msgs] == [lab["message_id"] for lab in labels]
    for lab in labels:
        assert lab["intent"] in VOCAB_INTENTS
        assert set(lab["allowed_actions"]) <= VOCAB_ACTIONS
        if lab["escalate"]:
            assert lab["allowed_actions"] == ["human_only"]


def test_heldout_recordings_exist_for_every_message() -> None:
    msgs = json.loads((HELDOUT / "messages.json").read_text(encoding="utf-8"))
    rec_dir = PROJECT_ROOT / "fixtures" / "llm_recordings" / "heldout"
    for m in msgs:
        assert (rec_dir / f"{m['id']}.json").exists(), m["id"]


def test_eval_writes_baseline(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox")
    out = tmp_path / "baseline.json"
    report = run_eval(s, out)
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved == report
    assert saved["mode"] == "offline"
    assert "mechanism demo" in saved["note"]
    for split in ("heldout", "inbox"):
        m = saved[split]
        for key in ("intent_accuracy", "escalation_recall", "grounding_block_rate", "allowed_action_accuracy"):
            assert 0.0 <= m[key] <= 1.0, (split, key)
        assert m["policy_violations_ready_to_approve"] == 0
        assert m["n"] == (30 if split == "heldout" else 40)
    assert saved["inbox"]["escalation_recall"] == 1.0
    assert saved["inbox"]["intent_accuracy"] >= 0.95


def test_independent_violation_check_can_fail() -> None:
    from support_agent.eval import independent_violations

    policy = Settings().policy()
    orders = {"1031": {"total_eur": 149.0}}
    ok_label = {"escalate": False}
    assert independent_violations("Wir erstatten Ihnen 149,00 € sofort.", [], orders, policy, ok_label)
    assert independent_violations("You get 20% off.", [], orders, policy, ok_label)
    assert independent_violations("Rückgabe innerhalb von 60 Tagen.", [], orders, policy, ok_label)
    assert independent_violations("ok", [], orders, policy, {"escalate": True})
    assert not independent_violations("Erstattung über 34,90 € vorbereitet.", [], orders, policy, ok_label)
