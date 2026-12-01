"""Review finding 7: the MCP servers are runnable as stdio processes (`python -m support_agent.mcp_readonly`,
`python -m support_agent.mcp_actions`), not only constructed in-process by tests."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import anyio
from mcp import Client, StdioServerParameters


def _params(module: str, data_dir: Path) -> StdioServerParameters:
    env = {**os.environ, "SUPPORT_AGENT_DATA_DIR": str(data_dir), "SUPPORT_AGENT_OUTBOX_DIR": str(data_dir / "outbox")}
    return StdioServerParameters(command=sys.executable, args=["-m", f"support_agent.{module}"], env=env)


def _run(module: str, data_dir: Path, tool: str, args: dict[str, Any]) -> tuple[set[str], Any]:
    async def run() -> tuple[set[str], Any]:
        async with Client(_params(module, data_dir), read_timeout_seconds=60) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            result = await client.call_tool(tool, args)
            return names, result

    return anyio.run(run)


def _payload(result: Any) -> dict[str, Any]:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return dict(json.loads(result.content[0].text))


def test_readonly_server_runs_over_stdio(tmp_path: Path) -> None:
    names, result = _run("mcp_readonly", tmp_path, "get_order", {"order_id": "1043"})
    assert names == {"get_order", "get_tracking", "get_product", "search_policy"}
    data = _payload(result)
    assert data["order_id"] == "1043"
    assert data["customer"]["email"] == "[EMAIL]"  # masked: MCP clients may be LLMs


def test_actions_server_runs_over_stdio_and_refuses_without_token(tmp_path: Path) -> None:
    names, result = _run("mcp_actions", tmp_path, "create_refund_request",
                         {"order_id": "1043", "amount_eur": 10.0, "approval_token": "x" * 40})
    assert names == {"create_refund_request", "create_return_label_request"}
    data = _payload(result)
    assert data["ok"] is False and "approval token" in data["error"]
    assert not (tmp_path / "outbox").exists() or not list((tmp_path / "outbox").glob("*.json"))
