"""Fix round 1 (I1): the business clock only moves dates; approval tokens live on real UTC time."""

from datetime import UTC, date, datetime, timedelta

from conftest import APP_ADMIN_TOKEN, chat_socket
from fastapi.testclient import TestClient
from sqlalchemy import select

from support_v2.core.clock import Clock
from support_v2.core.config import Settings
from support_v2.db.models import ApprovalToken, RefundLedger
from support_v2.domain.approval_tokens import TOKEN_TTL, issue_token

REF = date(2026, 12, 1)
SECRET = "clock-test-secret-" + "x" * 24  # pragma: allowlist secret


def test_today_is_the_reference_date_on_consecutive_real_days_and_restarts() -> None:
    settings = Settings(jwt_secret=SECRET, reference_date=REF)
    late = datetime(2026, 12, 8, 23, 50, tzinfo=UTC)
    early_next_day = datetime(2026, 12, 9, 0, 30, tzinfo=UTC)
    first = Clock.for_settings(settings, real_now=late)
    restarted = Clock.for_settings(settings, real_now=early_next_day)
    for clock in (first, restarted):
        assert clock.now(real_now=late).date() == REF  # no drift across real midnight within one process
        assert clock.now(real_now=early_next_day).date() == REF
        assert clock.today() == REF
    assert first.now(real_now=late).time() == late.time()  # the time of day stays real


def test_without_reference_date_the_clock_is_real_time() -> None:
    clock = Clock.for_settings(Settings(jwt_secret=SECRET))
    assert abs((clock.now() - datetime.now(UTC)).total_seconds()) < 5


async def _pending_refund(factory, make_order, issued_at: datetime) -> str:  # type: ignore[no-untyped-def]
    await make_order("o-clk", amount_cents=8900)
    async with factory() as s, s.begin():
        row = RefundLedger(order_id="o-clk", idempotency_key="k", amount_cents=8900, status="pending_approval")
        s.add(row)
        await s.flush()
        return await issue_token(s, row.id, issued_at)


async def test_token_expired_in_real_time_stays_expired_after_a_restart(make_app, make_order, domain_factory) -> None:  # type: ignore[no-untyped-def]
    """Issued 16 real minutes ago: two app starts (a 'restart') with P2V2_REFERENCE_DATE a week back both say 410."""
    token = await _pending_refund(domain_factory, make_order, datetime.now(UTC) - timedelta(minutes=16))
    auth = {"Authorization": f"Bearer {APP_ADMIN_TOKEN}"}
    for _ in range(2):
        with TestClient(make_app()) as client:
            assert client.post("/api/v1/approvals/redeem", json={"token": token}, headers=auth).status_code == 410


async def test_chat_issued_token_expires_fifteen_real_minutes_later(make_app, make_order, domain_factory) -> None:  # type: ignore[no-untyped-def]
    from conftest import APP_JWT_SECRET

    from support_v2.core.jwt_auth import issue_session_jwt

    await make_order("1002", customer_id="c-alice", amount_cents=8900, delivered_at=date(2026, 11, 25))
    before = datetime.now(UTC)
    with TestClient(make_app()) as client:
        jwt_value = issue_session_jwt("c-alice", "s-c", APP_JWT_SECRET)
        with chat_socket(client, "s-c", jwt_value) as ws:
            ws.send_json({"text": "I want a refund for order 1002"})
            while ws.receive_json()["type"] != "done":
                pass
    after = datetime.now(UTC)
    async with domain_factory() as s:
        [tok] = (await s.execute(select(ApprovalToken))).scalars().all()
    assert before + TOKEN_TTL <= tok.expires_at <= after + TOKEN_TTL  # real time, not the reference date
