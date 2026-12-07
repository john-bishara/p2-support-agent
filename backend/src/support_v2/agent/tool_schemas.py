"""Tool schemas shown to the model (Anthropic tool format) and a strict validator for the model's arguments.

No schema has an identity parameter: who the tools act for comes only from the server-side ToolContext. The
validator rejects anything the schema does not allow (extra keys included) with an error message, never an exception,
and never echoes argument values back.
"""

import re
from pathlib import Path
from typing import Any

import yaml

PROMPTS_FILE = Path(__file__).parent / "prompts" / "tools.yaml"
ORDER_ID_PATTERN = r"^\d{4}$"
INT32_MAX = 2_147_483_647
_ORDER_ID_RE = re.compile(r"\d{4}", re.ASCII)  # ASCII: "١٠٠١" (Arabic-Indic digits) is not an order number
_MAX_NAME_IN_ERROR = 40

# Argument names per tool, in order. Every argument is required.
_ARGS: dict[str, tuple[str, ...]] = {
    "lookup_order": ("order_id",),
    "evaluate_refund": ("order_id",),
    "request_refund": ("order_id",),
    "list_free_slots": (),
    "reschedule_delivery_slot": ("order_id", "slot_id"),
}
TOOL_NAMES = tuple(_ARGS)


def _property(arg: str, description: str) -> dict[str, Any]:
    if arg == "order_id":
        return {"type": "string", "pattern": ORDER_ID_PATTERN, "description": description}
    return {"type": "integer", "minimum": 1, "maximum": INT32_MAX, "description": description}


def _build_schemas(texts: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "description": texts[name]["description"],
            "input_schema": {
                "type": "object",
                "properties": {arg: _property(arg, texts[name][arg]) for arg in args},
                "required": list(args),
                "additionalProperties": False,
            },
        }
        for name, args in _ARGS.items()
    ]


TOOL_SCHEMAS: list[dict[str, Any]] = _build_schemas(yaml.safe_load(PROMPTS_FILE.read_text(encoding="utf-8")))


def _short(name: object) -> str:
    text = str(name)
    return text if len(text) <= _MAX_NAME_IN_ERROR else text[:_MAX_NAME_IN_ERROR] + "..."


def _check_value(arg: str, value: object) -> str | None:
    if arg == "order_id":
        if not isinstance(value, str):
            return "wrong type for order_id: expected string"
        return None if _ORDER_ID_RE.fullmatch(value) else "order_id must be a 4-digit order number"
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
    extra = sorted(str(k) for k in args if k not in allowed)
    if extra:
        return "unexpected argument: " + ", ".join(_short(k) for k in extra[:3])
    for arg in allowed:
        if arg not in args:
            return f"missing argument: {arg}"
        error = _check_value(arg, args[arg])
        if error:
            return error
    return None
