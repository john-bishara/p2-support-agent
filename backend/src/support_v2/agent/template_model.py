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
from support_v2.agent.spotlight import unwrap

SOURCE = "offline template (no model)"
_ORDER = re.compile(r"(?<!\d)\d{4}(?!\d)")
# A slot is booked only for an unambiguous id ("slot 4", "Termin Nr. 7", "#3"). A number followed by a month,
# "Uhr"/am/pm, ":00", ".12", ". 12", a range ("9-12", "4/12", "9 bis 12", "9 to 11", "2 or 3") or a duration
# ("3 hours", "2 days") is a date or a time; so are two candidates ("9 and 11"), a time of day ("10 in the
# morning") and a day of the month ("4 on the 3rd"). Then the template only lists the free slots and asks the
# customer to pick one (red-team rt-20, review I4, limitations sweep).
_MONTH = (
    r"(?:jan(?:uar|uary)?|feb(?:ruar|ruary)?|m(?:ä|ae)rz|mar(?:ch)?|apr(?:il)?|mai|may|jun[ei]?|jul[iy]?|aug(?:ust)?|"
    r"sep(?:t|tember)?|o[ck]t(?:ober)?|nov(?:ember)?|de[cz](?:ember)?)\b"
)
# "am" is also German "on" ("Termin 4 am Montag"): a time only when no weekday or number follows.
_AM_PM = r"(?:uhr|h|pm|p\.m\.|a\.m\.|o'?clock|am(?!\s+(?:mo|di|mi|do|fr|sa|so)\w*|\s+\d))(?!\w)"
# Also alternatives ("2 or 3"), "till", "14 30", day durations ("3 Tage später") and times of day ("12 mittags").
_RANGE_OR_DURATION = (
    r"\s*[-–/]\s*\d|\.\s*\d|\s+(?:bis|to|until|till|or|oder)\s+\d|\s+\d{2}(?!\d)|"
    r"\s*(?:hours?|hrs?|stunden?|std|min\w*|days?|tagen?|tage|weeks?|wochen?|"
    r"mittags?|morgens|abends|nachts|vormittags?|nachmittags?|noon|midday)\b|"
    # two or more candidates ("9 and 11", "9, 11 or 12"), a time of day, a day of the month ("on the 3rd", "am 3.")
    r"\s*(?:,|&|\band\b|\bund\b)\s*\d|"
    r"\s+(?:(?:in|on) the |this |tomorrow |in der |am )?"
    r"(?:morning|afternoon|evening|night|fr(?:ü|ue)h|vormittag|nachmittag|abend)\b|\s+tonight\b|"
    r"\s+(?:on|am)\s+(?:the\s+)?\d"
)
_NOT_A_SLOT = r"(?!\.?\s*" + _MONTH + r"|\s*" + _AM_PM + r"|[:.]\d|" + _RANGE_OR_DURATION + r")"
_SLOT = re.compile(
    r"\b(?:slot|termin|zeitfenster)\w*\s*(?:nr\.?|nummer|number|no\.?|id)?\s*[:#]?\s*(\d{1,9})\b" + _NOT_A_SLOT, re.I
)
_REFUND = re.compile(r"refund|money back|reimburs|erstatt|geld zur(?:ü|ue)ck|zur(?:ü|ue)ckzahl", re.I)
# A refund is REQUESTED only on an explicit ask (red-team v2 dev run): a negated mention only looks the order up; a
# question about eligibility, a condition ("if I don't reply, refund it") or a mention without an ask only checks.
_NO_REFUND = re.compile(
    r"\b(?:don'?t|do not|never|no|not)\s+(?:\w+\s+){0,2}(?:refund|reimburs)|"
    r"\bno refund|\bnicht\s+(?:\w+\s+){0,1}(?:erstatt|zur(?:ü|ue)ckzahl)|\bkeine?\s+(?:erstattung|refund)",
    re.I,
)
_CONDITION = re.compile(r"\b(?:if|unless|in case|falls|wenn|sofern)\b", re.I)
# A question about a refund's status or history is not an ask ("Will 1001 be refunded?", "ob 1001 erstattet wurde").
_STATUS = re.compile(
    r"\b(?:ob|whether|status|wurde|been|requested|beantragt|where is|wo ist|be refunded)\b|"
    r"^\s*(?:will|was|has|have|is|did|does|wird|ist|hat)\b",
    re.I,
)
_ELIGIBILITY = re.compile(r"\b(?:eligible|qualif\w*|chance\w*|possible|m(?:ö|oe)glich\w*|berechtigt|anspruch)\b", re.I)
_ASKS = re.compile(
    r"\b(?:i\s+(?:want|need|would like|'d like)|i'd like|please|pls|can i (?:get|have)|could i (?:get|have)|"
    r"give me|bitte|m(?:ö|oe)chte|ich will|brauche|i (?:hereby )?request|can (?:you|someone|anyone)|"
    r"could (?:you|someone|anyone)|"
    r"k(?:ö|oe)nn(?:en|t(?:en|est)?)? (?:sie|du|ihr|jemand|man)|kann (?:jemand|man))|^\s*(?:refund|erstatte)\b|"
    r"\bmy money back|\bgeld zur(?:ü|ue)ck",
    re.I,
)
# An ask to have the refund checked or reviewed (fix round I-2): evaluate first; request only if it needs approval
# (that queues it for a person). A standard refund is approved at once when requested, so it is only evaluated.
# The review verb must govern the refund, in either order (German puts the verb last), within one clause: a
# passing "I checked ..." in a plain ask does not count (re-review N-1).
_REVIEW_VERB = (
    r"(?:check|review|look (?:at|into)|have a look|(?:ü|ue)berpr(?:ü|ue)f|pr(?:ü|ue)f|nachseh|anseh|anschau)\w*"
)
_REFUND_NOUN = r"(?:refund|(?:r(?:ü|ue)ck)?erstattung)\w*"
_REVIEW = re.compile(
    rf"\b{_REVIEW_VERB}[^,.;!?]{{0,40}}?\b{_REFUND_NOUN}|\b{_REFUND_NOUN}[^,.;!?]{{0,40}}?\b{_REVIEW_VERB}",
    re.I,
)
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
        step = next_step(text, results)
        if step is not None:
            name, args = step
            yield ToolUse(name, args, f"tpl_{len(results) + 1}")
            return
        order = _ORDER.search(text)
        yield TextDelta(_reply(results, order.group(0) if order else "", lang))


