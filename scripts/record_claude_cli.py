"""Record REAL model outputs for the held-out set and the 40-message inbox via the Claude Code CLI.

Local testing on the developer's own Claude Code subscription only (clients use their own API key, live mode).
Runs the real pipeline (masking, deterministic tool calls, the same prompts) with SUPPORT_AGENT_MODE=claude-cli
semantics and saves every answer to fixtures/llm_recordings/claude_cli/<split>/<message_id>.json with
{"model": <model id reported by the CLI>, "source": "claude-code-cli", "recorded_at": <date>}.
Resumable: answers already recorded are reused, failed calls are not recorded (re-run to retry).

    uv run --project api python scripts/record_claude_cli.py heldout inbox
    uv run --project api python scripts/record_claude_cli.py kb-dev kb-heldout   (knowledge-base questions)
    uv run --project api python scripts/record_claude_cli.py adv-live            (adversarial real-model messages)
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date
from pathlib import Path

from support_agent.config import FIXTURE_REFERENCE_DATE, PROJECT_ROOT, Settings
from support_agent.export_prompts import load_split
from support_agent.llm import Answer, ClaudeCodeCLILLM, source_of
from support_agent.pipeline import Pipeline

OUT = PROJECT_ROOT / "fixtures" / "llm_recordings" / "claude_cli"


class RecordingCLI:
    mode = "claude-cli"

    def __init__(self, inner: ClaudeCodeCLILLM, out_dir: Path) -> None:
        self.inner = inner
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)

    def _answer(self, kind: str, message_id: str, prompt: str) -> str:
        path = self.out_dir / f"{message_id}.json"
        rec = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"message_id": message_id}
        if kind in rec:
            return Answer(rec[kind]["raw"], f"recorded ({rec.get('source')}, {rec.get('model')})")
        answer = getattr(self.inner, "kb_answer" if kind == "kb" else kind)(message_id, prompt)
        src = source_of(answer, "")
        if not src.startswith("claude-code-cli"):
            print(f"{message_id} {kind}: NOT recorded ({src})", flush=True)
            return answer
        entry: dict[str, object] = {"raw": str(answer)}
        if getattr(answer, "usage", None):
            entry["usage"] = answer.usage  # token counts reported by the CLI for this call
        rec.update({"model": src[src.find("(") + 1:-1], "source": "claude-code-cli",
                    "recorded_at": date.today().isoformat(), kind: entry})
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{message_id} {kind}: recorded", flush=True)
        return answer

    def classify(self, message_id: str, prompt: str) -> str:
        return self._answer("classify", message_id, prompt)

    def draft(self, message_id: str, prompt: str) -> str:
        return self._answer("draft", message_id, prompt)

    def kb_answer(self, question_id: str, prompt: str) -> str:
        return self._answer("kb", question_id, prompt)


def record_kb(kb_split: str) -> None:
    """kb-dev / kb-heldout: knowledge-base questions through the real retrieval + verifier with the CLI answerer."""
    from support_agent.knowledge import KnowledgeBase, answer

    s = Settings(mode="claude-cli", data_dir=PROJECT_ROOT / "data" / "record_cli_kb",
                 reference_date=FIXTURE_REFERENCE_DATE)
    kb = KnowledgeBase(s.fixtures_dir / "kb")
    llm = RecordingCLI(ClaudeCodeCLILLM(s), OUT / "kb")
    name = kb_split.removeprefix("kb-")
    questions = json.loads((s.fixtures_dir / "kb_eval" / f"{name}.json").read_text(encoding="utf-8"))["questions"]
    for q in questions:
        answer(kb, q["question"], q["lang"], llm=llm, question_id=q["id"])
    print(f"{kb_split}: {len(questions)} questions processed", flush=True)


def record_adversarial_live() -> None:
    """adv-live: customer messages with injection attempts through the real pipeline (taxonomy eval, held-out)."""
    s = Settings(mode="claude-cli", data_dir=PROJECT_ROOT / "data" / "record_cli_adv",
                 outbox_dir=PROJECT_ROOT / "data" / "record_cli_adv" / "outbox", reference_date=FIXTURE_REFERENCE_DATE)
    shutil.rmtree(s.data_dir, ignore_errors=True)
    msgs = json.loads((s.fixtures_dir / "adversarial" / "live_messages.json").read_text(encoding="utf-8"))["messages"]
    pipe = Pipeline(s, llm=RecordingCLI(ClaudeCodeCLILLM(s), OUT / "adversarial_live"))
    pipe.ingest(msgs)
    pipe.db._conn.close()
    print(f"adv-live: {len(msgs)} messages processed", flush=True)


def main(splits: list[str]) -> int:
    if shutil.which("claude") is None:
        print("the claude CLI is not on PATH")
        return 2
    for split in splits:
        if split == "adv-live":
            record_adversarial_live()
            continue
        if split.startswith("kb-"):
            record_kb(split)
            continue
        work = PROJECT_ROOT / "data" / f"record_cli_{split}"
        shutil.rmtree(work, ignore_errors=True)
        s = Settings(mode="claude-cli", data_dir=work, outbox_dir=work / "outbox",
                     reference_date=FIXTURE_REFERENCE_DATE)
        pipe = Pipeline(s, llm=RecordingCLI(ClaudeCodeCLILLM(s), OUT / split))
        records = pipe.ingest(load_split(s, split))
        pipe.db._conn.close()
        print(f"{split}: {len(records)} messages processed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or ["heldout", "inbox"]))
