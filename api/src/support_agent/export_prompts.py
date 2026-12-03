"""Export the exact (masked) prompts the pipeline would send for a message split.

Used to record held-out LLM outputs from the masked prompts only (the labels are never part of it):
`uv run --project api python -m support_agent.export_prompts heldout docs/eval/heldout_prompt_bundle.json`
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .config import Settings, load_settings
from .pipeline import CLASSIFY_SYSTEM, Pipeline


def load_split(settings: Settings, split: str) -> list[dict[str, Any]]:
    if split.startswith("heldout"):  # heldout, heldout_v2
        data: list[dict[str, Any]] = json.loads(
            (settings.fixtures_dir / split / "messages.json").read_text(encoding="utf-8"))
        return data
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((settings.fixtures_dir / "inbox").glob("msg-*.json"))]


def export_bundle(settings: Settings, split: str, out_path: Path) -> list[dict[str, Any]]:
    with tempfile.TemporaryDirectory() as tmp:
        pipe = Pipeline(settings.with_overrides(data_dir=Path(tmp) / "data", outbox_dir=Path(tmp) / "outbox"),
                        recordings=split)
        bundle = []
        for msg in load_split(settings, split):
            masked = pipe.masked_text(msg)
            tools = pipe.tool_calls(msg, masked)
            bundle.append({"message_id": msg["id"],
                           "classify_prompt": f"{CLASSIFY_SYSTEM}\n\n### INPUT\n{masked}",
                           "draft_prompt": pipe.draft_prompt(masked, tools)})
        pipe.db._conn.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bundle


def main() -> None:
    split = sys.argv[1] if len(sys.argv) > 1 else "heldout"
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("docs/eval/heldout_prompt_bundle.json")
    bundle = export_bundle(load_settings(), split, out)
    print(f"wrote {len(bundle)} prompt pairs to {out}")


if __name__ == "__main__":
    main()
