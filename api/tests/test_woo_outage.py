"""A WooCommerce outage must never look like "order not found": every ticket that needed the store ends with a person
(processing error / tool error), in both flows. And no request URL (which carries the OAuth key and signature over
plain http) may reach the log."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from conftest import FIXTURES

from support_agent.config import Settings
from support_agent.export_prompts import load_split
from support_agent.pipeline import Pipeline
from support_agent.woocommerce import WooCommerceShopClient

TEST_KEY, TEST_SECRET = "ck_outage", "cs_outage"  # pragma: allowlist secret - mock transport only, no real store


def _server_error(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(500, json={"code": "internal_server_error"})


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _wrong_key(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(401, json={"code": "woocommerce_rest_cannot_view"})


OUTAGES = {"500 after retries": _server_error, "timeout": _timeout, "401": _wrong_key}


class Counting:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return self.handler(request)


def _woo(handler: Callable[[httpx.Request], httpx.Response]) -> WooCommerceShopClient:
    return WooCommerceShopClient("http://localhost:8088", TEST_KEY, TEST_SECRET, FIXTURES,
                                 transport=httpx.MockTransport(handler), sleep=lambda _: None)


@pytest.mark.parametrize("flow", ["pipeline", "agent"])
@pytest.mark.parametrize("outage", list(OUTAGES))
def test_a_store_outage_hands_the_ticket_to_a_person_never_a_not_found_draft(
        tmp_path: Path, flow: str, outage: str) -> None:
    settings = Settings(data_dir=tmp_path / "data", outbox_dir=tmp_path / "outbox", mode="offline",
                        fixtures_dir=FIXTURES)
    handler = Counting(OUTAGES[outage])
    pipe = Pipeline(settings, recordings="heldout", shop=_woo(handler))
    touched = 0
    for msg in load_split(settings, "heldout"):
        before = handler.calls
        (record,) = pipe.ingest([msg], flow=flow)
        if handler.calls == before:
            continue  # this ticket never asked the store
        touched += 1
        reasons = " ".join(record["reasons"])
        assert record["status"] in ("needs_human", "escalated"), (msg["id"], record["status"], reasons)
        if record["status"] == "needs_human":
            assert "processing error" in reasons or "tool error" in reasons, (msg["id"], reasons)
        assert "not found" not in reasons, (msg["id"], reasons)
    pipe.db._conn.close()
    assert touched >= 10  # the outage really hit order and product lookups


def test_no_oauth_parameter_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)  # even with everything on, httpx stays at WARNING
    seen: list[str] = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=[])

    assert _woo(ok).get_order("1042") is None
    assert seen and "oauth_signature=" in seen[0]  # the request really carried the signature
    assert "oauth_" not in caplog.text and TEST_KEY not in caplog.text
