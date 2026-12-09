"""Exercise 11: fold one chat turn's WebSocket events into what the inspector shows (Python twin of reducer.ts).

Events are dicts `{"type": ..., "payload": ...}` in the order the server sent them. Return a dict with:
- "reply": the concatenated `payload["text"]` of every `token` event, in order;
- "cache_hit": True if any `cache_hit` event arrived;
- "cost_usd": the sum of `payload["cost_usd"]` over `done` events (only `done` carries a cost);
- "tools": the `payload["tool"]` of every `tool_result`, in order;
- "pii_counts": the `payload["counts"]` of a `guardrail_event` whose kind is "pii_masked" (else {}).
Unknown event types are ignored (never crash on them). Hint: one loop and an if/elif per type.
"""

from typing import Any


def fold_turn(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise one turn's events for the inspector panel."""
    raise NotImplementedError(
        "John: loop over events; append token text, set cache_hit, sum done.cost_usd, collect tools and pii counts"
    )
