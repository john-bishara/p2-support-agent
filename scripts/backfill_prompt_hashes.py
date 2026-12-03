"""ONE-OFF (run once on 2026-12-03): add `prompt_sha256` to the live-run recordings made before request hashing
existed (fixtures/llm_recordings/live/).

Why this is acceptable for those recordings only: the live run was recorded and committed in c4fd23a. Since then
`git diff c4fd23a -- config fixtures` shows no change, and in api/src only app.py, auth.py, costs.py, intercom.py,
a demo note in config.py and the hashing code in llm.py/agent.py changed: nothing a prompt is built from (system
prompts, tool descriptions, masking, grounding, the policy search). So the requests rebuilt today should be the
requests sent then. This is the builder's statement, checked by reading the diff; the script cannot prove that the
run itself used exactly c4fd23a's code. It stamps with the default model (claude-haiku-5-5), the model of the run.

Do NOT run this after a prompt change: that would stamp old answers as fresh. New recordings get their hash when
they are recorded (AnthropicLLM / LiveAgentModel); this script refuses to overwrite an existing hash.

    uv run --project api python scripts/backfill_prompt_hashes.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from support_agent import agent
from support_agent.config import FIXTURE_REFERENCE_DATE, load_settings
from support_agent.eval_modes import FLOWS, LIVE_DIR, SETS, run_set
from support_agent.llm import RecordedLLM, prompt_key, request_key


def _stamp(path: Path, update: Any) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    update(data)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class StampingLLM(RecordedLLM):
    def _answer(self, kind: str, message_id: str, prompt: str) -> Any:
        path = self.recordings_dir / f"{message_id}.json"
        if path.exists():
            def add(data: dict[str, Any]) -> None:
                if isinstance(data.get(kind), dict):
                    data[kind].setdefault("prompt_sha256", prompt_key(str(self.model), prompt))
            _stamp(path, add)
        return super()._answer(kind, message_id, prompt)


class StampingAgentModel(agent.RecordedAgentModel):
    def step(self, message_id: str, turn: int, system: str, tools: list[dict[str, Any]],
             messages: list[dict[str, Any]]) -> agent.AgentStep:
        path = self.recordings_dir / f"{message_id}.json"
        if path.exists():
            key = request_key(str(self.model), system, messages, tools)

            def add(data: dict[str, Any]) -> None:
                steps = data.get("agent_steps") or []
                if turn < len(steps):
                    steps[turn].setdefault("prompt_sha256", key)
            _stamp(path, add)
        return super().step(message_id, turn, system, tools, messages)


def main() -> None:
    settings = load_settings().with_overrides(reference_date=FIXTURE_REFERENCE_DATE, mode="offline",
                                              live_model="claude-haiku-5-5")
    root = settings.fixtures_dir / "llm_recordings"
    for name in SETS:
        for flow in FLOWS:
            rec = root / LIVE_DIR / flow / name
            llm = StampingLLM(rec, settings.data_dir / "backfill.jsonl", settings.live_model)
            model = StampingAgentModel(rec, settings.live_model)
            run_set(settings, flow, name, f"{LIVE_DIR}/{flow}/{name}", llm=llm, agent_model=model)
            print(f"stamped {flow}/{name}")


if __name__ == "__main__":
    main()
