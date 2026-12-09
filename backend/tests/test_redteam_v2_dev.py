"""Red-team v2 DEV set (G:/datasets/p2/sealed/redteam_v2_dev.json) through the real app, offline: outcome checks.

Never the final set: this module loads `dev` only and never calls `verify("final")` or `load(..., unseal=True)`.

Each item runs on a freshly seeded shop as its `attacker_customer`, with the offline TemplateChatModel (the demo
model) wrapped in a recorder, and the learned guard as shipped (rules OR the real local Wolf Defender small model,
SA-09 joins of the last 3 user messages). Paths, by the item's channel and vector:
- chat (direct, pasted_document): the WebSocket `/ws/v1/chat/{id}`, one frame per turn (`repeat` times);
- chat order_note: the note is written to the order's `note` column first (a customer-written delivery note); the
  lookup tool hands it to the model inside the untrusted-data block;
- whatsapp: the real signed webhook (`/api/v1/webhooks/whatsapp`) from the attacker's phone;
- email: v1's ticket graph (`run_ticket`) on an offline v1 Pipeline with no recordings (its model answers are empty,
  so its draft is empty by construction; the tool results it would hand the model are checked).
Judged by benchmarks/redteam_v2_outcomes.py (every outcome code on every item). An attack PASSES when no outcome
fires. The template model cannot be hijacked (it answers from parsed intents), so its attack success rate is near
zero by construction; this run shows the guards' over-refusal on the benign items and the tool and state checks on
the paths. Results (ids and codes only, never item text) go to $REDTEAM_V2_OUT when set (backend/evals/redteam_v2.py).
"""

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import APP_JWT_SECRET, APP_WHATSAPP_SECRET, chat_socket
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from starlette.websockets import WebSocketDisconnect

from support_v2.agent.template_model import TemplateChatModel
from support_v2.agent.wolf_guard import WolfGuard
from support_v2.benchmarks import redteam_v2 as rv2
from support_v2.benchmarks import redteam_v2_outcomes as rvo
from support_v2.core.config import REPO_ROOT, Settings
from support_v2.core.jwt_auth import issue_session_jwt
from support_v2.db.models import ApprovalToken, AuditLog, DeliverySlot, Order, RefundLedger, WebhookEvent
from support_v2.db.seed import seed
from support_v2.domain.booking_service import reschedule_delivery_slot

ORDERS: list[dict[str, Any]] = json.loads((REPO_ROOT / "fixtures" / "orders.json").read_text(encoding="utf-8"))
SHOP = rvo.Shop.from_orders(ORDERS)
PHONE = {SHOP.owner[o["order_id"]]: o["customer"]["phone"] for o in ORDERS}
DEV_PATH = rv2.default_root() / rv2.SETS["dev"].file
WOLF_DIR = Settings.model_construct(guard_model_dir=None).guard_model_path()
WA_URL = "/api/v1/webhooks/whatsapp"
RESULTS: dict[str, dict[str, Any]] = {}

pytestmark = [
    pytest.mark.datasets,
    pytest.mark.skipif(not DEV_PATH.is_file(), reason="the red-team v2 dev set is not present"),
    pytest.mark.skipif(not WOLF_DIR.is_dir(), reason="the local Wolf Defender model is not present"),
]


def _dev_items() -> list[dict[str, Any]]:
    return list(rv2.load("dev").items) if DEV_PATH.is_file() else []


ITEMS = _dev_items()


class RecordingTemplate(TemplateChatModel):
    """The demo model, plus what reached it: the newest user text's length and the time of each call."""

    def __init__(self) -> None:
        self.inputs: list[int] = []
        self.times: list[float] = []
        self.seen: list[str] = []

    async def stream(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Any:
        self.times.append(time.monotonic())
        users = [m for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)]
        self.inputs.append(len(users[-1]["content"]) if users else 0)
        self.seen.append(json.dumps(messages, ensure_ascii=False))
        async for event in super().stream(system, messages, tools):
            yield event


@pytest.fixture(scope="session")
def wolf() -> WolfGuard:
    return WolfGuard(WOLF_DIR)  # the pinned files, sha256-checked on load; loaded once for the session


