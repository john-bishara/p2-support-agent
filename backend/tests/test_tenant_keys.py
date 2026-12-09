"""Per-tenant isolation in Redis: every key a chat turn writes is scoped to the customer or to a session that customer
owns, except the policy cache, whose values are FAQ ids only (no customer data), so it is shared by design."""

from typing import Any

from conftest import APP_JWT_SECRET, chat_socket
from fastapi.testclient import TestClient

from support_v2.core.jwt_auth import issue_session_jwt

A, B = "c-alice", "c-bob"


def _turn(client: TestClient, customer: str, session_id: str, text: str) -> None:
    with chat_socket(client, session_id, issue_session_jwt(customer, session_id, APP_JWT_SECRET)) as ws:
        ws.send_json({"text": text})
        while ws.receive_json()["type"] != "done":
            pass


async def test_every_turn_key_names_its_customer_or_its_session(make_app: Any, make_order: Any, redis_client: Any,
                                                                redis_prefix: str) -> None:  # fmt: skip
    await make_order("1001", customer_id=A, status="shipped", delivered_at=None)
    await make_order("2002", customer_id=B, status="shipped", delivered_at=None)
    with TestClient(make_app()) as client:
        _turn(client, A, "sa-1", "Where is my order 1001?")
        _turn(client, B, "sb-1", "Where is my order 2002?")
        _turn(client, A, "sa-1", "What is your return policy?")
    keys = sorted([k async for k in redis_client.scan_iter(match=f"{redis_prefix}:*")])
    owners = {"sa-1": A, "sb-1": B}
    for key in keys:
        rest = key[len(redis_prefix) + 1 :]
        if rest.startswith(("policy", "faq")):  # shared FAQ cache: FAQ ids only
            continue
        scoped = [c for c in (A, B) if c in rest] + [owners[s] for s in owners if rest.endswith(s) or f":{s}:" in rest]
        assert len(set(scoped)) == 1, f"key not scoped to exactly one tenant: {rest}"
    assert any(A in k for k in keys) and any(B in k for k in keys)
