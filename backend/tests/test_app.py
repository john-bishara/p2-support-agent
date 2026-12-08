"""Task 10: app factory, lifespan (one Tracer per process, shut down on exit), health and the demo login."""

import logging
from typing import Any

from conftest import APP_JWT_SECRET
from fastapi.testclient import TestClient

from support_v2 import app as app_module
from support_v2.core.jwt_auth import verify_session_jwt
from support_v2.core.log_redaction import RedactTokensFilter
from support_v2.db.models import Customer, Order

A = "c-alice"


async def _alice(factory) -> None:  # type: ignore[no-untyped-def]
    async with factory() as s, s.begin():
        s.add(Customer(id=A, email="alice@example.test", phone="+49 151 1111 2222"))
        await s.flush()
        s.add(Order(id="1001", customer_id=A, status="shipped", amount_cents=4250, delivered_at=None))


async def test_health_ok(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app()) as client:
        resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok", "redis": "ok"}


async def test_health_degraded_when_redis_is_down(make_app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(make_app(redis_url="redis://127.0.0.1:1/0")) as client:
        resp = client.get("/api/health")
    assert resp.status_code == 503
    assert resp.json() == {"status": "degraded", "db": "ok", "redis": "unavailable"}


async def test_one_tracer_per_process_and_shutdown_on_exit(make_app, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    created: list[Any] = []

    class SpyTracer:
        def __init__(self, settings: Any) -> None:
            self.shutdowns = 0
            self.flushes = 0
            created.append(self)

        async def aflush(self) -> None:
            self.flushes += 1

        def shutdown(self) -> None:
            self.shutdowns += 1

        def trace(self, session_id: str) -> Any:  # pragma: no cover - no turn runs here
            raise AssertionError("unused")

    monkeypatch.setattr(app_module, "Tracer", SpyTracer)
    app = make_app()
    with TestClient(app) as client:
        client.get("/api/health")
        client.get("/api/health")
        assert len(created) == 1 and app.state.channel.tracer is created[0]
        assert created[0].shutdowns == 0
    assert len(created) == 1
    assert created[0].shutdowns == 1 and created[0].flushes == 1


async def test_create_app_installs_the_log_redaction(make_app) -> None:  # type: ignore[no-untyped-def]
    make_app()
    for name in ("uvicorn.access", "uvicorn.error"):
        assert any(isinstance(f, RedactTokensFilter) for f in logging.getLogger(name).filters)


async def test_demo_login_issues_a_session_jwt_for_a_synthetic_customer(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    await _alice(domain_factory)
    with TestClient(make_app()) as client:
        resp = client.post("/api/v1/sessions/demo", json={"customer_id": A})
        assert resp.status_code == 200
        body = resp.json()
        claims = verify_session_jwt(body["jwt"], APP_JWT_SECRET)
        assert (claims.customer_id, claims.session_id) == (A, body["session_id"])
        with client.websocket_connect(f"/ws/v1/chat/{body['session_id']}?token={body['jwt']}") as ws:
            ws.send_json({"text": "Where is my order 1001?"})
            while (event := ws.receive_json())["type"] != "done":
                pass
        assert event["payload"]["status"] == "answered"
        other = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
        assert other["session_id"] != body["session_id"]  # a fresh session per login


async def test_demo_login_refuses_unknown_customers_and_is_off_by_default(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    await _alice(domain_factory)
    with TestClient(make_app()) as client:
        assert client.post("/api/v1/sessions/demo", json={"customer_id": "c-nobody"}).status_code == 404
        assert client.post("/api/v1/sessions/demo", json={}).status_code == 422
    with TestClient(make_app(demo_login=False)) as client:
        assert client.post("/api/v1/sessions/demo", json={"customer_id": A}).status_code == 404
        assert client.get("/api/v1/sessions/demo/customers").status_code == 404


async def test_demo_customers_list_has_no_contact_data(make_app, domain_factory) -> None:  # type: ignore[no-untyped-def]
    await _alice(domain_factory)
    with TestClient(make_app()) as client:
        resp = client.get("/api/v1/sessions/demo/customers")
    assert resp.status_code == 200
    assert resp.json() == [{"customer_id": A, "tier": "standard", "order_ids": ["1001"]}]
    assert "example.test" not in resp.text and "1111" not in resp.text
