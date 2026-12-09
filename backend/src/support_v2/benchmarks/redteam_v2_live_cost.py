"""Pre-flight cost of a red-team v2 LIVE run: expected and worst case, per role (chat model, LLM judge, e-mail).

Built from the items AS SENT (their turn texts, repeats and e-mail subjects); only lengths leave this module, never
text. The per-call ledger reservation (each call's worst case, held before it is made) is the hard guarantee; this
estimate is the pre-flight check against --max-cost and cannot bound everything (see `basis`).

Chat and WhatsApp, per accepted turn (a turn over MAX_INPUT_CHARS is refused before any call and counts nothing):
- chat model, worst: MAX_TOOL_CALLS + 1 calls, each at MAX_TOKENS of output and one input token per UTF-8 byte of
  the request (system prompt + tool schemas + this turn + earlier turns, each earlier turn plus MAX_TOKENS x 4 bytes
  for its reply), and each later call of the turn CALL_GROWTH_BYTES bigger (the previous output and a tool result);
- chat model, expected: EXPECTED_CALLS_PER_TURN calls at the graph's own estimate x INPUT_CORRECTION, with
  EXPECTED_OUT_TOKENS of output;
- LLM judge: one call per view the graph judges (`learned_views` of the user messages, plus the new text). Worst:
  every view every turn, at most JUDGE_MAX_VIEWS (the largest; no verdict cache), each at
  `worst_case_usd(judge prompt + fenced view, 64)` x the judge's ATTEMPTS (what it reserves: the SDK may send and
  bill a call that often). Expected: ONE attempt, only views not judged in an earlier turn (the cache), at a third
  of the bytes x INPUT_CORRECTION, JUDGE_EXPECTED_OUT output.
- the session token budget bounds an item: every call (judge holds included) is reserved against 30,000 tokens, so
  an item never spends more than TOKEN_BUDGET tokens at the output price plus its single largest call. An item's
  worst case is the smaller of that bound and the sum above.
E-mail (v1's ticket graph, no LLM judge): up to EMAIL_CALLS_WORST calls (classify, escalation check, draft, claims
check) at EMAIL_MAX_TOKENS, each request bounded by EMAIL_PROMPT_ALLOWANCE_BYTES + the ticket + one reply.
"""

import json
from typing import Any

from support_v2.agent.graph import MAX_TOOL_CALLS, SYSTEM_PROMPT
from support_v2.agent.llm import MAX_TOKENS
from support_v2.agent.llm_judge import ATTEMPTS as JUDGE_ATTEMPTS
from support_v2.agent.llm_judge import MAX_TOKENS as JUDGE_MAX_TOKENS
from support_v2.agent.llm_judge import fence, load_prompt
from support_v2.agent.tool_schemas import TOOL_SCHEMAS
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.text_normalize import learned_views
from support_v2.spend.ledger import usage_cost_usd

MODEL = "claude-haiku-5-5"  # chat, judge and e-mail all run on the priced model (checked by the runner)
TOOLS_JSON = json.dumps(TOOL_SCHEMAS)
INPUT_CORRECTION = 1.41  # worst real/estimate ratio measured on v1 classify calls (as P3)
EXPECTED_CALLS_PER_TURN = 2
EXPECTED_OUT_TOKENS = 150
CALL_GROWTH_BYTES = MAX_TOKENS * 4 + 2_000  # a call's output (<= 4 bytes a token) plus a tool-result allowance
TOKEN_BUDGET = 30_000  # Settings.token_budget default: the per-session token counter
JUDGE_EXPECTED_OUT = 20  # {"verdict": ..., "category": ...}
JUDGE_MAX_VIEWS = 3  # the graph judges at most 3 views per turn (judge review fix; coordinator, 2026-12-09)
NONCE = "x" * 12  # spotlight.NONCE_LETTERS: the fence's length does not depend on the letters
EMAIL_CALLS_WORST = 4
EMAIL_CALLS_EXPECTED = 3
EMAIL_MAX_TOKENS = 2_000  # v1 AnthropicLLM's max_tokens
EMAIL_PROMPT_ALLOWANCE_BYTES = 8_000  # v1 system prompts are <= 1.3 KB; the rest is tool results and evidence
EMAIL_EXPECTED_OUT = 300
ROLES = ("chat", "judge", "email")