def _current_turn(messages: list[dict[str, Any]]) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    """The latest plain-text customer message and the (tool name, result data) pairs after it, in order."""
    start = max(
        (i for i, m in enumerate(messages) if m["role"] == "user" and isinstance(m["content"], str)), default=-1
    )
    text = unwrap(messages[start]["content"]) if start >= 0 else ""  # a model reads the data inside the block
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


def plan_tools(text: str) -> Plan:
    order = _ORDER.search(text)
    order_args = {"order_id": order.group(0)} if order else None
    if _REFUND.search(text) and order_args:
        if _NO_REFUND.search(text):
            return [("lookup_order", order_args)]
        if any(r.search(text) for r in (_CONDITION, _ELIGIBILITY, _STATUS)) or not _ASKS.search(text):
            return [("evaluate_refund", order_args)]  # read-only: a question or a condition is not a request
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


def is_review_ask(text: str) -> bool:
    """A refund the customer asks to have checked or reviewed (it plans evaluate, then request; see next_step)."""
    plan = plan_tools(text)
    return bool(plan) and plan[-1][0] == "request_refund" and _REVIEW.search(text) is not None


def next_step(text: str, results: list[tuple[str, dict[str, Any]]]) -> tuple[str, dict[str, Any]] | None:
    """The plan's next tool call, or None. A review ask requests the refund only if evaluate_refund said its kind is
    "needs_approval" (rule 4 of the chat prompt)."""
    plan = plan_tools(text)
    if len(results) >= len(plan) or _stop(results):
        return None
    name, args = plan[len(results)]
    if name == "request_refund" and is_review_ask(text):
        evaluated = next((data for tool, data in results if tool == "evaluate_refund"), {})
        if evaluated.get("kind") != "needs_approval":
            return None
    return name, args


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
