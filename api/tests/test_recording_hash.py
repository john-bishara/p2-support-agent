"""Recordings are checked against a hash of the exact request (model, system prompt, messages, tools), so a prompt
edit makes the replay fail closed and CI's eval check notices, instead of replaying old answers as if unchanged."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from support_agent import agent
from support_agent.config import FIXTURE_REFERENCE_DATE, Settings
from support_agent.eval_modes import FLOWS, LIVE_DIR, run_set
from support_agent.llm import STALE, RecordedLLM, prompt_key, request_key, source_of

PROMPT = "SYSTEM\n\n### INPUT\nWhere is order 1043?"


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_request_key_changes_with_every_part_of_the_request() -> None:
    base = request_key("m", "s", [{"role": "user", "content": "u"}], [{"name": "t"}])
    assert base == request_key("m", "s", [{"role": "user", "content": "u"}], [{"name": "t"}])
    assert base != request_key("m2", "s", [{"role": "user", "content": "u"}], [{"name": "t"}])
    assert base != request_key("m", "s.", [{"role": "user", "content": "u"}], [{"name": "t"}])
    assert base != request_key("m", "s", [{"role": "user", "content": "u!"}], [{"name": "t"}])
    assert base != request_key("m", "s", [{"role": "user", "content": "u"}], [{"name": "t2"}])


def test_a_matching_recording_replays(tmp_path: Path) -> None:
    _write(tmp_path / "m-001.json", {"model": "claude-haiku-5-5", "source": "anthropic-api", "classify": {
        "raw": '{"intent": "order_status"}', "prompt_sha256": prompt_key("claude-haiku-5-5", PROMPT)}})
    llm = RecordedLLM(tmp_path, tmp_path / "log.jsonl", "claude-haiku-5-5")
    assert str(llm.classify("m-001", PROMPT)) == '{"intent": "order_status"}' and llm.stale == []


@pytest.mark.parametrize("prompt,model", [(PROMPT.replace("SYSTEM", "SYSTEM v2"), "claude-haiku-5-5"),
                                          (PROMPT, "another-model")])
def test_a_one_word_prompt_edit_or_a_new_model_makes_the_recording_stale(tmp_path: Path, prompt: str,
                                                                          model: str) -> None:
    _write(tmp_path / "m-001.json", {"model": "claude-haiku-5-5", "source": "anthropic-api", "classify": {
        "raw": '{"intent": "order_status"}', "prompt_sha256": prompt_key("claude-haiku-5-5", PROMPT)}})
    llm = RecordedLLM(tmp_path, tmp_path / "log.jsonl", model)
    out = llm.classify("m-001", prompt)
    assert out == "" and source_of(out, "?") == STALE and llm.stale == [("m-001", "classify")]


def test_a_recording_without_a_hash_still_replays(tmp_path: Path) -> None:
    _write(tmp_path / "m-001.json", {"classify": {"raw": "x"}})
    assert str(RecordedLLM(tmp_path, tmp_path / "log.jsonl", "m").classify("m-001", PROMPT)) == "x"


def test_an_agent_step_is_stale_when_its_tools_change(tmp_path: Path) -> None:
    messages = [{"role": "user", "content": "hi"}]
    tools = [{"name": "get_order", "description": "Look up an order."}]
    _write(tmp_path / "a-001.json", {"model": "claude-haiku-5-5", "agent_steps": [{
        "content": [{"type": "text", "text": "ok"}],
        "prompt_sha256": request_key("claude-haiku-5-5", "sys", messages, tools)}]})
    model = agent.RecordedAgentModel(tmp_path, "claude-haiku-5-5")
    assert model.step("a-001", 0, "sys", tools, messages).content == [{"type": "text", "text": "ok"}]
    changed = [{"name": "get_order", "description": "Look up any order."}]
    step = model.step("a-001", 0, "sys", changed, messages)
    assert step.content == [] and step.source == STALE and model.stale == [("a-001", 0)]


@pytest.mark.parametrize("flow", FLOWS)
def test_every_live_heldout_recording_matches_todays_prompts(settings: Settings, flow: str) -> None:
    """The committed live recordings carry hashes and still match: if a prompt changes, this fails."""
    s = settings.with_overrides(reference_date=FIXTURE_REFERENCE_DATE)
    rec = s.fixtures_dir / "llm_recordings" / LIVE_DIR / flow / "heldout"
    llm = RecordedLLM(rec, s.data_dir / "log.jsonl", s.live_model)
    model = agent.RecordedAgentModel(rec, s.live_model)
    run_set(s, flow, "heldout", f"{LIVE_DIR}/{flow}/heldout", llm=llm, agent_model=model)
    hashed = [json.loads(p.read_text(encoding="utf-8")) for p in rec.glob("*.json")]
    assert all("prompt_sha256" in (d.get("classify") or {}) for d in hashed)
    assert llm.stale == [] and model.stale == []
