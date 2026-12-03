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
    assert llm.stale == [] and model.stale == []


def test_every_recorded_live_call_carries_a_hash(settings: Settings) -> None:
    """Every recorded live call (classify, draft, agent turns, escalation and claim checks, judge) has a hash. The
    first live run (everything outside live/v2) has exactly 389 calls, the held-out v2 run (live/v2) 4238."""
    live = settings.fixtures_dir / "llm_recordings" / LIVE_DIR
    calls = {"first run": 0, "v2": 0}
    for path in live.rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        run = "v2" if "v2" in path.relative_to(live).parts else "first run"
        kinds = [(kind, v) for kind, v in data.items() if isinstance(v, dict) and ("raw" in v or "usage" in v)]
        kinds += [(f"agent turn {turn}", step) for turn, step in enumerate(data.get("agent_steps") or [])]
        for kind, call in kinds:
            calls[run] += 1
            assert "prompt_sha256" in call, (path, kind)
    assert calls == {"first run": 389, "v2": 4238}


def test_a_live_recording_without_a_hash_is_not_replayed(tmp_path: Path) -> None:
    _write(tmp_path / "m-001.json", {"source": "anthropic-api", "model": "m", "classify": {"raw": "x"},
                                     "agent_steps": [{"content": [{"type": "text", "text": "x"}]}]})
    llm = RecordedLLM(tmp_path, tmp_path / "log.jsonl", "m")
    assert llm.classify("m-001", PROMPT) == "" and llm.stale == [("m-001", "classify")]
    step = agent.RecordedAgentModel(tmp_path, "m").step("m-001", 0, "s", [], [])
    assert step.content == [] and step.source == STALE


def test_a_live_agent_run_with_a_tool_turn_replays_with_matching_hashes(tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """Record turn 0 (a tool call) and turn 1 (the answer) through LiveAgentModel, then replay both turns."""
    import sys
    import types

    turns = [[{"type": "tool_use", "id": "t1", "name": "get_order", "input": {"order_id": "1043"}}],
             [{"type": "text", "text": "ok"}]]

    class _Block:
        def __init__(self, data: dict) -> None:
            self.data, self.type = data, data["type"]

        def model_dump(self, **_: object) -> dict:
            return dict(self.data)

    class _Messages:
        n = 0

        def create(self, **kw: object) -> object:
            content = turns[_Messages.n]
            _Messages.n += 1
            return types.SimpleNamespace(content=[_Block(b) for b in content], stop_reason="end_turn",
                                         usage=types.SimpleNamespace(input_tokens=5, output_tokens=1),
                                         model="claude-haiku-5-5")

    monkeypatch.setitem(sys.modules, "anthropic",
                        types.SimpleNamespace(Anthropic=lambda **kw: types.SimpleNamespace(messages=_Messages())))
    s = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", mode="live")
    tools = [{"name": "get_order", "description": "d", "input_schema": {"type": "object"}}]

    def converse(model: object) -> list[object]:
        messages: list[dict] = [{"role": "user", "content": "Wo ist 1043?"}]
        first = model.step("a-001", 0, "sys", tools, messages)  # type: ignore[attr-defined]
        messages = [*messages, {"role": "assistant", "content": first.content},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "{}"}]}]
        return [first, model.step("a-001", 1, "sys", tools, messages)]  # type: ignore[attr-defined]

    live = converse(agent.LiveAgentModel(s, record_dir=tmp_path / "rec"))
    replay_model = agent.RecordedAgentModel(tmp_path / "rec", s.live_model)
    replay = converse(replay_model)
    assert replay_model.stale == [] and [r.content for r in replay] == [x.content for x in live]
