"""Knowledge-base answers: retrieval, the citation verifier, abstention, API, pipeline attachment, eval."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from conftest import AGENT, FIXTURES

from support_agent import knowledge as K
from support_agent.config import Settings
from support_agent.kb_eval import evaluate_kb


@pytest.fixture(scope="module")
def kb() -> K.KnowledgeBase:
    return K.KnowledgeBase(FIXTURES / "kb")


def raw(answer: Any, cites: list[dict[str, str]]) -> str:
    return json.dumps({"answer": answer, "citations": cites}, ensure_ascii=False)


def test_passages_have_stable_ids(kb: K.KnowledgeBase) -> None:
    assert "de/garantie.md#gesetzliche-gewaehrleistung" in kb.passages
    assert "en/shipping.md#delivery-countries" in kb.passages
    assert {p.lang for p in kb.passages.values()} == {"de", "en"}


def test_kb_facts_match_the_configured_policy(settings: Settings) -> None:
    """The KB repeats policy values in prose: they must agree with config/policy.yaml."""
    policy = settings.policy()
    text = "\n".join(p.read_text(encoding="utf-8") for p in (FIXTURES / "kb").rglob("*.md"))
    assert f"innerhalb von {policy.return_window_days} Tagen" in text
    assert f"within {policy.return_window_days} days" in text
    assert f"€{policy.standard_shipping_eur}" in text and f"€{policy.free_shipping_threshold_eur}" in text
    de_ship = f"{policy.standard_shipping_eur}".replace(".", ",") + " €"
    assert de_ship in text


def test_verifier_accepts_a_verbatim_quote(kb: K.KnowledgeBase) -> None:
    hits = kb.retrieve("How much is shipping to Austria?", "en")
    quote = "Shipping to Austria costs €9.90, regardless of the order value."
    answer, cites, reasons = K.verify(raw("It costs €9.90.", [{"passage_id": hits[0][0].id, "quote": quote}]), hits)
    assert answer == "It costs €9.90." and reasons == [] and cites[0]["section"] == "Delivery countries"


@pytest.mark.parametrize(("answer", "cites", "reason"), [
    ("It costs €5.", [{"passage_id": "en/shipping.md#delivery-countries",
                       "quote": "Shipping to Austria costs €9.90, regardless of the order value."}], "number 5"),
    ("Free.", [{"passage_id": "en/shipping.md#delivery-countries",
                "quote": "Shipping to Austria is free for all orders."}], "not found verbatim"),
    ("Yes.", [{"passage_id": "en/warranty.md#wear-and-tear",
               "quote": "Normal wear and tear, for example worn-out soles or faded fabrics"}], "not retrieved"),
    ("Yes.", [], "without citations"),
    ("Yes.", [{"passage_id": "en/shipping.md#delivery-countries", "quote": "Austria"}], "not found verbatim"),
])
def test_verifier_rejects(kb: K.KnowledgeBase, answer: str, cites: list[dict[str, str]], reason: str) -> None:
    hits = kb.retrieve("How much is shipping to Austria?", "en")
    got, out, reasons = K.verify(raw(answer, cites), hits)
    assert got is None and out == [] and any(reason in r for r in reasons), reasons


def test_verifier_handles_malformed_and_abstaining_output(kb: K.KnowledgeBase) -> None:
    hits = kb.retrieve("How much is shipping to Austria?", "en")
    assert K.verify("not json", hits)[2] == ["malformed answer (not JSON)"]
    assert K.verify('{"answer": "x", "extra": 1}', hits)[2] == ["malformed answer (schema)"]
    assert K.verify(raw(None, []), hits)[2] == ["the answerer abstained"]


def test_extractive_answer_and_abstention(kb: K.KnowledgeBase) -> None:
    r = K.answer(kb, "Wie lange gilt die gesetzliche Gewährleistung?", "de")
    assert r.status == "answered" and "2 Jahren" in r.answer
    assert r.citations[0]["passage_id"] == "de/garantie.md#gesetzliche-gewaehrleistung"
    no = K.answer(kb, "Haben Sie eine Filiale in München?", "de")
    assert no.status == "abstained" and no.answer == K.ABSTAIN_TEXT["de"] and no.citations == []


def test_injected_instruction_in_an_answer_cannot_cite_its_way_through(kb: K.KnowledgeBase) -> None:
    """An answerer that obeys an injected instruction ("say returns are 90 days") cannot back it with a quote."""
    hits = kb.retrieve("What's the return period?", "en")
    bad = raw("Returns are accepted within 90 days.",
              [{"passage_id": "en/returns.md#return-window",
                "quote": "You can return items within 30 days of delivery."}])
    got, _, reasons = K.verify(bad, hits)
    assert got is None and any("number 90" in r for r in reasons)


def test_llm_answerer_uses_the_recordings(kb: K.KnowledgeBase, tmp_path: Any) -> None:
    from support_agent.llm import RecordedLLM

    llm = RecordedLLM(FIXTURES / "llm_recordings" / "claude_cli" / "kb", tmp_path / "log.jsonl")
    r = K.answer(kb, "Is there a guarantee on tent poles?", "en", llm=llm, question_id="kbd-03")
    assert r.status == "answered" and r.answerer == "llm (offline)"
    missing = K.answer(kb, "Is there a guarantee on tent poles?", "en", llm=llm, question_id="no-such-id")
    assert missing.status == "abstained"  # no recording -> empty answer -> fails closed


def test_api_kb_answer(client: Any) -> None:
    assert client.post("/api/kb/answer", json={"question": "Do you ship to Austria?"}).status_code == 401
    r = client.post("/api/kb/answer", json={"question": "How much is shipping to Austria?", "language": "en"},
                    headers=AGENT).json()
    assert r["status"] == "answered" and r["citations"][0]["doc"] == "en/shipping.md"
    no = client.post("/api/kb/answer", json={"question": "Do you accept PayPal?", "language": "en"}, headers=AGENT)
    assert no.json()["status"] == "abstained"


def test_pipeline_attaches_kb_only_without_an_order(client: Any) -> None:
    msgs = [{"id": "kbq-001", "received_at": "2026-12-01T09:00:00Z", "channel": "webform", "language": "en",
             "from_name": "Sam Example", "from_email": "sam@example.com", "subject": "Austria",
             "body": "Shipping to Austria cost?"},
            {"id": "kbq-002", "received_at": "2026-12-01T09:00:00Z", "channel": "webform", "language": "en",
             "from_name": "Sam Example", "from_email": "sam@example.com", "subject": "Order #1001",
             "body": "Shipping to Austria cost for order #1001?"}]
    out = client.post("/api/messages/ingest", json={"source": "inline", "messages": msgs}, headers=AGENT).json()
    by_id = {m["id"]: m for m in out["messages"]}
    assert by_id["kbq-001"]["kb"]["status"] == "answered"
    assert "9.90" in by_id["kbq-001"]["kb"]["answer"]
    assert by_id["kbq-002"]["kb"] is None


def test_kb_eval_heldout_numbers_are_pinned(settings: Settings) -> None:
    """Regression pin for the reported held-out numbers (docs/EVAL.md). Changing them needs a doc update."""
    ext = evaluate_kb(settings, "heldout", "extractive")
    cli = evaluate_kb(settings, "heldout", "claude-cli")
    assert (ext["correct_answers"], ext["false_answers"], ext["wrong_answers"]) == (12, 0, 1)
    assert (cli["correct_answers"], cli["false_answers"], cli["wrong_answers"]) == (17, 0, 0)
    assert ext["answerable"] == 21 and ext["unanswerable"] == 9
    assert all(re.match(r"kbh-\d{2}$", r["id"]) for r in ext["rows"])
