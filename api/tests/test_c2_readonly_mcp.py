"""Criterion 2: read-only MCP server shop-readonly; BM25 search_policy; drafts record tool results."""

from __future__ import annotations

import json
from typing import Any

import anyio
from mcp import Client

from support_agent.bm25 import BM25Index, tokenize
from support_agent.config import Settings
from support_agent.mcp_readonly import READ_ONLY_TOOL_NAMES, ReadOnlyTools, build_server
from support_agent.shop_client import FixtureShopClient

MUTATING_WORDS = ("create", "update", "delete", "set", "cancel", "refund", "send", "write", "post", "pay")


def _list_tools() -> list[Any]:
    server = build_server(FixtureShopClient(Settings().fixtures_dir))

    async def run() -> list[Any]:
        async with Client(server) as session:
            return list((await session.list_tools()).tools)

    return anyio.run(run)


def test_exposes_exactly_the_read_tools_and_nothing_mutating() -> None:
    tools = _list_tools()
    names = {t.name for t in tools}
    assert names == {"get_order", "get_tracking", "get_product", "search_policy"} == set(READ_ONLY_TOOL_NAMES)
    for t in tools:
        assert not any(w in t.name for w in MUTATING_WORDS)
        assert t.annotations is not None and t.annotations.read_only_hint is True


def test_mcp_call_get_order_returns_fixture_data() -> None:
    server = build_server(FixtureShopClient(Settings().fixtures_dir))

    async def run() -> Any:
        async with Client(server) as session:
            return await session.call_tool("get_order", {"order_id": "1043"})

    res = anyio.run(run)
    payload = json.loads(res.content[0].text)
    assert payload["order_id"] == "1043"
    assert payload["tracking_id"] == "BL4410430017"
    assert payload["total_eur"] == 129.90


def test_bm25_tokenizer_folds_umlauts() -> None:
    assert tokenize("Rückgabefrist für Größe") == ["rueckgabefrist", "fuer", "groesse"]


def test_bm25_ranks_relevant_doc_first() -> None:
    idx = BM25Index([("a", "Versand kostet 4,90 Euro"), ("b", "Rückgabe innerhalb von 30 Tagen"),
                     ("c", "Erstattung auf das Zahlungsmittel")])
    assert idx.search("Rückgabe Tage", k=1)[0][0] == "b"


def test_search_policy_finds_return_window() -> None:
    tools = ReadOnlyTools(FixtureShopClient(Settings().fixtures_dir))
    res = tools.search_policy("Rückgabefrist Tage zurückgeben", lang="de")
    assert res["tool"] == "search_policy"
    top = res["result"][0]
    assert top["doc"] == "de/rueckgabe.md"
    assert "30 Tagen" in top["text"]


def test_unknown_order_returns_none_not_error() -> None:
    tools = ReadOnlyTools(FixtureShopClient(Settings().fixtures_dir))
    assert tools.get_order("9999")["result"] is None
    assert tools.get_order("../orders")["result"] is None


def test_every_draft_records_its_tool_results(ingested: dict[str, Any]) -> None:
    drafted = [m for m in ingested.values() if m.get("draft") is not None]
    assert len(drafted) >= 30
    for m in drafted:
        used = m["draft"]["tool_results_used"]
        assert used, m["id"]
        assert {u["tool"] for u in used} <= set(READ_ONLY_TOOL_NAMES)
    used_001 = ingested["msg-001"]["draft"]["tool_results_used"]
    orders = [u for u in used_001 if u["tool"] == "get_order"]
    assert orders and orders[0]["args"] == {"order_id": "1043"}
    assert orders[0]["result"]["tracking_id"] == "BL4410430017"
