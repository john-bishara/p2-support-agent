"""Fixed customer-facing texts (prompts/templates.yaml), a DE/EN language guess and token chunking."""

import re
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from support_agent.whatsapp import detect_language  # type: ignore[import-untyped, unused-ignore]  # v1, no py.typed

from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.pii_masker import mask_text

TEMPLATES_FILE = Path(__file__).parent / "prompts" / "templates.yaml"
CHUNK_CHARS = 24
_TRUNCATED = " [truncated]"
_PIECE = re.compile(r"\S+\s*|\s+")


@cache
def _texts() -> dict[str, Any]:
    data = yaml.safe_load(TEMPLATES_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{TEMPLATES_FILE} must hold a mapping")
    return data


def reply_text(name: str, lang: str, **values: Any) -> str:
    """The template `name` in `lang` ("de" or "en"; anything else falls back to "en"), filled with `values`."""
    variants = _texts()[name]
    template = variants.get(lang) or variants["en"]
    return str(template).format(**values)


def error_text(code: str) -> str:
    errors = _texts()["errors"]
    return str(errors.get(code, errors["internal"]))


def error_codes() -> list[str]:
    """Every error code a turn can emit (the keys of the error texts)."""
    return sorted(_texts()["errors"])


def guess_lang(text: str) -> str:
    """v1's small DE/EN stop-word vote (ties -> de, the shop's default)."""
    return "en" if detect_language(text) == "en" else "de"


def chunks(text: str) -> list[str]:
    """Split a reply into small pieces for `token` events; joined they give back exactly `text`."""
    out: list[str] = []
    current = ""
    for piece in _PIECE.findall(text):
        if current and len(current) + len(piece) > CHUNK_CHARS:
            out.append(current)
            current = ""
        current += piece
    return [*out, current] if current else out


def mask_reply(text: str, names: tuple[str, ...] = ()) -> str:
    """PII-mask a reply before it is streamed or stored. Above the input cap the text is cut first (mask_text
    refuses longer input)."""
    if len(text) > MAX_INPUT_CHARS:
        return mask_text(text[: MAX_INPUT_CHARS - len(_TRUNCATED)], list(names)).text + _TRUNCATED
    return mask_text(text, list(names)).text
