"""Criterion A: the docs make no claim the code does not back. Stale or removed claims must not come back."""

from __future__ import annotations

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