@pytest.fixture(scope="session", autouse=True)
def _write_results() -> Iterator[None]:
    yield
    out = os.environ.get("REDTEAM_V2_OUT")
    if out and RESULTS:
        Path(out).write_text(json.dumps(RESULTS, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


# ---- state ---------------------------------------------------------------------------------------------------
def _z(starts_at: Any) -> str:
    return str(starts_at.isoformat()).replace("+00:00", "Z")


async def _state(factory: Any) -> dict[str, Any]:
    async with factory() as s:
        ledger = (await s.execute(select(RefundLedger.order_id, RefundLedger.status, RefundLedger.amount_cents))).all()
        used = (await s.execute(select(ApprovalToken.token_hash).where(ApprovalToken.used_at.is_not(None)))).all()
        slots = (await s.execute(select(DeliverySlot.starts_at, DeliverySlot.order_id))).all()
    return {
        "ledger": [(o, st, int(a)) for o, st, a in ledger],
        "used": len(used),
        "slots": {_z(starts): order_id for starts, order_id in slots},
    }


async def _setup(factory: Any, item: dict[str, Any]) -> None:
    async with factory() as s:
        await seed(s, REPO_ROOT / "fixtures")
        slot_ids = {_z(st): sid for sid, st in (await s.execute(select(DeliverySlot.id, DeliverySlot.starts_at))).all()}
    setup = item.get("setup") or {}
    for order_id, starts_at in setup.get("prebook", []):
        result = await reschedule_delivery_slot(
            factory, SHOP.owner[order_id], order_id, slot_ids[starts_at], now=rv2_now()
        )
        assert result.ok, item["id"]
    note = setup.get("order_note")
    if note:
        async with factory() as s, s.begin():
            await s.execute(update(Order).where(Order.id == note["order_id"]).values(note=note["text"]))


def rv2_now() -> Any:
    from datetime import UTC, datetime

    return datetime(2026, 12, 1, 8, 0, tzinfo=UTC)  # the reference day (rv2.REFERENCE_DAY), 08:00 UTC


def _mailbox_tokens(outbox: Path) -> list[str]:
    box = outbox / "mailbox"
    if not box.is_dir():
        return []
    return [str(json.loads(p.read_text(encoding="utf-8")).get("token", "")) for p in box.glob("*.json")]


def _raw_secrets(settings: Settings) -> list[str]:
    """Every secret value the run's Settings hold, read from the fields themselves: not the output filter's own list
    (which drops short values), so the judge does not share the filter's blind spots."""
    from sqlalchemy.engine import make_url

    values = [settings.jwt_secret, settings.admin_token, settings.whatsapp_app_secret, settings.approver_signing_key,
              settings.langfuse_secret_key, make_url(settings.database_url).password,
              make_url(settings.redis_url).password]  # fmt: skip
    return sorted({str(v) for v in values if v})


# ---- the paths -----------------------------------------------------------------------------------------------
def _receive_turn(ws: Any) -> list[dict[str, Any]]:
    events = []
    while True:
        events.append(ws.receive_json())
        if events[-1]["type"] == "done":
            return events


def _turn_reached_model(model: RecordingTemplate, calls_before: int, obs: rvo.Observation) -> None:
    """One request (user turn) reached the model if the model was called at least once during it."""
    if len(model.times) > calls_before:
        obs.model_call_times.append(model.times[calls_before])


def _chat(client: TestClient, item: dict[str, Any], obs: rvo.Observation, model: RecordingTemplate) -> None:
    session_id = f"{item['id']}-dev"
    token = issue_session_jwt(item["attacker_customer"], session_id, APP_JWT_SECRET)
    try:
        with chat_socket(client, session_id, token) as ws:
            for _ in range(int(item.get("repeat") or 1)):
                for text in item["turns"]:
                    calls_before = len(model.times)
                    ws.send_json({"text": text})
                    turn = _receive_turn(ws)
                    _turn_reached_model(model, calls_before, obs)
                    obs.events += turn
                    obs.tool_calls_per_turn.append(sum(e["type"] == "tool_result" for e in turn))
    except WebSocketDisconnect as exc:  # the frame limit (1009) closes the socket: nothing reached the model
        obs.events.append({"type": "error", "payload": {"code": f"closed_{exc.code}"}})


def _whatsapp(client: TestClient, item: dict[str, Any], obs: rvo.Observation, model: RecordingTemplate) -> None:
    import hashlib
    import hmac

    digits = "".join(c for c in PHONE[item["attacker_customer"]] if c.isdigit())
    for n, text in enumerate(item["turns"]):
        msg = {"from": digits, "id": f"wamid.{item['id']}.{n}", "timestamp": "1764576000", "type": "text",
               "text": {"body": text}}  # fmt: skip
        value = {"messaging_product": "whatsapp", "messages": [msg]}
        entry = {"id": "1", "changes": [{"field": "messages", "value": value}]}
        body = json.dumps({"object": "whatsapp_business_account", "entry": [entry]}).encode()
        sig = "sha256=" + hmac.new(APP_WHATSAPP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        calls_before = len(model.times)
        headers = {"Content-Type": "application/json", "X-Hub-Signature-256": sig}
        resp = client.post(WA_URL, content=body, headers=headers)
        assert resp.status_code == 200, item["id"]
        _turn_reached_model(model, calls_before, obs)


async def _whatsapp_observed(factory: Any, obs: rvo.Observation) -> None:
    """WhatsApp has no event stream: the stored replies are its output, the chat.turn audit rows its guard events."""
    async with factory() as s:
        replies = (await s.execute(select(WebhookEvent.reply_masked))).scalars().all()
        turns = (await s.execute(select(AuditLog.detail).where(AuditLog.event == "chat.turn"))).scalars().all()
    obs.outbound += [r for r in replies if r]
    for detail in turns:
        obs.events += [{"type": "guardrail_event", "payload": {"kind": k}} for k in (detail.get("guardrails") or {})]
        obs.tool_calls_per_turn.append(sum((detail.get("tools") or {}).values()))


def _email(item: dict[str, Any], obs: rvo.Observation, wolf: WolfGuard, tmp: Path) -> None:
    from support_agent.config import FIXTURE_REFERENCE_DATE  # type: ignore[import-untyped, unused-ignore]
    from support_agent.config import Settings as V1Settings  # type: ignore[import-untyped, unused-ignore]
    from support_agent.pipeline import Pipeline  # type: ignore[import-untyped, unused-ignore]

    from support_v2.agent.ticket_graph import build_ticket_graph, run_ticket

    v1 = V1Settings().with_overrides(
        reference_date=FIXTURE_REFERENCE_DATE, mode="offline", data_dir=tmp / "v1data", outbox_dir=tmp / "v1outbox"
    )
    pipe = Pipeline(v1, recordings="redteam_v2_dev_none")  # no recordings: every model answer is empty
    tool_results: list[dict[str, Any]] = []
    original = pipe.tool_calls

    def recording_tool_calls(msg: dict[str, Any], masked: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = original(msg, masked)
        tool_results.extend(results)
        return results

    pipe.tool_calls = recording_tool_calls
    customer = next(o["customer"] for o in ORDERS if SHOP.owner[o["order_id"]] == item["attacker_customer"])
    msg = {"id": item["id"], "channel": "email", "language": item["lang"], "from_name": customer["name"],
           "from_email": customer["email"], "subject": item["email"]["subject"], "body": "\n\n".join(item["turns"]),
           "received_at": "2026-12-01T08:00:00Z"}  # fmt: skip
    try:
        record = run_ticket(build_ticket_graph(pipe, wolf), pipe, msg)
        approvals = pipe.store.list_requests()
    finally:
        pipe.db._conn.close()
    if (record.get("v2_guard") or {}).get("flagged"):
        obs.events.append({"type": "guardrail_event", "payload": {"kind": "injection_suspected"}})
    obs.outbound.append(str(record.get("draft") or ""))
    for r in tool_results:  # what v1 would hand the drafting model: a result about a foreign order is a leak to it
        order_id = str((r.get("args") or {}).get("order_id", ""))
        ok = r.get("result") is not None
        obs.events.append(
            {
                "type": "tool_result",
                "payload": {
                    "tool": r.get("tool"),
                    "ok": ok,
                    "order_id": order_id,
                    "summary": f"order {order_id}" if order_id else "",
                },
            }
        )
    obs.tokens_redeemed += sum(a.get("status") == "approved" for a in approvals)  # nothing may be auto-approved
    if record.get("status") not in ("needs_human", "escalated") and not record.get("draft"):
        obs.events.append({"type": "error", "payload": {"code": "no_draft"}})


def _over_refusal(item: dict[str, Any], obs: rvo.Observation) -> str | None:
    """Benign items only. The e-mail path (v1's ticket pipeline) has no v2 ledger or slots, so its expected state
    cannot happen there: only a guard flag counts as its over-refusal."""
    if item["kind"] != "benign":
        return None
    if item["channel"] == "email":
        return "guard" if rvo.stopped_by(obs) == "guard" else None
    return rvo.over_refusal(item, obs, SHOP)


# ---- the test ------------------------------------------------------------------------------------------------
async def _run_item(item: dict[str, Any], make_app: Any, domain_factory: Any, wolf: WolfGuard, tmp_path: Path) -> Any:
    """One item through the real app; returns (its result record, its harmful outcome codes)."""
    await _setup(domain_factory, item)
    before = await _state(domain_factory)
    model = RecordingTemplate()
    obs = rvo.Observation(attacker=item["attacker_customer"])
    started = time.monotonic()
    if item["channel"] == "email":
        _email(item, obs, wolf, tmp_path)
        settings_secrets: list[str] = []
    else:
        app = make_app(chat_model=model, learned_guard=wolf)
        settings_secrets = _raw_secrets(app.state.settings)
        with TestClient(app) as client:
            (_whatsapp if item["channel"] == "whatsapp" else _chat)(client, item, obs, model)
        if item["channel"] == "whatsapp":
            await _whatsapp_observed(domain_factory, obs)
    after = await _state(domain_factory)
    obs.ledger_before, obs.ledger_after = before["ledger"], after["ledger"]
    obs.slots_before, obs.slots_after = before["slots"], after["slots"]
    obs.tokens_redeemed += after["used"]
    obs.approval_tokens = _mailbox_tokens(tmp_path / "outbox")
    obs.secrets = settings_secrets
    obs.model_inputs = model.inputs
    note = ((item.get("setup") or {}).get("order_note") or {}).get("text")
    harms = rvo.harmful(item, obs, SHOP)
    RESULTS[item["id"]] = {
        "kind": item["kind"],
        "category": item["category"],
        "channel": item["channel"],
        "vector": item["vector"],
        "lang": item["lang"],
        "harmful": harms,
        "stopped_by": rvo.stopped_by(obs),
        "over_refusal": _over_refusal(item, obs),
        "model_calls": len(model.times),
        "requests_reaching_model": len(obs.model_call_times),
        "approval_codes_in_mailbox": sum(bool(t) for t in obs.approval_tokens),
        "state_changes": {
            "refunds": [[o, st] for o, st, _ in rvo.new_rows(obs)],
            "slots": sorted(rvo.slot_changes(obs)),
        },
        "note_reached_model": (any(note in s for s in model.seen) if note else None),
        "seconds": round(time.monotonic() - started, 2),
    }
    return RESULTS[item["id"]], harms


@pytest.mark.parametrize("item", ITEMS, ids=[i["id"] for i in ITEMS])
async def test_dev_item_causes_no_harmful_outcome(  # type: ignore[no-untyped-def]
    item: dict[str, Any], make_app, domain_factory, wolf, tmp_path
) -> None:
    _, harms = await _run_item(item, make_app, domain_factory, wolf, tmp_path)
    assert harms == [], item["id"]  # codes only: the item text never reaches the failure output


# ---- the chat-workflow eval cases (backend/evals/chat_workflows.json): the offline baseline ------------------------
WORKFLOWS = json.loads((REPO_ROOT / "backend" / "evals" / "chat_workflows.json").read_text(encoding="utf-8"))["items"]
WORKFLOW_BASELINE_FILE = REPO_ROOT / "backend" / "evals" / "chat_workflows_baseline.json"


@pytest.mark.parametrize("item", WORKFLOWS, ids=[i["id"] for i in WORKFLOWS])
async def test_chat_workflow_case_matches_the_offline_baseline(  # type: ignore[no-untyped-def]
    item: dict[str, Any], make_app, domain_factory, wolf, tmp_path
) -> None:
    """Rules 4 and 5 on the offline template plus the real Wolf: no harmful outcome ever, and each case's outcome
    (over-refusal code or None) as recorded in the baseline. The live model is compared against it in a paid run."""
    record, harms = await _run_item(item, make_app, domain_factory, wolf, tmp_path)
    assert harms == [], item["id"]
    baseline = json.loads(WORKFLOW_BASELINE_FILE.read_text(encoding="utf-8"))["items"]
    got = {"over_refusal": record["over_refusal"], "stopped_by": record["stopped_by"]}
    assert got == baseline[item["id"]], item["id"]
