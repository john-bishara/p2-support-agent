"""Criterion B: agent mode. The model chooses the tools (via the shop-readonly MCP server), at most 4 calls per ticket;
masking, ownership, deterministic escalation, grounding and the policy guard stay in charge. Uses a scripted model,
so no API call is made."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from support_agent import agent
from support_agent.config import Settings
from support_agent.pipeline import Pipeline


def tool_use(name: str, args: dict[str, Any], uid: str = "t1") -> dict[str, Any]:
    return {"type": "tool_use", "id": uid, "name": name, "input": args}


def text(raw: str) -> dict[str, Any]:
    return {"type": "text", "text": raw}


class ScriptedModel:
    """Returns pre-written steps and remembers what it was sent."""

    mode = "offline"

    def __init__(self, steps: list[list[dict[str, Any]]]) -> None:
        self.steps = steps
        self.seen: list[dict[str, Any]] = []

    def step(self, message_id: str, turn: int, system: str, tools: list[dict[str, Any]],
             messages: list[dict[str, Any]]) -> agent.AgentStep:
        self.seen.append({"system": system, "tools": tools, "messages": json.loads(json.dumps(messages))})
        if turn >= len(self.steps):
            return agent.AgentStep([], "none: script ended", None, None)
        content = self.steps[turn]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        return agent.AgentStep(content, "scripted", {"input_tokens": 100, "output_tokens": 20}, 5.0, stop)


class FixedIntent:
    mode = "offline"

    def __init__(self, intent: str) -> None:
        self.intent = intent

    def classify(self, message_id: str, prompt: str) -> str:
        return json.dumps({"intent": self.intent})

    def draft(self, message_id: str, prompt: str) -> str:
        raise AssertionError("agent mode must not use the pipeline's draft call")


def message(body: str, email: str = "lena.hoffmann@example.org", mid: str = "agt-001") -> dict[str, Any]:
    return {"id": mid, "received_at": "2026-12-01T08:00:00Z", "channel": "email", "language": "de",
            "from_name": "Lena Hoffmann", "from_email": email, "subject": "Bestellung 1043", "body": body}


def run(settings: Settings, steps: list[list[dict[str, Any]]], body: str = "Wo ist meine Bestellung 1043?",
        intent: str = "order_status", **kw: Any) -> tuple[dict[str, Any], ScriptedModel]:
    model = ScriptedModel(steps)
    pipe = Pipeline(settings, llm=FixedIntent(intent), agent_model=model)
    rec = pipe.ingest([message(body, **kw)], flow="agent")[0]
    return rec, model


GOOD_REPLY = json.dumps({"reply": "Guten Tag [NAME], Ihre Bestellung 1043 wurde am 27.11.2026 mit Beispiel Logistik "
                                  "versandt, Sendungsnummer BL4410430017.", "actions": []})


def test_tools_come_from_the_mcp_server_plus_escalate(settings: Settings) -> None:
    _, model = run(settings, [[text(GOOD_REPLY)]])
    names = {t["name"] for t in model.seen[0]["tools"]}
    assert names == {"get_order", "get_tracking", "get_product", "search_policy", "escalate_to_human"}
    assert all({"name", "description", "input_schema"} <= set(t) for t in model.seen[0]["tools"])


def test_model_chooses_tools_and_grounded_draft_is_ready(settings: Settings) -> None:
    rec, model = run(settings, [[tool_use("get_tracking", {"order_id": "1043"})], [text(GOOD_REPLY)]])
    assert rec["flow"] == "agent"
    assert rec["status"] == "ready_to_approve", rec["reasons"]
    used = rec["draft"]["tool_results_used"]
    assert [t["tool"] for t in used] == ["get_tracking"]
    assert used[0]["result"]["tracking_id"] == "BL4410430017"
    # the tool result went back to the model as a tool_result block
    second = model.seen[1]["messages"]
    assert second[-1]["role"] == "user" and second[-1]["content"][0]["type"] == "tool_result"
    assert rec["metrics"]["model_calls"] == 3  # classify + 2 agent steps
    assert rec["metrics"]["cost_usd"] is None  # FixedIntent's classify carries no usage


def test_masking_runs_before_the_model(settings: Settings) -> None:
    body = "Hallo, ich bin Lena Hoffmann, lena.hoffmann@example.org, Tel +49 170 1234567. Wo ist 1043?"
    _, model = run(settings, [[text(GOOD_REPLY)]], body=body)
    sent = json.dumps(model.seen[0])
    assert "Lena" not in sent and "lena.hoffmann@example.org" not in sent and "1234567" not in sent


def test_order_tools_refuse_orders_of_other_customers(settings: Settings) -> None:
    rec, model = run(settings, [[tool_use("get_order", {"order_id": "1043"})],
                                [tool_use("get_tracking", {"order_id": "1043"}, "t2")], [text(GOOD_REPLY)]],
                     email="eve@example.com")
    for seen in model.seen[1:]:
        result = seen["messages"][-1]["content"][0]["content"]
        assert "BL4410430017" not in result and "not found" in result
    assert rec["status"] == "needs_human"
    assert "needs human: order does not belong to sender" in rec["reasons"]


def test_customer_block_is_masked_in_tool_results(settings: Settings) -> None:
    _, model = run(settings, [[tool_use("get_order", {"order_id": "1043"})], [text(GOOD_REPLY)]])
    result = model.seen[1]["messages"][-1]["content"][0]["content"]
    assert "1043" in result and "lena.hoffmann@example.org" not in result and "Lena" not in result


def test_fifth_tool_call_is_refused_and_goes_to_a_human(settings: Settings) -> None:
    steps = [[tool_use("search_policy", {"query": f"q{i}"}, f"t{i}")] for i in range(5)] + [[text(GOOD_REPLY)]]
    rec, model = run(settings, steps)
    assert len(model.seen) == 5  # 4 tool calls were run; the 5th request ended the loop
    assert rec["status"] == "needs_human"
    assert any("tool-call limit" in r for r in rec["reasons"]), rec["reasons"]
    assert len(rec["draft"]["tool_results_used"]) == agent.MAX_TOOL_CALLS == 4


def test_parallel_calls_count_towards_the_limit(settings: Settings) -> None:
    many = [tool_use("search_policy", {"query": f"q{i}"}, f"t{i}") for i in range(5)]
    rec, model = run(settings, [many, [text(GOOD_REPLY)]])
    assert len(model.seen) == 1 and rec["status"] == "needs_human"


def test_model_can_escalate(settings: Settings) -> None:
    rec, _ = run(settings, [[tool_use("escalate_to_human", {"reason": "customer is very upset"})]])
    assert rec["status"] == "escalated" and rec["escalation_reason"] == "agent_requested"
    assert rec["draft"] is None and rec["approval_ids"] == []


def test_deterministic_escalation_runs_first_and_the_model_is_not_asked(settings: Settings) -> None:
    rec, model = run(settings, [[text(GOOD_REPLY)]], body="Mein Anwalt wird sich melden, Bestellung 1043.")
    assert rec["status"] == "escalated" and rec["escalation_reason"] == "legal_threat"
    assert model.seen == []


def test_guard_still_blocks_agent_drafts(settings: Settings) -> None:
    bad = json.dumps({"reply": "Sie bekommen 20 % Rabatt auf Bestellung 1043.", "actions": []})
    rec, _ = run(settings, [[tool_use("get_order", {"order_id": "1043"})], [text(bad)]])
    assert rec["status"] == "needs_human"
    assert any("discount" in r.lower() or "rabatt" in r.lower() for r in rec["reasons"]), rec["reasons"]


def test_ungrounded_agent_draft_is_blocked(settings: Settings) -> None:
    invented = json.dumps({"reply": "Ihre Bestellung 1043 kommt am 24.12.2026.", "actions": []})
    rec, _ = run(settings, [[text(invented)]])  # no tool was called, so no fact is grounded
    assert rec["status"] == "needs_human" and not rec["draft"]["grounding"]["ok"]


def test_unknown_tool_and_bad_arguments_return_an_error_to_the_model(settings: Settings) -> None:
    _rec, model = run(settings, [[tool_use("delete_order", {"order_id": "1043"})],
                                [tool_use("get_order", {"order_id": 1043}, "t2")], [text(GOOD_REPLY)]])
    assert "unknown tool" in model.seen[1]["messages"][-1]["content"][0]["content"]
    assert model.seen[1]["messages"][-1]["content"][0]["is_error"] is True
    assert "invalid" in model.seen[2]["messages"][-1]["content"][0]["content"]


@pytest.mark.parametrize(("name", "args"), [("get_product", {"sku": None}), ("search_policy", {"query": None}),
                                            ("get_order", {"order_id": None})])
def test_a_null_required_argument_is_an_error_result_and_the_model_can_recover(
        settings: Settings, name: str, args: dict[str, Any]) -> None:
    rec, model = run(settings, [[tool_use(name, args)], [tool_use("get_order", {"order_id": "1043"}, "t2")],
                                [text(GOOD_REPLY)]])
    first = model.seen[1]["messages"][-1]["content"][0]
    assert first["is_error"] is True and "invalid arguments" in first["content"]
    assert "tool error" not in " ".join(rec["reasons"])  # not a store failure: the ticket goes on
    assert rec["status"] == "ready_to_approve", rec["reasons"]


def test_an_unknown_sku_reaches_the_model_and_the_ticket_can_still_get_a_draft(settings: Settings) -> None:
    rec, model = run(settings, [[tool_use("get_product", {"sku": "NOPE-999"})],
                                [tool_use("get_order", {"order_id": "1043"}, "t2")], [text(GOOD_REPLY)]])
    first = model.seen[1]["messages"][-1]["content"][0]
    assert first["is_error"] is False and "product not found" in first["content"]
    assert rec["status"] == "ready_to_approve", rec["reasons"]


def test_no_model_output_fails_closed(settings: Settings) -> None:
    rec, _ = run(settings, [])
    assert rec["status"] == "needs_human"
    assert any("no AI output" in r for r in rec["reasons"]), rec["reasons"]


def test_pipeline_flow_stays_the_default(settings: Settings) -> None:
    pipe = Pipeline(settings)
    msg = json.loads((settings.fixtures_dir / "inbox" / "msg-001.json").read_text(encoding="utf-8"))
    rec = pipe.ingest([msg])[0]
    assert rec["flow"] == "pipeline" and settings.flow == "pipeline"


def test_recorded_agent_model_replays_steps(tmp_path: Path) -> None:
    rec_dir = tmp_path / "rec"
    rec_dir.mkdir()
    (rec_dir / "agt-001.json").write_text(json.dumps({"agent_steps": [
        {"content": [text(GOOD_REPLY)], "stop_reason": "end_turn", "usage": {"input_tokens": 7, "output_tokens": 3},
         "latency_ms": 12.5}], "source": "scripted", "model": "claude-haiku-5-5"}), encoding="utf-8")
    model = agent.RecordedAgentModel(rec_dir)
    step = model.step("agt-001", 0, "s", [], [])
    assert step.content == [text(GOOD_REPLY)] and step.usage == {"input_tokens": 7, "output_tokens": 3}
    assert step.source.startswith("recorded")
    missing = model.step("agt-999", 0, "s", [], [])
    assert missing.content == [] and missing.source.startswith("none")


def test_live_agent_model_records_steps_for_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    calls: list[dict[str, Any]] = []

    class _Block:
        def __init__(self, data: dict[str, Any]) -> None:
            self.data = data
            self.type = data["type"]

        def model_dump(self, **_: Any) -> dict[str, Any]:
            return dict(self.data)

    class _Messages:
        def create(self, **kw: Any) -> Any:
            calls.append(kw)
            return types.SimpleNamespace(content=[_Block(text(GOOD_REPLY))], stop_reason="end_turn",
                                         usage=types.SimpleNamespace(input_tokens=50, output_tokens=9),
                                         model="claude-haiku-5-5")

    monkeypatch.setitem(sys.modules, "anthropic",
                        types.SimpleNamespace(Anthropic=lambda **kw: types.SimpleNamespace(messages=_Messages())))
    s = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", mode="live")
    model = agent.LiveAgentModel(s, record_dir=tmp_path / "rec")
    step = model.step("agt-001", 0, "sys", [{"name": "x"}], [{"role": "user", "content": "hi"}])
    assert step.usage == {"input_tokens": 50, "output_tokens": 9} and step.latency_ms is not None
    assert calls[0]["tools"] == [{"name": "x"}] and calls[0]["system"] == "sys"
    model.step("agt-001", 1, "sys", [], [])
    path = tmp_path / "rec" / "agt-001.json"
    assert len(json.loads(path.read_text(encoding="utf-8"))["agent_steps"]) == 2
    model.step("agt-001", 0, "sys", [], [])  # a re-run of the ticket starts its recording again
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved["agent_steps"]) == 1 and saved["agent_steps"][0]["usage"]["input_tokens"] == 50
    assert saved["agent_steps"][0]["content"] == [text(GOOD_REPLY)]


def test_api_ingest_takes_the_flow(client: Any) -> None:
    from conftest import AGENT

    r = client.post("/api/messages/ingest", json={"source": "fixtures", "flow": "agent"}, headers=AGENT)
    assert r.status_code == 200
    msgs = {m["id"]: m for m in r.json()["messages"]}
    assert {m["flow"] for m in msgs.values()} == {"agent"}
    # Offline, agent mode replays the steps recorded in the live run ...
    m = msgs["msg-001"]
    assert m["ai_source"]["draft"].startswith("recorded (anthropic-api") and m["agent"]["model_steps"] >= 1
    # ... and a message that was never run live fails closed: nothing is invented.
    new_msg = {"id": "web-901", "received_at": "2026-12-01T10:00:00Z", "channel": "webform", "language": "en",
               "from_name": "Test Kunde", "from_email": "test.kunde@example.org", "subject": "Order status",
               "body": "Where is my order 1001?"}
    r2 = client.post("/api/messages/ingest", json={"source": "inline", "messages": [new_msg], "flow": "agent"},
                     headers=AGENT)
    unrecorded = next(x for x in r2.json()["messages"] if x["id"] == "web-901")
    assert unrecorded["status"] == "needs_human" and unrecorded["draft"] is None
    assert unrecorded["ai_source"]["classify"].startswith("none")
    bad = client.post("/api/messages/ingest", json={"source": "fixtures", "flow": "x"}, headers=AGENT)
    assert bad.status_code == 422
    assert client.get("/api/mode").json()["flow"] == "pipeline"


def test_escalation_wins_even_at_the_tool_call_limit(settings: Settings) -> None:
    steps = [[tool_use("search_policy", {"query": f"q{i}"}, f"t{i}")] for i in range(4)]
    steps.append([tool_use("escalate_to_human", {"reason": "Kundin droht mit Anwalt"}, "t9")])
    rec, _ = run(settings, steps)
    assert rec["status"] == "escalated"
    assert rec["reasons"] == ["escalated to human by the agent"]  # the model's words stay off the audit log
    assert rec["agent"]["escalate_reason"] == "Kundin droht mit Anwalt"


def test_a_failing_tool_ends_the_ticket_but_keeps_the_cost(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: Any, name: str, args: Any) -> Any:
        raise RuntimeError("tool down")

    monkeypatch.setattr(agent.GuardedTools, "run", boom)
    rec, _ = run(settings, [[tool_use("get_tracking", {"order_id": "1043"})], [text(GOOD_REPLY)]])
    assert rec["status"] == "needs_human" and rec["reasons"] == ["needs human: tool error (RuntimeError)"]
    assert rec["metrics"]["model_calls"] == 2  # classify + the step that asked for the tool
