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


def test_readme_headline_numbers_match_the_recorded_live_run() -> None:
    rows = json.loads((PROJECT_ROOT / "docs" / "eval" / "modes.json").read_text(encoding="utf-8"))["rows"]
    held = {r["flow"]: r for r in rows if r["set"] == "heldout"}
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    line = {name: next(t for t in readme.splitlines() if t.startswith(f"| {name}")) for name in
            ("Intent accuracy", "Escalation precision", "Right actions", "Policy violations", "Cost per ticket")}
    for flow, row in held.items():
        assert f"{row['intent_accuracy']:.2f}" in line["Intent accuracy"], flow
        assert f"{row['escalation_precision']:.2f}" in line["Escalation precision"], flow
        assert f"{row['allowed_action_accuracy']:.2f}" in line["Right actions"], flow
        assert f"0 of {row['ready_drafts_checked']}" in line["Policy violations"], flow
        assert f"${row['cost_usd_per_ticket']:.5f}" in line["Cost per ticket"], flow


def test_every_media_file_the_docs_link_exists() -> None:
    for link in re.findall(r"\((docs/media/[^)]+)\)", _all_docs()):
        assert (PROJECT_ROOT / link).is_file(), link
