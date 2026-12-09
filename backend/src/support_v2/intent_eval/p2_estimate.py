"""Offline cost estimate of paid run P2: the UNCHANGED v1 classify prompt on Banking77 test and CLINC150 test.

Each dataset row is rendered exactly as v1's `Pipeline.process` renders a ticket: `masked_text` with an empty
subject ("Subject: \\n\\n<text>", PII-masked with v1's known customer names), then
`f"{CLASSIFY_SYSTEM}\\n\\n### INPUT\\n{masked}"`, split into system + user as `AnthropicLLM` sends it. Input tokens
are estimated at 3 characters per token, which is NOT conservative: real v1 classify prompts measured 1.09-1.41x
that (p2_design applies the 1.41 correction). Output tokens come from v1's recorded classify answers. This first
estimate (Banking77 + CLINC test) is superseded by the P2 redesign in p2_design.py.
"""

import json
import math
import statistics
from pathlib import Path
from typing import Any

from support_agent import pii  # type: ignore[import-untyped, unused-ignore]
from support_agent.costs import PRICE  # type: ignore[import-untyped, unused-ignore]
from support_agent.llm import _split_prompt  # type: ignore[import-untyped, unused-ignore]
from support_agent.pipeline import CLASSIFY_SYSTEM  # type: ignore[import-untyped, unused-ignore]

CHARS_PER_TOKEN = 3
BATCH_DISCOUNT = 0.5
V1_MAX_TOKENS = 2000  # v1 AnthropicLLM default
SUGGESTED_MAX_TOKENS = 512  # above the largest recorded classify answer (see recorded_output_tokens)


def known_names(fixtures_dir: Path) -> list[str]:
    orders = json.loads((fixtures_dir / "orders.json").read_text(encoding="utf-8"))
    return sorted({o["customer"]["name"] for o in orders})


def render(text: str, known_names: list[str]) -> tuple[str, str]:
    masked = pii.mask(f"Subject: \n\n{text}", ["", *known_names])
    system, user = _split_prompt(f"{CLASSIFY_SYSTEM}\n\n### INPUT\n{masked}")
    return str(system), str(user)


def prompt_chars(texts: list[str], names: list[str]) -> list[int]:
    return [sum(map(len, render(t, names))) for t in texts]


def recorded_output_tokens(fixtures_dir: Path, model: str = str(PRICE["model"])) -> list[int]:
    """Output tokens of every recorded live classify answer of `model` (fixtures/llm_recordings/live)."""
    out = []
    for path in sorted((fixtures_dir / "llm_recordings" / "live").rglob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        cls = rec.get("classify")
        if rec.get("model") == model and isinstance(cls, dict) and cls.get("usage"):
            out.append(int(cls["usage"].get("output_tokens", 0)))
    return out


def price_usd(input_tokens: float, output_tokens: float) -> float:
    price_in, price_out = float(PRICE["input_usd_per_mtok"]), float(PRICE["output_usd_per_mtok"])
    return (input_tokens * price_in + output_tokens * price_out) / 1e6


def cost(chars_by_set: dict[str, list[int]], out_tokens_mean: float, out_tokens_high: float) -> dict[str, Any]:
    sets, n_all, in_all = {}, 0, 0
    for name, chars in chars_by_set.items():
        tokens = sum(math.ceil(c / CHARS_PER_TOKEN) for c in chars)
        sets[name] = {"n": len(chars), "prompt_chars": sum(chars), "input_tokens": tokens,
                      "standard_usd": round(price_usd(tokens, len(chars) * out_tokens_mean), 4)}
        n_all, in_all = n_all + len(chars), in_all + tokens
    std, high = price_usd(in_all, n_all * out_tokens_mean), price_usd(in_all, n_all * out_tokens_high)
    return {"sets": sets, "total": {
        "n": n_all, "input_tokens": in_all, "output_tokens_mean_basis": round(n_all * out_tokens_mean),
        "standard_usd": std, "batch_usd": std * BATCH_DISCOUNT,
        "standard_usd_high": high, "batch_usd_high": high * BATCH_DISCOUNT,
        "batch_worst_case_usd": {str(mt): price_usd(in_all, n_all * mt) * BATCH_DISCOUNT
                                 for mt in (V1_MAX_TOKENS, SUGGESTED_MAX_TOKENS)},
    }}


def estimate(test_texts: dict[str, list[str]], fixtures_dir: Path) -> dict[str, Any]:
    names = known_names(fixtures_dir)
    outs = sorted(recorded_output_tokens(fixtures_dir))
    mean, p95 = statistics.mean(outs), outs[int(0.95 * (len(outs) - 1))]
    result = cost({k: prompt_chars(v, names) for k, v in test_texts.items()}, mean, float(p95))
    result["basis"] = {
        "prompt": "v1 CLASSIFY_SYSTEM + masked 'Subject: \\n\\n<row text>' (empty subject), unchanged",
        "chars_per_token": CHARS_PER_TOKEN, "price": {k: PRICE[k] for k in ("model", "input_usd_per_mtok",
                                                                             "output_usd_per_mtok")},
        "batch_discount": BATCH_DISCOUNT,
        "recorded_classify_output_tokens": {"n": len(outs), "mean": round(mean, 1), "median": outs[len(outs) // 2],
                                            "p95": p95, "max": outs[-1]},
        "high": "output at the recorded p95 per call",
    }
    return result
