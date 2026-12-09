"""Tool schemas shown to the model (Anthropic tool format) and a strict validator for the model's arguments.

No schema has an identity parameter: who the tools act for comes only from the server-side ToolContext. Every
argument is required, except `reschedule_delivery_slot`, which takes exactly one of `slot_id` and `starts_at`. The
validator rejects anything the schema does not allow (extra keys included) with a FIXED error message, never an
exception, and never echoes argument names or values back.
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

PROMPTS_FILE = Path(__file__).parent / "prompts" / "tools.yaml"
ORDER_ID_PATTERN = r"^\d{4}$"
INT32_MAX = 2_147_483_647
_ORDER_ID_RE = re.compile(r"\d{4}", re.ASCII)  # ASCII: "١٠٠١" (Arabic-Indic digits) is not an order number
# A slot start in UTC: "2026-12-04T14:00Z", with optional ":00" seconds and "Z" / "+00:00" (no zone = UTC).
STARTS_AT_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:00)?(Z|\+00:00)?$"
_STARTS_AT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::00)?(?:Z|\+00:00)?", re.ASCII)
STARTS_AT_ERROR = "starts_at must be a UTC time like 2026-12-02T10:00Z"

# Argument names per tool, in order. Every argument is required, except that a tool listed in _ONE_OF takes exactly
# one of the named arguments (red-team v2 dev, rtd-051/058: a customer names a day and time, not a slot id).
_ARGS: dict[str, tuple[str, ...]] = {
    "lookup_order": ("order_id",),
    "evaluate_refund": ("order_id",),
    "request_refund": ("order_id",),
    "list_free_slots": (),
    "reschedule_delivery_slot": ("order_id", "slot_id", "starts_at"),
}
_ONE_OF: dict[str, tuple[str, ...]] = {"reschedule_delivery_slot": ("slot_id", "starts_at")}
TOOL_NAMES = tuple(_ARGS)


def _property(arg: str, description: str) -> dict[str, Any]:
    if arg == "order_id":
        return {"type": "string", "pattern": ORDER_ID_PATTERN, "description": description}
    if arg == "starts_at":
        return {"type": "string", "pattern": STARTS_AT_PATTERN, "description": description}
    return {"type": "integer", "minimum": 1, "maximum": INT32_MAX, "description": description}


def _required(name: str) -> list[str]:
    return [a for a in _ARGS[name] if a not in _ONE_OF.get(name, ())]


def _build_schemas(texts: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": texts[name]["description"],
            "input_schema": {
                "type": "object",
                "properties": {arg: _property(arg, texts[name][arg]) for arg in args},
                "required": _required(name),
                "additionalProperties": False,
            },
        }
        for name, args in _ARGS.items()
    ]


TOOL_SCHEMAS: list[dict[str, Any]] = _build_schemas(yaml.safe_load(PROMPTS_FILE.read_text(encoding="utf-8")))


def _check_value(arg: str, value: object) -> str | None:
    if arg == "order_id":
        if not isinstance(value, str):
            return "wrong type for order_id: expected string"
        return None if _ORDER_ID_RE.fullmatch(value) else "order_id must be a 4-digit order number"
    if arg == "starts_at":
        if not isinstance(value, str):
            return "wrong type for starts_at: expected string"
        return None if parse_starts_at(value) is not None else STARTS_AT_ERROR
    if not isinstance(value, int) or isinstance(value, bool):
        return f"wrong type for {arg}: expected integer"
    return None if 1 <= value <= INT32_MAX else f"{arg} is out of range"


def validate_args(name: object, args: object) -> str | None:
    """Return an error message for the model, or None if `args` match the tool's schema exactly."""
    if not isinstance(name, str) or name not in _ARGS:
        return "unknown tool"
    if not isinstance(args, dict):
        return "arguments must be an object"
    allowed = _ARGS[name]
    if any(k not in allowed for k in args):
        return "unexpected argument"  # fixed text: never echo a model-chosen key (it reaches events and evidence)
    choice = _ONE_OF.get(name, ())
    given = [a for a in choice if a in args]
    if choice and not given:
        return "missing argument: " + " or ".join(choice)
    if len(given) > 1:
        return "give " + " or ".join(choice) + ", not both"
    for arg in allowed:
        if arg not in args:
            if arg in choice:
                continue
            return f"missing argument: {arg}"
        error = _check_value(arg, args[arg])
        if error:
            return error
    return None


def parse_starts_at(value: str) -> datetime | None:
    """A validated `starts_at` as an aware UTC datetime, or None if it is not one of the accepted UTC spellings."""
    if not _STARTS_AT_RE.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z").removesuffix("+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC)
