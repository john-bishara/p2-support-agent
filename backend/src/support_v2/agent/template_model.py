"""Offline chat model: deterministic, no key, labelled "offline template (no model)" (DESIGN.md ruling 10).

A pure function of the messages (one instance serves every session): it reads the latest customer text and the tool
results that followed it, calls the next planned tool, and when the plan is done fills a template from the results.
Intent by keywords (DE/EN): refund -> evaluate_refund, request_refund; reschedule -> list_free_slots, then
reschedule_delivery_slot if a slot number was given; otherwise lookup_order for the first four-digit order number.
"""

import json
import re
from collections.abc import AsyncIterator
from typing import Any

from support_v2.agent.llm import ModelEvent, TextDelta, ToolUse
from support_v2.agent.replies import guess_lang, reply_text

SOURCE = "offline template (no model)"
_ORDER = re.compile(r"(?<!\d)\d{4}(?!\d)")
_SLOT = re.compile(r"\b(?:slot|termin|zeitfenster)\w*\s*(?:nr\.?|nummer|number|no\.?|id)?\s*[:#]?\s*(\d{1,9})\b", re.I)
_REFUND = re.compile(r"refund|money back|reimburs|erstatt|geld zur(?:ü|ue)ck|zur(?:ü|ue)ckzahl", re.I)
_RESCHEDULE = re.compile(
    r"reschedul|\bslot|\bmove\b|another (?:day|time)|delivery (?:time|date)|termin|lieferfenster|zeitfenster|"
    r"verschieb|umbuch|anderen tag",
    re.I,
)

Plan = list[tuple[str, dict[str, Any]]]


class TemplateChatModel:
    source = SOURCE

    async def stream(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> AsyncIterator[ModelEvent]:
        text, results = _current_turn(messages)
        lang = guess_lang(text)
        plan = _plan(text)
        if len(results) < len(plan) and not _stop(results):
            name, args = plan[len(results)]
            yield ToolUse(name, args, f"tpl_{len(results) + 1}")
            return
        order = _ORDER.search(text)
        yield TextDelta(_reply(results, order.group(0) if order else "", lang))


def _current_turn(messages: list[dict[str, Any]]) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    """The latest plain-text customer message and the (tool name, result data) pairs after it, in order."""
    start = max(
        (i for i, m in enumerate(messages) if m["role"] == "user" and isinstance(m["content"], str)), default=-1
    )
    text = messages[start]["content"] if start >= 0 else ""
    names: dict[str, str] = {}
    results: list[tuple[str, dict[str, Any]]] = []
    for m in messages[start + 1 :]:
        for block in m["content"] if isinstance(m["content"], list) else []:
            if block.get("type") == "tool_use":
                names[block["id"]] = block["name"]
            elif block.get("type") == "tool_result":
                data = json.loads(block.get("content") or "{}")
                results.append((names.get(block["tool_use_id"], ""), data if isinstance(data, dict) else {}))
    return text, results


def _plan(text: str) -> Plan:
    order = _ORDER.search(text)
    order_args = {"order_id": order.group(0)} if order else None
    if _REFUND.search(text) and order_args:
        return [("evaluate_refund", order_args), ("request_refund", order_args)]
    if _RESCHEDULE.search(text):
        slot = _SLOT.search(text)
        plan: Plan = [("list_free_slots", {})]
        if slot and order_args:
            plan.append(("reschedule_delivery_slot", {**order_args, "slot_id": int(slot.group(1))}))
        return plan
    if order_args:
        return [("lookup_order", order_args)]
    return []


def _stop(results: list[tuple[str, dict[str, Any]]]) -> bool:
    """Stop the plan after a failed step (not found, busy, ...); the reply explains it."""
    return bool(results) and "error" in results[-1][1]


def _reply(results: list[tuple[str, dict[str, Any]]], order_id: str, lang: str) -> str:
    if not results:
        return reply_text("ask_order", lang)
    name, data = results[-1]
    if data.get("error") == "order not found":
        return reply_text("order_not_found", lang)
    if name == "reschedule_delivery_slot":
        return _reschedule_reply(data, order_id, lang)
    if "error" in data:
        return reply_text("tool_failed", lang)
    if name == "lookup_order":
        return _status_reply(data, lang)
    if name == "list_free_slots":
        return _slots_reply(data, lang)
    if name == "request_refund" and data.get("status") == "refused":
        return reply_text("refund_refused", lang, order_id=order_id, reason=data.get("reason", ""))
    return reply_text("refund_recorded", lang, order_id=order_id)


def _split(starts_at: str) -> dict[str, str]:
    """ "2026-12-02T10:00:00+00:00" -> date "2026-12-02", time "10:00" (slot times are UTC)."""
    return {"date": starts_at[:10], "time": starts_at[11:16]}


def _status_reply(data: dict[str, Any], lang: str) -> str:
    text = reply_text("order_status", lang, order_id=data["order_id"], status=data["status"], amount=data["amount"])
    if data.get("delivered_at"):
        text += reply_text("order_delivered_on", lang, date=data["delivered_at"])
    slot = data.get("delivery_slot")
    if slot:
        text += reply_text("order_slot", lang, slot_id=slot["slot_id"], **_split(slot["starts_at"]))
    return text


def _slots_reply(data: dict[str, Any], lang: str) -> str:
    slots = data.get("slots") or []
    if not slots:
        return reply_text("slots_none", lang)
    items = [reply_text("slot_item", lang, slot_id=s["slot_id"], **_split(s["starts_at"])) for s in slots]
    return reply_text("slots_list", lang, slots="; ".join(items))


def _reschedule_reply(data: dict[str, Any], order_id: str, lang: str) -> str:
    if "error" in data:
        return reply_text("reschedule_failed", lang, error=data["error"])
    return reply_text("rescheduled", lang, order_id=order_id, slot_id=data["slot_id"], **_split(data["starts_at"]))
