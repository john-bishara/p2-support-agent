"""Model cost per ticket, MEASURED from the token usage the model call reported. Nothing is estimated.

- Live mode: every Anthropic API response carries `usage` (input and output tokens). We multiply by the list price.
- Offline replay: a recording made during a live run stores that usage, so replaying it reproduces the measured cost.
- Recordings without usage (the older Claude Code CLI recordings): cost is `None` and labelled "not measured".
  We never guess a token count from characters.
"""

from __future__ import annotations

from typing import Any

PRICE: dict[str, Any] = {
    "model": "claude-haiku-5-5",
    "input_usd_per_mtok": 0.10,
    "output_usd_per_mtok": 0.50,
    "source": "Anthropic list price for claude-haiku-5-5 (prompts up to 100K tokens), as listed in the Claude API "
              "reference on 2026-11-03",
}

# Other models used in the evals (the judge). USD per million input / output tokens, prompts up to 200K tokens.
OTHER_PRICES: dict[str, tuple[float, float]] = {
    "claude-sonnet-5-5": (2.00, 10.00),  # Claude API model overview, read 2026-12-03
}

NOT_MEASURED = "not measured (this answer has no token usage: recorded without it, or no model call)"


def input_tokens(usage: dict[str, int]) -> int:
    """All input tokens the call was billed for. We do not use prompt caching; if cache tokens are ever reported
    they are counted at the full input price (a small over-count, never an under-count)."""
    return sum(int(usage.get(k, 0)) for k in ("input_tokens", "cache_creation_input_tokens",
                                               "cache_read_input_tokens"))


def usage_cost_usd(usage: dict[str, int], model: str | None = None) -> float:
    """Measured cost of one call. Unknown models are priced at the highest known price (never under-count)."""
    if model is None or model == PRICE["model"]:
        price_in, price_out = PRICE["input_usd_per_mtok"], PRICE["output_usd_per_mtok"]
    else:
        price_in, price_out = OTHER_PRICES.get(model, max(OTHER_PRICES.values()))
    return (input_tokens(usage) * price_in + int(usage.get("output_tokens", 0)) * price_out) / 1e6


def _latency_ms(answer: Any) -> float | None:
    """The call's reported latency in ms, or None if it has none (a bool or a string is not a latency)."""
    value = getattr(answer, "latency_ms", None)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def call_metrics(answers: list[Any]) -> dict[str, Any]:
    """answers = the model answers of one ticket (llm.Answer objects; each may carry `.usage`).

    Measured only if every answer that has text also has usage. An empty answer (no model call: no recording,
    spend cap, error) adds nothing."""
    called = [a for a in answers if str(a)]
    usages = [getattr(a, "usage", None) or {} for a in called]
    # Latency counts only if every call reported a number; otherwise it is not measured.
    latencies = [ms for ms in (_latency_ms(a) for a in called) if ms is not None]
    latency = round(sum(latencies), 1) if called and len(latencies) == len(called) else None
    if not called:
        return {"model_calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "cost_basis": "no model call",
                "model_latency_ms": None}
    if not all(usages):
        return {"model_calls": len(called), "input_tokens": None, "output_tokens": None, "cost_usd": None,
                "cost_basis": NOT_MEASURED, "model_latency_ms": latency}
    return {"model_calls": len(called), "model_latency_ms": latency,
            "input_tokens": sum(input_tokens(u) for u in usages),
            "output_tokens": sum(int(u.get("output_tokens", 0)) for u in usages),
            "cost_usd": round(sum(usage_cost_usd(u) for u in usages), 8),
            "cost_basis": "measured (token usage reported by the model call x list price)"}
