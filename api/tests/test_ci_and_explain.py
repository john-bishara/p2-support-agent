"""Criteria G and H: CI runs the tests and the offline evals (and the README shows its badge); docs/EXPLAIN.md
explains every main module and docs/INTERVIEW.md answers ten interview questions (kept out of the buyer's path:
nothing the README links to points at it)."""

from __future__ import annotations

import re

from support_agent.config import PROJECT_ROOT

CI = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
EXPLAIN = (PROJECT_ROOT / "docs" / "EXPLAIN.md").read_text(encoding="utf-8")
INTERVIEW = (PROJECT_ROOT / "docs" / "INTERVIEW.md").read_text(encoding="utf-8")
README = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
QA_HEADING = "## Ten interview questions"


def test_ci_runs_lint_types_and_the_offline_tests() -> None:
    assert "python -m ruff check api" in CI
    assert "python -m mypy api/src" in CI
    assert 'python -m pytest api/tests -q -m "not live and not docker and not handwritten"' in CI
    assert "npm --prefix ui test" in CI


def test_ci_runs_every_offline_eval_and_fails_on_changed_results() -> None:
    for command in ("support_agent.eval\n", "support_agent.eval --recordings claude-cli", "support_agent.comparison",
                    "support_agent.eval_modes", "support_agent.eval_v2"):
        assert f"python -m {command}" in CI, command
    assert "--live" not in CI  # CI never makes a paid call
    assert "git diff --exit-code -- docs/eval" in CI


def test_eval_results_are_stored_with_lf_so_ci_can_compare_them() -> None:
    attrs = (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "docs/eval/** text eol=lf" in attrs


def test_readme_shows_the_ci_badge() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "actions/workflows/ci.yml/badge.svg" in readme


def test_explain_covers_every_main_module_in_five_lines() -> None:
    modules = ["pipeline.py", "agent.py", "llm.py", "costs.py", "grounding.py", "policy_guard.py", "escalation.py",
               "pii.py", "approvals.py", "mcp_actions.py", "auth.py", "intercom.py", "intercom_webhook.py", "app.py",
               "eval.py", "eval_modes.py", "comparison.py", "semantic.py", "eval_v2.py", "backtest.py",
               "woocommerce.py", "jobs.py", "review.py", "browser_demo.py"]
    walkthrough = EXPLAIN.partition(QA_HEADING)[0]  # the Q&A heading, if it ever comes back, ends the walkthrough
    sections = re.split(r"\n(?=\*\*[a-z0-9_]+\.py\*\*)", walkthrough)
    for module in modules:
        section = next((s for s in sections if f"**{module}**" in s.splitlines()[0]), None)
        assert section is not None, f"{module} not explained"
        numbered = [line for line in section.splitlines() if re.match(r"^[1-5]\. ", line)]
        assert len(numbered) == 5, module
    for module in modules:  # every module named really exists
        assert (PROJECT_ROOT / "api" / "src" / "support_agent" / module).exists(), module


def test_interview_doc_has_ten_questions_with_answers() -> None:
    qa = INTERVIEW.split(QA_HEADING)[1]
    questions = re.findall(r"^(\d+)\. \*\*(.+?)\*\*\n((?:   .+\n?)+)", qa, flags=re.M)
    assert [int(n) for n, _, _ in questions] == list(range(1, 11))
    assert all(q.endswith("?") and len(answer.split()) >= 20 for _, q, answer in questions)


def test_the_interview_questions_are_out_of_the_buyers_path() -> None:
    """The README never mentions or links the interview Q&A, and no local doc the README links to points at it."""
    assert "interview" not in README.lower() and "INTERVIEW.md" not in README
    assert QA_HEADING not in EXPLAIN
    linked = {target for target in re.findall(r"\]\(([^)#\s]+)", README) if "://" not in target}
    for target in linked:
        path = PROJECT_ROOT / target
        if path.suffix in (".md", ".html") and path.is_file():
            assert "INTERVIEW.md" not in path.read_text(encoding="utf-8"), target
