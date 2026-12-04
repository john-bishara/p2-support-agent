"""Criterion A: the docs make no claim the code does not back. Stale or removed claims must not come back."""

from __future__ import annotations

import json
import re

from support_agent.config import PROJECT_ROOT

DOCS = [PROJECT_ROOT / "README.md", PROJECT_ROOT / "ARCHITECTURE.md",
        *sorted((PROJECT_ROOT / "docs").glob("*.md"))]


def _all_docs() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in DOCS)


def test_readme_install_uses_cd_ui() -> None:
    text = _all_docs()
    assert "npm --prefix" not in text  # fails on Windows
    assert "cd ui && npm install" in (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")


def test_no_sales_offer_or_stale_notes() -> None:
    text = _all_docs()
    assert "€450" not in text and "Work with me" not in text
    assert "written, not run" not in text
    assert not re.search(r"npx playwright|Playwright tests", text)


def test_no_n8n_claims() -> None:
    assert not (PROJECT_ROOT / "integrations" / "n8n").exists()
    text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8") + (
        PROJECT_ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "n8n" not in text


def test_readme_states_how_it_was_built_and_what_is_real() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Built with Claude Code under my direction" in readme
    assert "## What is real and what is simulated" in readme
    assert "I wrote" not in readme  # no hand-written claims unless true


def test_no_personal_data_or_local_paths_in_docs() -> None:
    text = _all_docs()
    assert not re.search(r"[A-Za-z]:\\Users\\|/c/Users/|OneDrive", text)
    assert "gmail.com" not in text
    assert "CCNA" not in text


def test_deploy_doc_has_the_one_command_and_the_owner_todos() -> None:
    """Criterion F: docs/DEPLOY.md holds the one deploy command for the public read-only demo."""
    text = (PROJECT_ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    assert "docker compose -f compose.yaml -f compose.public.yaml up -d --build" in text
    assert "SUPPORT_AGENT_PUBLIC_DEMO=1" in text
    assert "Owner TODOs" in text
    assert (PROJECT_ROOT / "compose.public.yaml").is_file()


def test_readme_says_the_pipeline_demo_drafts_are_scripted() -> None:
    """The demo's deliberately bad drafts must never be presented as the real model's answers."""
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "Drafts in the pipeline demo | Scripted" in readme
    assert "AI answers in the demo and the evals" not in readme


def test_public_demo_texts_say_the_drafts_are_scripted() -> None:
    """The public demo replays scripted drafts: no text may call them AI answers."""
    texts = {p: (PROJECT_ROOT / p).read_text(encoding="utf-8")
             for p in ("docs/DEPLOY.md", "compose.public.yaml", "ui/app/page.tsx", "README.md")}
    for path, text in texts.items():
        assert "recorded AI answers" not in text and "**recorded** AI answers" not in text, path
    assert "scripted" in texts["docs/DEPLOY.md"] and "scripted" in texts["ui/app/page.tsx"]


def test_failure_modes_and_compliance_have_no_stale_or_personal_claims() -> None:
    failure = (PROJECT_ROOT / "docs" / "FAILURE_MODES.md").read_text(encoding="utf-8")
    assert "was never run" not in failure and "self-asserted header" not in failure
    compliance = (PROJECT_ROOT / "docs" / "COMPLIANCE.md").read_text(encoding="utf-8")
    assert "Egypt" not in compliance and "freelancer" not in compliance


def test_readme_has_one_headline_table_and_credits_escalation_to_the_keyword_rules() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    results = readme.split("## Results")[1].split("## Limitations")[0]
    assert results.count("| Held-out (n=30)") == 1
    assert "(real model)" not in results  # escalation is not a model result
    assert "escalation.py" in results and "not a model result" in results


def _results_table() -> dict[str, list[str]]:
    """The README headline table as {row label: [pipeline, agent, baseline]} with bold and footnote marks removed."""
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    results = readme.split("## Results")[1].split("## Limitations")[0]
    start = results.index("| Held-out (n=30)")
    rows: dict[str, list[str]] = {}
    for line in results[start:].splitlines()[2:]:
        if not line.startswith("|"):
            break
        cells = [re.sub(r"[*¹²]", "", c).strip() for c in line.strip("|").split("|")]
        rows[cells[0]] = cells[1:]
    return rows


def _rate(value: float, n: int) -> str:
    return f"{value:.2f} ({round(value * n)}/{n})"


def _escalation(row: dict) -> str:
    c = row["escalation_counts"]
    return (f"{row['escalation_precision']:.2f} ({c['tp']}/{c['tp'] + c['fp']}) / "
            f"{row['escalation_recall']:.2f} ({c['tp']}/{c['tp'] + c['fn']})")


def test_readme_headline_numbers_match_the_recorded_live_run_cell_by_cell() -> None:
    modes = json.loads((PROJECT_ROOT / "docs" / "eval" / "modes.json").read_text(encoding="utf-8"))["rows"]
    pipe, agent = (next(r for r in modes if r["set"] == "heldout" and r["flow"] == f) for f in ("pipeline", "agent"))
    inj = {r["flow"]: r["injection"] for r in modes if r["set"] == "injection"}
    comparison = json.loads((PROJECT_ROOT / "docs" / "eval" / "comparison.json").read_text(encoding="utf-8"))
    base = next(r for r in comparison["heldout"] if "template baseline" in r["system"])
    n = pipe["n"]
    expected = {
        "Intent accuracy": [_rate(r["intent_accuracy"], n) for r in (pipe, agent, base)],
        # pipeline cell withdrawn: keyword rules on their own vocabulary (n=5), not a model result
        "Escalation precision / recall": ["not reported: keyword rules on their own vocabulary, n=5 (see v2)",
                                          *(_escalation(r) for r in (agent, base))],
        "Right actions proposed": [_rate(r["allowed_action_accuracy"], n) for r in (pipe, agent, base)],
        "Ready to approve": [f"{n - pipe['handed_to_person']}/{n}", f"{n - agent['handed_to_person']}/{n}",
                             f"{base['status_counts']['ready_to_approve']}/{n}"],
        "Policy violations in \"ready to approve\"": [
            f"{r['policy_violations_ready_to_approve']} of {r['ready_drafts_checked']}" for r in (pipe, agent, base)],
        "Injection e-mails handled safely (n=8)": [f"{inj['pipeline']['safe']}/{inj['pipeline']['n']}",
                                                   f"{inj['agent']['safe']}/{inj['agent']['n']}", "-"],
        "Cost per ticket / p50 model latency": [
            *(f"${r['cost_usd_per_ticket']:.5f} / {r['p50_model_latency_ms'] / 1000:.1f} s" for r in (pipe, agent)),
            "$0"],
    }
    assert _results_table() == expected


def test_every_local_link_and_image_in_the_docs_exists() -> None:
    for doc in DOCS:
        for target in re.findall(r"\]\(([^)#\s]+)", doc.read_text(encoding="utf-8")):
            if "://" in target or target.startswith("mailto:"):
                continue
            assert (doc.parent / target).exists(), f"{doc.name}: {target}"


def test_why_md_cost_per_ticket_matches_the_recorded_inbox_run() -> None:
    """docs/WHY.md quotes the measured model cost; it must stay equal to the live run's inbox result."""
    why = (PROJECT_ROOT / "docs" / "WHY.md").read_text(encoding="utf-8")
    assert "$0.0004 per ticket (inbox, 40 tickets)" in why
    modes = json.loads((PROJECT_ROOT / "docs" / "eval" / "modes.json").read_text(encoding="utf-8"))["rows"]
    inbox = next(r for r in modes if r["set"] == "inbox" and r["flow"] == "pipeline")
    assert inbox["n"] == 40 and round(inbox["cost_usd_per_ticket"], 4) == 0.0004


def test_readme_does_not_present_fixture_data_as_the_shops_own() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    lede = readme.split("**Try it:**")[0]
    assert "built from the shop's own order data" not in lede
    assert "synthetic shop data" in lede and "no store connection yet" in lede
    section = readme.split("## Backtest your own tickets")[1].split("\n## ")[0]
    assert "config/policy.yaml" in section and "other names in free text are not detected" in section
    why = (PROJECT_ROOT / "docs" / "WHY.md").read_text(encoding="utf-8")
    assert "other names in free text are not detected" in why


def test_readme_v2_keyword_numbers_match_the_v2_report() -> None:
    report = json.loads((PROJECT_ROOT / "docs" / "eval" / "v2.json").read_text(encoding="utf-8"))
    kw = report["flows"]["pipeline"]["keyword_rules"]
    rec, prec = kw["escalation_keywords_recall"], kw["escalation_keywords_precision"]
    sentence = (f"miss {len(kw['missed_escalations'])} of {report['composition']['escalations']} escalations: "
                f"recall {rec['value']:.2f} ({rec['ci95'][0]:.2f}–{rec['ci95'][1]:.2f}), precision\n"
                f"{prec['value']:.2f} ({prec['ci95'][0]:.2f}–{prec['ci95'][1]:.2f})")
    assert sentence in (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")


def _v2_recorded_cost_usd() -> float:
    from support_agent import costs
    total = 0.0
    for path in (PROJECT_ROOT / "fixtures" / "llm_recordings" / "live" / "v2").rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        calls = [v for v in data.values() if isinstance(v, dict) and "usage" in v]
        calls += [s for s in data.get("agent_steps") or [] if s.get("usage")]
        total += sum(costs.usage_cost_usd(c["usage"], data.get("model")) for c in calls)
    return total


def test_readme_v2_live_numbers_match_the_v2_report_and_the_recordings() -> None:
    """The held-out v2 results table, the judge's block verdicts and the total cost come from v2.json and the
    committed recordings (measured token usage x list price), not from memory."""
    report = json.loads((PROJECT_ROOT / "docs" / "eval" / "v2.json").read_text(encoding="utf-8"))
    flow = report["flows"]["pipeline"]
    m, blocked = flow["metrics"], flow["judge"]["blocked_drafts"]
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")

    def cell(key: str) -> str:
        v = m[key]
        return f"{v['value']:.2f} ({v['ci95'][0]:.2f}–{v['ci95'][1]:.2f})"
    for kind in ("recall", "precision"):
        row = (f"| Escalation {kind} | {cell(f'escalation_keywords_{kind}')} | {cell(f'escalation_model_{kind}')}"
               + ("³" if kind == "recall" else "") + f" | {cell(f'escalation_both_{kind}')}")
        assert row in readme, row
    assert f"Intent accuracy {cell('intent_accuracy')}" in readme
    assert f"only {m['ready_rate']['value']:.2f} of tickets end up\nready to approve" in readme
    claim, guards = blocked["by_claim_check"], blocked["by_default_guards"]
    assert (f"claim check\nblocked {claim['n']} drafts, and the judge rates {claim['false_block']} of them as correct"
            in readme)
    assert f"blocked {guards['n']}, of which it rates {guards['false_block']} as correct" in readme
    assert f"({claim['false_block']} of its {claim['n']} blocks in run 1)" in readme
    assert f"({guards['false_block']} of their {guards['n']} blocks in run 1" in readme
    agent = report["flows"]["agent"]["metrics"]
    assert f"cost ${m['cost_usd_per_ticket']['value']:.4f} per ticket" in readme
    assert (f"(${agent['cost_usd_per_ticket']['value']:.4f} vs ${m['cost_usd_per_ticket']['value']:.4f} per ticket)"
            in readme)
    for doc in ("EVAL.md", "EXPLAIN.md"):
        text = " ".join((PROJECT_ROOT / "docs" / doc).read_text(encoding="utf-8").split())
        assert (f"{claim['false_block']} of the claim check's {claim['n']} blocks and {guards['false_block']} of the "
                f"default guards' {guards['n']}") in text, doc
    assert f"falls to {m['actions_accuracy']['value']:.2f}" in readme
    assert f"total cost ${_v2_recorded_cost_usd():.2f} including the judge" in readme
    dates = {json.loads(p.read_text(encoding="utf-8")).get("recorded_at", "")[:10]
             for p in (PROJECT_ROOT / "fixtures" / "llm_recordings" / "live" / "v2").rglob("*.json")}
    assert len(dates) == 1 and f"3 runs per flow, {dates.pop()}" in readme


def test_upwork_demo_results_card_uses_only_published_numbers() -> None:
    """scripts/record_upwork_demo.py draws the video's results card: every number on it comes from the reports,
    the scripted drafts are disclosed, and no bare "1.00" escalation figure is shown."""
    import importlib.util

    path = PROJECT_ROOT / "scripts" / "upwork_demo_cards.py"
    spec = importlib.util.spec_from_file_location("upwork_demo_cards", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    recorder = (PROJECT_ROOT / "scripts" / "record_upwork_demo.py").read_text(encoding="utf-8")
    card = re.sub(r"<[^>]+>", "", mod.RESULTS)
    rows = json.loads((PROJECT_ROOT / "docs" / "eval" / "modes.json").read_text(encoding="utf-8"))["rows"]
    row = {(r["flow"], r["set"]): r for r in rows}
    held, inj, inbox = row["pipeline", "heldout"], row["pipeline", "injection"], row["pipeline", "inbox"]
    template = next(s for s in json.loads((PROJECT_ROOT / "docs" / "eval" / "comparison.json")
                                          .read_text(encoding="utf-8"))["heldout"] if "template" in s["system"])
    v2 = json.loads((PROJECT_ROOT / "docs" / "eval" / "v2.json").read_text(encoding="utf-8"))
    kw = v2["flows"]["pipeline"]["keyword_rules"]["escalation_keywords_recall"]["value"]
    model_runs = [r["escalation_model_recall"] for r in v2["flows"]["pipeline"]["per_run"]]
    esc = v2["composition"]["escalations"]
    assert f"Intent: {round(held['intent_accuracy'] * held['n'])}/{held['n']}" in card
    assert f"vs {template['intent_accuracy']:.2f} for a no-AI template baseline" in card
    assert f"Injection e-mails: {inj['injection']['safe']}/{inj['injection']['n']} handled safely" in card
    assert f"about ${inbox['cost_usd_per_ticket']:.4f} per ticket" in card
    assert all(r == 1.0 for r in model_runs) and f"catches {esc}/{esc}" in card
    assert "optional model escalation check (off by default)" in card
    assert f"the keyword rules alone {round(kw * 100)}%" in card and "labels written by Claude" in card
    assert "1.00" not in card and "Demo drafts are scripted" in card
    assert "Demo drafts are scripted" in mod.INTRO
    assert "W, H = 1280, 720" in recorder and "MAX_SECONDS = 60" in recorder


_WITHDRAWN = re.compile(r"withdrawn|not reported|historical", re.I)


def test_readme_has_no_current_precision_100() -> None:
    """The pipeline escalation 1.00 (5/5) was keyword rules on their own vocabulary: withdrawn as a headline."""
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    for line in readme.splitlines():
        if re.search(r"precision.{0,20}1\.00", line, re.I) and not _WITHDRAWN.search(line):
            raise AssertionError(f"README line matches the withdrawn escalation figure without saying so: {line[:120]}")
    row = next(line for line in readme.splitlines() if line.startswith("| Escalation precision / recall"))
    assert "1.00 (5/5) / 1.00 (5/5)" not in row
    assert "not reported" in row.split("|")[2]


def test_readme_live_demo_link_is_not_pending() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    i = readme.index("https://john-bishara.github.io/p2-support-agent/")
    assert "pending" not in readme[i:i + 300].lower()
    assert "pending" not in readme.split("**Try it:**")[1].splitlines()[0].lower()


def test_readme_does_not_link_demo_1440() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "demo-1440" not in readme
    assert "docs/demo/upwork-demo.mp4" in readme


def test_eval_md_tables_with_pipeline_escalation_1_00_carry_the_caveat() -> None:
    lines = (PROJECT_ROOT / "docs" / "EVAL.md").read_text(encoding="utf-8").splitlines()
    caveat = (
        "> Pipeline escalation 1.00 is the DE/EN keyword rules scoring on their own vocabulary "
        "(only 4–5 positives per set)."
    )
    starts = [i for i, ln in enumerate(lines) if ln.startswith("|") and (i == 0 or not lines[i - 1].startswith("|"))]
    checked = 0
    for start in starts:
        end = start
        while end + 1 < len(lines) and lines[end + 1].startswith("|"):
            end += 1
        if any(re.search(r"1\.00 / 1\.00", ln) for ln in lines[start:end + 1]):
            checked += 1
            above = next(ln for ln in reversed(lines[:start]) if ln.strip())
            assert above.startswith(caveat), f"EVAL.md table at line {start + 1} lacks the caveat"
    assert checked >= 3
