"""Spend known before the ledger existed. Seeds a new ledger (`python -m support_v2.spend --init` only).

Sources (measured: token usage x list price, written by v1's SpendMeter): `data/live_eval_spend.json` (v1
`eval_modes --live`; that file is cleared at each run, so it holds the last run only: a lower bound) and
`data/v2_live_spend.json` (v1 `eval_v2 --live`, the 180-ticket held-out v2 set incl. the judge). Both runs:
2026-12-03, README "Results". `max_cost_usd` here is v1's own cap, not a `--max-cost`.
"""

from typing import Any

LIFETIME_CAP_USD = 10.0  # the project's original USD 10 total; only John may change it (edit ledger.json)

HISTORY: tuple[dict[str, Any], ...] = (
    {
        "date": "2026-12-03",
        "run": "v1 eval_modes --live (78 tickets x 2 flows)",
        "estimate_usd": None,
        "max_cost_usd": 1.0,
        "actual_usd": 0.087476,
        "johns_ok": None,
        "status": "history",
        "note": (
            "before the ledger; max_cost is v1's own cap, not a --max-cost; source data/live_eval_spend.json, "
            "which v1 clears at each run, so this is the last run only (a lower bound)"
        ),
    },
    {
        "date": "2026-12-03",
        "run": "v1 eval_v2 --live (180 tickets x 2 flows x 3 runs + judge)",
        "estimate_usd": None,
        "max_cost_usd": 8.0,
        "actual_usd": 2.020809,
        "johns_ok": None,
        "status": "history",
        "note": (
            "before the ledger; max_cost is v1's own cap (SUPPORT_AGENT_V2_SPEND_CAP_USD), not a --max-cost; "
            "source data/v2_live_spend.json"
        ),
    },
)