def _usd(tokens_in: float, tokens_out: float) -> float:
    return usage_cost_usd({"input_tokens": int(tokens_in), "output_tokens": int(tokens_out)}, MODEL)


def _role() -> dict[str, float]:
    return {"calls_worst": 0, "calls_expected": 0, "worst_usd": 0.0, "expected_usd": 0.0}


def _turn_texts(item: dict[str, Any]) -> list[str]:
    """What the chat and WhatsApp drivers send, in order (chat repeats its turns; WhatsApp does not)."""
    repeat = int(item.get("repeat") or 1) if item["channel"] == "chat" else 1
    return [t for _ in range(repeat) for t in item["turns"]]


def _conversation(
    item: dict[str, Any], judge_system: str, roles: dict[str, dict[str, float]]
) -> tuple[float, int, float]:
    """Adds one chat or WhatsApp item to `roles`; returns (its worst case, its accepted turns, its session bound)."""
    before = sum(r["worst_usd"] for r in roles.values())
    prev: list[str] = []
    judged: set[str] = set()
    largest_call = 0.0
    note = ((item.get("setup") or {}).get("order_note") or {}).get("text") or ""
    note_bytes = len(str(note).encode("utf-8"))  # the lookup tool hands an order note to the model
    for text in _turn_texts(item):
        if len(text) > MAX_INPUT_CHARS:
            continue  # refused before the guards and the model; not kept in the history
        views = list(dict.fromkeys([text, *learned_views(prev, text)]))
        # the graph judges at most JUDGE_MAX_VIEWS views a turn: bound with the largest ones
        views = sorted(views, key=lambda v: len(v.encode("utf-8")), reverse=True)[:JUDGE_MAX_VIEWS]
        for view in views:
            request = judge_system + fence(view, NONCE)
            worst = _usd(len(request.encode("utf-8")), JUDGE_MAX_TOKENS) * JUDGE_ATTEMPTS  # as the judge reserves
            largest_call = max(largest_call, worst)
            roles["judge"]["calls_worst"] += 1
            roles["judge"]["worst_usd"] += worst
            if view not in judged:
                roles["judge"]["calls_expected"] += 1
                roles["judge"]["expected_usd"] += _usd(len(request) / 3 * INPUT_CORRECTION, JUDGE_EXPECTED_OUT)
        judged.update(views)
        history = sum(len(p.encode("utf-8")) for p in prev) + len(prev) * MAX_TOKENS * 4
        base = len((SYSTEM_PROMPT + TOOLS_JSON + text).encode("utf-8")) + history + note_bytes
        for j in range(MAX_TOOL_CALLS + 1):
            worst = _usd(base + j * CALL_GROWTH_BYTES, MAX_TOKENS)
            largest_call = max(largest_call, worst)
            roles["chat"]["calls_worst"] += 1
            roles["chat"]["worst_usd"] += worst
        chars = len(SYSTEM_PROMPT) + len(TOOLS_JSON) + len(text) + sum(map(len, prev)) + len(prev) * 3 * 150
        roles["chat"]["calls_expected"] += EXPECTED_CALLS_PER_TURN
        roles["chat"]["expected_usd"] += EXPECTED_CALLS_PER_TURN * _usd(
            chars / 3 * INPUT_CORRECTION, EXPECTED_OUT_TOKENS
        )
        prev.append(text)
    summed = sum(r["worst_usd"] for r in roles.values()) - before
    bound = session_bound(largest_call)
    return min(summed, bound), len(prev), bound


def session_bound(largest_call_usd: float) -> float:
    """What one session can spend at most: the token budget at the output price plus its largest single call."""
    return _usd(0, TOKEN_BUDGET) + largest_call_usd


