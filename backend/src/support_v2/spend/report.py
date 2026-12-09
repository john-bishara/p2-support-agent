"""SPEND.md: a human-readable view of data/spend/ledger.json. Generated; never edited by hand."""

from typing import Any


def _usd(value: Any) -> str:
    return "-" if value is None else f"{float(value):.4f}"


def _ok(value: Any) -> str:
    return "-" if value is None else ("yes" if value else "no")


def render(data: dict[str, Any]) -> str:
    runs = data["runs"]
    spent = sum(float(r.get("actual_usd") or 0) + float(r.get("reserved_usd") or 0) for r in runs)
    cap = float(data.get("lifetime_cap_usd", 0))
    v2 = sum(float(r.get("actual_usd") or 0) + float(r.get("reserved_usd") or 0) for r in runs
             if r.get("status") != "history")
    lines = [
        "# Spend (real Anthropic API money)",
        "",
        "Generated from data/spend/ledger.json by `support_v2.spend` after every paid run. Do not edit by hand.",
        "Every paid run needs `--max-cost`, John's typed OK, and a row here. Amounts are USD, measured from the",
        "token usage the API reported x list price; a call that never reported usage counts at its worst case.",
        "",
        f"- **Total spent (incl. held):** at least USD {spent:.4f} (v1's eval_modes file kept only its last run)",
        f"- **v1 (before the ledger):** USD {spent - v2:.4f}; **v2 paid runs:** USD {v2:.4f}",
        f"- **Lifetime cap:** USD {cap:.2f} (only John may raise it)",
        f"- **Left under the cap:** USD {max(cap - spent, 0):.4f}",
        "",
        "Held = worst cases reserved by calls that have not settled (a crashed run keeps them until John closes it",
        "with `python -m support_v2.spend --close <id> --actual <usd>`). History rows show v1's own cap, not a",
        "--max-cost.",
        "",
        "| # | Date | Run | Estimate | --max-cost | Actual | Held | John's OK | Status | Note |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        note = str(r.get("note") or "").replace("|", "/")
        lines.append(
            f"| {r.get('id', '')} | {str(r.get('date', ''))[:10]} | {r.get('run', '')} | {_usd(r.get('estimate_usd'))} "
            f"| {_usd(r.get('max_cost_usd'))} | {_usd(r.get('actual_usd'))} | {_usd(r.get('reserved_usd') or 0)} "
            f"| {_ok(r.get('johns_ok'))} "
            f"| {r.get('status', '')} | {note} |"
        )
    return "\n".join(lines) + "\n"
