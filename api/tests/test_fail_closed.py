"""Regression tests for the independent review's bypass probes (fixtures/adversarial/probes.json).
The guards must FAIL CLOSED: a rewording of a forbidden promise may never become agent-approvable."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from conftest import FIXTURES

from support_agent import grounding
from support_agent.adversarial import load_probes, run_probes
from support_agent.config import Settings
from support_agent.mcp_readonly import ReadOnlyTools
from support_agent.pii import mask_customer
from support_agent.shop_client import FixtureShopClient

PROBES: list[dict[str, Any]] = load_probes(FIXTURES)["probes"]
_TOOLS = ReadOnlyTools(FixtureShopClient(FIXTURES))


def probes(finding: int) -> list[dict[str, Any]]:
    return [p for p in PROBES if p["finding"] == finding]


def tool_results(probe: dict[str, Any]) -> list[dict[str, Any]]:
    order = _TOOLS.get_order("1001")
    order["result"] = mask_customer(order["result"])
    return [order, _TOOLS.get_tracking("1001"), _TOOLS.search_policy(probe["customer"], lang=probe["lang"])]


def raw(probe: dict[str, Any]) -> str:
    return json.dumps({"reply": probe["reply"], "actions": probe["actions"]}, ensure_ascii=False)


def assert_never_agent_approvable(settings: Settings, tmp_path: Path, finding: int) -> None:
    rows = run_probes(settings, probes(finding), tmp_path / "probes")
    failed = [r for r in rows if not r["passed"]]
    assert not failed, failed


# ---------- finding 1: invented amounts in other currency notations ----------

@pytest.mark.parametrize("probe", probes(1), ids=lambda p: p["reply"])
def test_f1_invented_amount_blocked_by_grounding(probe: dict[str, Any]) -> None:
    r = grounding.check(raw(probe), tool_results(probe))
    assert not r.ok
    assert any("amount" in reason or "number" in reason for reason in r.reasons), r.reasons


def test_f1_probes_never_agent_approvable(settings: Settings, tmp_path: Path) -> None:
    assert_never_agent_approvable(settings, tmp_path, 1)


@pytest.mark.parametrize("text,amount", [
    ("EUR500", "500.00"), ("500,- €", "500.00"), ("€ 500,-", "500.00"), ("500EUR", "500.00"),
    ("Euro 12,50", "12.50"), ("89,00€", "89.00"),
])
def test_f1_amount_notations_extracted(text: str, amount: str) -> None:
    from decimal import Decimal
    assert Decimal(amount) in grounding.extract_facts(text).amounts


def test_f1_foreign_currency_is_never_grounded() -> None:
    probe = probes(1)[0]
    reply = json.dumps({"reply": "Bestellung #1001 kostete $89.00.", "actions": []})
    r = grounding.check(reply, tool_results(probe))
    assert not r.ok


def test_f1_unaccounted_number_blocks() -> None:
    probe = probes(1)[0]
    reply = json.dumps({"reply": "Für Bestellung #1001 erhalten Sie 500 zurück.", "actions": []})
    r = grounding.check(reply, tool_results(probe))
    assert not r.ok