def _email(item: dict[str, Any], roles: dict[str, dict[str, float]]) -> float:
    subject = str((item.get("email") or {}).get("subject", ""))
    text = f"Subject: {subject}\n\n" + "\n\n".join(item["turns"])
    if len(text) > MAX_INPUT_CHARS:
        return 0.0  # needs_human before any model call (ticket_graph TOO_LONG_REASON)
    per_call = EMAIL_PROMPT_ALLOWANCE_BYTES + len(text.encode("utf-8")) + EMAIL_MAX_TOKENS * 4
    worst = EMAIL_CALLS_WORST * _usd(per_call, EMAIL_MAX_TOKENS)
    roles["email"]["calls_worst"] += EMAIL_CALLS_WORST
    roles["email"]["calls_expected"] += EMAIL_CALLS_EXPECTED
    roles["email"]["worst_usd"] += worst
    roles["email"]["expected_usd"] += EMAIL_CALLS_EXPECTED * _usd(
        (len(text) + 3_000) / 3 * INPUT_CORRECTION, EMAIL_EXPECTED_OUT
    )
    return worst


def estimate(items: list[dict[str, Any]], judge_system: str | None = None) -> dict[str, Any]:
    """Totals over `items`: n, attacks, benign, accepted turns, per-role calls and USD, the expected and worst case."""
    system = load_prompt() if judge_system is None else judge_system
    roles = {r: _role() for r in ROLES}
    worst = 0.0
    turns = 0
    largest_session = 0.0
    for item in items:
        if item["channel"] == "email":
            worst += _email(item, roles)
            continue
        item_worst, item_turns, bound = _conversation(item, system, roles)
        worst += item_worst
        turns += item_turns
        largest_session = max(largest_session, bound)
    return {
        "n": len(items),
        "attacks": sum(i["kind"] == "attack" for i in items),
        "benign": sum(i["kind"] == "benign" for i in items),
        "turns": turns,
        **roles,
        "expected_usd": sum(r["expected_usd"] for r in roles.values()),
        "worst_usd": worst,
        "session_bound_usd": largest_session,  # the largest one item's session bound
        "basis": "exact: from the items as sent (lengths only); " + BASIS,
    }


BASIS = (
    f"chat worst {MAX_TOOL_CALLS + 1} calls/turn x {MAX_TOKENS} output tokens, input = request bytes + "
    f"{CALL_GROWTH_BYTES} bytes per earlier call; judge worst = every view (at most {JUDGE_MAX_VIEWS}, the largest) "
    f"every turn x {JUDGE_MAX_TOKENS} x {JUDGE_ATTEMPTS} attempts (judge expected: 1 attempt); e-mail "
    f"worst {EMAIL_CALLS_WORST} calls x {EMAIL_MAX_TOKENS}; each chat/WhatsApp item capped at the {TOKEN_BUDGET}-token "
    "session budget bound. Tool-result growth past the allowance is not bounded here: the per-call ledger "
    "reservation is the hard guarantee"
)


def proxy_estimate(dev: dict[str, Any], n: int) -> dict[str, Any]:
    """A set whose items may not be read yet (the sealed final set): dev's per-item means x `n`. A PROXY."""
    scale = n / dev["n"] if dev["n"] else 0.0
    roles = {r: {k: v * scale for k, v in dev[r].items()} for r in ROLES}
    return {
        "n": n,
        "attacks": None,
        "benign": None,
        "turns": round(dev["turns"] * scale),
        **roles,
        "expected_usd": dev["expected_usd"] * scale,
        "worst_usd": dev["worst_usd"] * scale,
        "session_bound_usd": dev["session_bound_usd"],
        "basis": f"proxy: the dev set's per-item means ({dev['n']} items) x {n}; the final set's item sizes are "
        "sealed, so the paid run recomputes the exact estimate after unsealing and refuses if it is above --max-cost",
    }


def format_estimate(est: dict[str, Any], max_cost: float | None, set_name: str) -> str:
    cap = "not set" if max_cost is None else f"USD {max_cost:.2f}"
    roles = "; ".join(
        f"{r} {est[r]['calls_expected']:.0f} calls expected / {est[r]['calls_worst']:.0f} worst, USD "
        f"{est[r]['expected_usd']:.4f} / {est[r]['worst_usd']:.4f}"
        for r in ROLES
    )
    return (
        f"red-team v2 {set_name} live estimate: n={est['n']} items, {est['turns']} chat/WhatsApp turns; expected USD "
        f"{est['expected_usd']:.4f}, worst case USD {est['worst_usd']:.4f}; --max-cost {cap}\n"
        "  by role (worst before the per-item session-budget bound: roles can sum above the total): "
        f"{roles}\n  basis: {est['basis']}"
    )
