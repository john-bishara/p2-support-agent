"""SA-20: the demo surface is limited per client address (P2V2_DEMO_RPM_PER_ADDRESS per minute, Redis, keyed HMAC of
the address): demo logins and the WhatsApp simulator answer 429 past it; the simulator text is capped at 4,000
characters like every other input."""

from typing import Any

from conftest import APP_JWT_SECRET
from fastapi.testclient import TestClient

from support_v2.core.auth_throttle import fingerprint, fingerprint_key_from
from support_v2.db.models import Customer

A = "c-test-1"


async def _customer(domain_factory: Any) -> None:
    async with domain_factory() as s, s.begin():
        s.add(Customer(id=A, email="a@example.test", phone="+49 151 0000 0001"))


async def test_demo_logins_are_limited_per_address(make_app: Any, domain_factory: Any, redis_client: Any,
                                                   redis_prefix: str) -> None:  # fmt: skip
    await _customer(domain_factory)
    with TestClient(make_app(demo_rpm_per_address=2)) as client:
        codes = [client.post("/api/v1/sessions/demo", json={"customer_id": A}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    keys = [k async for k in redis_client.scan_iter(match=f"{redis_prefix}:rl:demo:*")]
    assert keys == [f"{redis_prefix}:rl:demo:{fingerprint('testclient', fingerprint_key_from(APP_JWT_SECRET))}"]


async def test_the_simulator_shares_the_limit_and_caps_the_text(make_app: Any, domain_factory: Any) -> None:
    await _customer(domain_factory)
    with TestClient(make_app(demo_rpm_per_address=1)) as client:
        too_long = client.post("/api/v1/webhooks/whatsapp/simulate", json={"customer_id": A, "text": "x" * 4001})
        assert too_long.status_code == 422
        first = client.post("/api/v1/webhooks/whatsapp/simulate", json={"customer_id": A, "text": "hello"})
        second = client.post("/api/v1/webhooks/whatsapp/simulate", json={"customer_id": A, "text": "hello"})
    assert (first.status_code, second.status_code) == (200, 429)


async def test_a_demo_login_is_audited_with_its_session(make_app: Any, domain_factory: Any) -> None:
    """SA-04: every demo login leaves an audit row (who, which session), so a demo token can be traced."""
    from sqlalchemy import select

    from support_v2.db.models import AuditLog

    await _customer(domain_factory)
    with TestClient(make_app()) as client:
        body = client.post("/api/v1/sessions/demo", json={"customer_id": A}).json()
    async with domain_factory() as s:
        rows = (await s.execute(select(AuditLog.detail).where(AuditLog.event == "session.demo_login"))).scalars().all()
    assert [(r["customer_id"], r["session_id"]) for r in rows] == [(A, body["session_id"])]
