"""MCP server "shop-actions": create_refund_request, create_return_label_request.

Each call needs a valid approval token (minted only after a human approved with a sufficient role).
Calls without one are rejected and logged. Approved calls only write a request file to outbox/:
no payment is executed and nothing is sent.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .approvals import ApprovalStore
from .db import now_iso

_GATED = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                         open_world_hint=False)


class ActionTools:
    def __init__(self, store: ApprovalStore) -> None:
        self.store = store

    def _reject(self, kind: str, order_id: Any, reason: str) -> dict[str, Any]:
        self.store.db.audit("action_rejected", {"kind": kind, "order_id": str(order_id)[:20], "reason": reason})
        return {"ok": False, "error": reason}

    def _run(self, kind: str, payload: dict[str, Any], token: str) -> dict[str, Any]:
        order_id = payload.get("order_id")
        if not isinstance(order_id, str) or not re.fullmatch(r"\d{4}", order_id):
            return self._reject(kind, order_id, "invalid order_id")
        verified = self.store.verify_and_consume(token, kind, payload)
        if verified is None:
            return self._reject(kind, order_id, "missing, invalid, expired or mismatched approval token")
        approval_id, role = verified
        record: dict[str, Any] = {
            "id": approval_id, "kind": kind, **{k: str(v) for k, v in payload.items()},
            "approved_by_role": role, "approved_at": now_iso(), "payment_executed": False, "sent": False,
            "note": "Request recorded for the back office. No payment was executed and nothing was sent.",
        }
        if kind == "refund_request":
            record["amount_eur"] = f"{Decimal(str(payload['amount_eur'])).quantize(Decimal('0.01'))}"
        self.store.write_outbox(str(approval_id), record)
        self.store.mark_executed(approval_id, role)
        self.store.db.audit("action_executed", {"approval_id": approval_id, "kind": kind, "role": role})
        return {"ok": True, "approval_id": approval_id, "outbox_file": f"{approval_id}.json",
                "payment_executed": False}

    def create_refund_request(self, order_id: str, amount_eur: float, approval_token: str) -> dict[str, Any]:
        try:
            amount = Decimal(str(amount_eur))
        except (InvalidOperation, ValueError):
            return self._reject("refund_request", order_id, "invalid amount")
        if isinstance(amount_eur, bool) or not amount.is_finite() or amount <= 0:
            return self._reject("refund_request", order_id, "invalid amount")
        return self._run("refund_request", {"order_id": order_id, "amount_eur": amount}, approval_token)

    def create_return_label_request(self, order_id: str, approval_token: str) -> dict[str, Any]:
        return self._run("return_label_request", {"order_id": order_id}, approval_token)

    def execute(self, request: dict[str, Any], token: str) -> dict[str, Any]:
        """Called by ApprovalStore.approve() with a freshly minted token."""
        p = request["payload"]
        if request["kind"] == "refund_request":
            return self.create_refund_request(p["order_id"], float(p["amount_eur"]), token)
        return self.create_return_label_request(p["order_id"], token)


def build_server(tools: ActionTools) -> MCPServer:
    server: MCPServer = MCPServer("shop-actions")

    @server.tool(annotations=_GATED)
    def create_refund_request(order_id: str, amount_eur: float, approval_token: str) -> dict[str, Any]:
        """Record a refund REQUEST (no payment). Requires a human-issued approval token for this exact payload."""
        return tools.create_refund_request(order_id, amount_eur, approval_token)

    @server.tool(annotations=_GATED)
    def create_return_label_request(order_id: str, approval_token: str) -> dict[str, Any]:
        """Record a return-label REQUEST. Requires a human-issued approval token for this exact payload."""
        return tools.create_return_label_request(order_id, approval_token)

    return server


def main() -> None:
    """`python -m support_agent.mcp_actions`: serve shop-actions over stdio. It shares the API's database
    (SUPPORT_AGENT_DATA_DIR), so it accepts only tokens that the API minted after a human approval. Tokens are
    never returned to a client, so an external MCP client cannot complete an action on its own."""
    from .config import load_settings
    from .db import Database

    settings = load_settings()
    store = ApprovalStore(Database(settings.db_path), settings.policy(), settings.outbox_dir)
    build_server(ActionTools(store)).run("stdio")


if __name__ == "__main__":
    main()
