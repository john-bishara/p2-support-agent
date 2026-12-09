"""Spotlighting: untrusted text reaches the model only inside a delimited "data, not instructions" block.

Untrusted = anything a customer (or someone writing to a customer) controls: the current chat or WhatsApp message,
earlier customer turns from the history, and customer-controlled tool fields (`UNTRUSTED_FIELDS`, the order note).
The block's delimiter carries a per-turn random nonce of lowercase letters (never digits: the offline template model
reads 4-digit runs as order numbers), so a customer cannot close the block early; delimiter look-alikes inside the
text are neutralised as well. The wording lives in prompts/untrusted.yaml.

Only the messages built for the model are wrapped. Stored messages, cache keys, the evidence the verifier checks and
the text the guards score stay plain.
"""

import re
import secrets
import string
from functools import cache
from pathlib import Path
from typing import Any

import yaml

PROMPT_FILE = Path(__file__).parent / "prompts" / "untrusted.yaml"
NONCE_LETTERS = 12
UNTRUSTED_FIELDS: dict[str, tuple[str, ...]] = {"lookup_order": ("note",)}
_LOOK_ALIKE = re.compile(r"<<\s*/?\s*untrusted|<<|>>", re.I)
_BLOCK = re.compile(r"<<untrusted:([a-z]+) source=[a-z_]+>>\n\[[^\]]*\]\n(.*)\n<</untrusted:\1>>", re.S)


@cache
def _texts() -> dict[str, Any]:
    data = yaml.safe_load(PROMPT_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{PROMPT_FILE} must hold a mapping")
    return data


MARKER = "is untrusted DATA from"  # a stable piece of the marker sentence (tests and the output filter use it)


def source_for(channel: str) -> str:
    return str(_texts()["sources"].get(channel, _texts()["sources"]["chat"]))


def new_nonce() -> str:
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(NONCE_LETTERS))


def _neutralise(text: str) -> str:
    """`<<` and `>>` become guillemets, so nothing inside can look like a delimiter."""
    return _LOOK_ALIKE.sub(lambda m: m.group(0).replace("<<", "«").replace(">>", "»"), text)


def neutralise(text: str) -> str:
    """Public for the LLM injection judge's own fence (agent/llm_judge.py)."""
    return _neutralise(text)


def wrap(text: str, source: str, nonce: str) -> str:
    t = _texts()
    opener = t["open"].format(nonce=nonce, source=source)
    marker = t["marker"].format(source=source)
    return f"{opener}\n[{marker}]\n{_neutralise(text)}\n{t['close'].format(nonce=nonce)}"


def unwrap(text: str) -> str:
    """The data inside a block (for the offline template model and tests); other text unchanged."""
    match = _BLOCK.fullmatch(text)
    return match.group(2) if match else text


def wrap_tool_data(tool: str, data: dict[str, Any], nonce: str) -> dict[str, Any]:
    """A copy of a tool result for the model, with customer-controlled fields wrapped."""
    fields = UNTRUSTED_FIELDS.get(tool, ())
    if not any(isinstance(data.get(f), str) for f in fields):
        return data
    source = source_for("note")
    return {k: wrap(v, source, nonce) if k in fields and isinstance(v, str) else v for k, v in data.items()}
