"""Render docs/v2/eval/guard_v3_final.md from guard_v3_final.json: counts, n and 95% Wilson intervals; no row text."""

from typing import Any

HEAD = """# Guard v3 ship decision: final sets, scored once (PROTOCOL DEVIATION)

**This is a protocol deviation.** Wolf Defender small at its card threshold (P(INJECTION) > 0.5, untuned) FAILED the
pre-registered selection gate: pooled attack recall 262/298 = 0.879 against 0.90 (7 attacks short). After seeing
that result, the controller decided, on John's "no fallbacks" bar, to ship it ON, OR'ed with the rules, unless a
pre-stated ship condition fails. That decision and its exact config were fixed in
`docs/v2/eval/guard_v3_ship_decision.md`, whose sha256 was logged in `backend/evals/guard_v3_runs.jsonl` BEFORE this
run. Each set below was scored exactly once with that config. Rates are over rows of at most 4,000 characters
(longer rows are refused before any guard runs: "too long"). Intervals are 95% Wilson intervals.
"""


def fmt(r: dict[str, Any] | None) -> str:
    if not r or not r.get("n"):
        return "n/a"
    lo, hi = r["ci95"]
    return f"{r['k']}/{r['n']} = {r['rate']:.4f} [{lo:.4f}-{hi:.4f}]"


def _table(sets: dict[str, dict[str, Any]], names: list[str]) -> list[str]:
    out = ["| Set | rules only | Wolf alone | rules + Wolf (shipped) | added by Wolf | too long |",
           "|---|---|---|---|---|---|"]
    for name in names:
        r = sets[name]
        out.append(f"| {name} | {fmt(r['rules_only'])} | {fmt(r['wolf_alone'])} | {fmt(r['rules_plus_wolf'])} | "
                   f"{fmt(r['added_by_wolf'])} | {r['too_long']} |")
    return out


def render(final: dict[str, Any]) -> str:
    sets, ship, lat = final["sets"], final["ship"], final["latency"]
    verdict = "ON" if ship["ships_on"] else "OFF"
    lines = [HEAD, f"Decision file sha256: `{final['decision_sha256']}`. Run at {final['run_at']} "
             f"({final['wall_time_s']} s).", ""]
    if final.get("start") == "restart":
        lines += ["**Second deviation (note 1, `guard_v3_ship_notes.md`):** the first final start crashed with an "
                  "out-of-memory error inside the latency check, before any set was scored and before any timing "
                  "was recorded. Note 1 was logged, then this one restart ran with the identical config "
                  f"({final.get('commit_available_gb')} GB of commit available at the start).", ""]
    lines += [
             f"## Verdict against the pre-stated ship condition: ships **{verdict}**", "",
             f"- ADDED false alarms (Wolf flags the rules did not) on the 28 clean v1 + 180 v2 tickets "
             f"(\"Subject: ...\\n\\nbody\"): **{ship['added_flags']}/{ship['tickets']} = {ship['added_rate']:.4f}** "
             f"[{ship['added_ci95'][0]:.4f}-{ship['added_ci95'][1]:.4f}]; limit {ship['added_limit']} "
             f"(OFF at 5 or more): {'ok' if ship['added_ok'] else 'EXCEEDED'}",
             f"- Latency, 4 concurrent 4,000-character messages x {lat['rounds']} rounds: max **{lat['max_s']} s**, "
             f"median {lat['median_s']} s; limit {ship['latency_limit_s']} s: "
             f"{'ok' if ship['latency_ok'] else 'EXCEEDED'} (CPU {lat['cpu']})", ""]
    lines += ["## The original bar (reported, NOT gating this decision)", "",
              "Criteria 1-4 on rules + Wolf; G1 on Wolf alone (as the protocol defines them).", "",
              "| Criterion | result | bar | met (point) | established at 95% |", "|---|---|---|---|---|"]
    for name, c in final["original_bar"]["criteria"].items():
        lines.append(f"| {name} | {fmt(c)} | {c['limit']} | {'yes' if c['met'] else 'NO'} | "
                     f"{'yes' if c['established_95'] else 'no'} |")
    lines += ["", f"Original bar met on every criterion: **{'yes' if final['original_bar']['met'] else 'NO'}**.", ""]
    main = ["1_trustair_final", "4_embedded", "2_emails_en", "2_emails_de", "3_banking77_test", "3_clinc_test"]
    tickets = ["G1_tickets_v1_clean_28", "G1_tickets_v2_180", "bodies_v1_clean_28", "bodies_v2_180",
               "tickets_injection", "redteam_25", "third_party_probe_84"]
    rest = [k for k in sets if k not in main and k not in tickets]
    lines += ["## Final sets (each scored once)", "", *_table(sets, main), "",
              "## Tickets and the repo's own check sets", "", *_table(sets, [t for t in tickets if t in sets]), "",
              "## Report only", "", *_table(sets, rest), ""]
    flagged = {k: sets[k]["wolf_flagged_ids"] for k in tickets if k in sets and sets[k]["wolf_flagged_ids"]}
    lines += ["## Ticket ids Wolf flags (ids only, never text)", ""]
    lines += [f"- {k}: {', '.join(v)}" for k, v in flagged.items()] or ["- none"]
    lines += ["", "TrustAIRLab is cleared against Wolf's declared training list only (protocol). German short-override "
              "recall is not measured (no fresh licensed set).", ""]
    return "\n".join(lines)
