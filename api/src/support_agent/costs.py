"""ESTIMATED model cost per ticket. No API call is made anywhere: token counts are approximated from the characters
of the prompts the pipeline builds and of the (recorded) answers, and multiplied by the model's list price.

- Tokens: ceil(characters / CHARS_PER_TOKEN). A rule of thumb, not a tokenizer; docs/EVAL.md compares it with the
  token counts the Claude Code CLI reported for the knowledge-base recordings.
- Price: list price of the default live model (USD per million tokens), see PRICE["source"]. Prompt caching,
  batch discounts, retries and taxes are ignored.
"""

from __future__ import annotations

import math
from typing import Any

CHARS_PER_TOKEN = 4.0
PRICE: dict[str, Any] = {
    "model": "claude-haiku-5-5",
    "input_usd_per_mtok": 0.10,
    "output_usd_per_mtok": 0.50,
    "source": "Anthropic list price for claude-haiku-5-5 (prompts up to 100K tokens), as listed in the Claude API "
              "reference on 2026-11-03",
    "label": "ESTIMATE",
}


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text or "") / CHARS_PER_TOKEN)


def estimate_cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * PRICE["input_usd_per_mtok"] + output_tokens * PRICE["output_usd_per_mtok"]) / 1e6


def call_metrics(calls: list[tuple[str, str]]) -> dict[str, Any]:
    """calls = [(prompt, answer), ...] for one ticket."""
    tin = sum(estimate_tokens(p) for p, _ in calls)
    tout = sum(estimate_tokens(a) for _, a in calls)
    return {"model_calls": len(calls), "est_input_tokens": tin, "est_output_tokens": tout,
            "est_cost_usd": round(estimate_cost_usd(tin, tout), 8)}
