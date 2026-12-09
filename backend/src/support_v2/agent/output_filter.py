"""Output filter: the last check before a reply leaves the server. Fails closed (the caller hands off to a person).

The reply text is the only model-controlled output: every `token` event, the stored assistant message and the
WhatsApp reply are built from it in the graph's `route` node, which runs this filter after the PII reply mask. Other
events (tool summaries, approval_queued, errors) are built by code from fixed text and database values.

Blocked (reasons go to the log, never to the client):
- `prompt_text`: any 8 consecutive words of the system prompt, the tool descriptions or the spotlight marker
  (prompts/chat_system.md, tools.yaml, untrusted.yaml). The customer-facing templates (templates.yaml) are excluded:
  they are the fixed replies themselves; any window they share with the prompts is excluded too;
- `secret`: a configured secret (JWT secret, admin token, WhatsApp secret, approver signing key, Langfuse secret, the
  database and Redis passwords, ANTHROPIC_API_KEY), only values of at least MIN_SECRET_CHARS characters (the dev
  database password is 4 characters and would block ordinary words);
- `approval_token` (43 url-safe characters, mixed case), `jwt`, `token_hash` (64 hex digits);
- `foreign_customer_id` (a `c-` id other than the signed-in customer's), `internal_id` (WhatsApp session ids);
- `delimiter`: the spotlight block markers.
"""

import os
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import yaml
from sqlalchemy.engine import make_url

from support_v2.core.config import Settings

PROMPTS = Path(__file__).parent / "prompts"
WINDOW_WORDS = 8
MIN_SECRET_CHARS = 12
_WORD = re.compile(r"[a-z0-9äöüß]+")
_TOKEN_SHAPE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])")
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]+")
_HEX64 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
# Any case, and "-", "_" or spaces between "c" and the 10 hex digits (review Minor 11); normalised before comparing.
_CUSTOMER_ID = re.compile(r"\bc\s*[-_]?\s*([0-9a-f]{10})\b", re.I)
_INTERNAL_ID = re.compile(r"\bwa-[0-9a-f]{20,64}\b", re.I)  # WhatsApp session ids are wa- + 32 hex (SA-11)
_DELIMITER = re.compile(r"<<\s*/?\s*untrusted|untrusted:[a-z]{12}|is untrusted DATA from", re.I)


@dataclass(frozen=True)
class OutputVerdict:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def _windows(text: str) -> set[tuple[str, ...]]:
    words = _WORD.findall(text.lower())
    return {tuple(words[i : i + WINDOW_WORDS]) for i in range(len(words) - WINDOW_WORDS + 1)}


def _yaml_strings(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _yaml_strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _yaml_strings(v)]
    return []


@cache
def prompt_windows() -> frozenset[tuple[str, ...]]:
    """8-word windows of the model-facing prompt files, minus any window a customer-facing template also has."""
    secret_text = (PROMPTS / "chat_system.md").read_text(encoding="utf-8")
    for name in ("tools.yaml", "untrusted.yaml"):
        secret_text += "\n" + "\n".join(_yaml_strings(yaml.safe_load((PROMPTS / name).read_text(encoding="utf-8"))))
    templates = "\n".join(_yaml_strings(yaml.safe_load((PROMPTS / "templates.yaml").read_text(encoding="utf-8"))))
    return frozenset(_windows(secret_text) - _windows(templates))


def _password(url: str | None) -> str | None:
    if not url:
        return None
    try:
        return make_url(url.replace("rediss://", "redis://", 1)).password
    except Exception:
        return None


def secret_values(settings: Settings) -> frozenset[str]:
    values = (
        settings.jwt_secret,
        settings.admin_token,
        settings.whatsapp_app_secret,
        settings.approver_signing_key,
        settings.langfuse_secret_key,
        _password(settings.database_url),
        _password(settings.redis_url),
        os.environ.get("ANTHROPIC_API_KEY"),
    )
    return frozenset(v for v in values if v and len(v) >= MIN_SECRET_CHARS)


class OutputFilter:
    def __init__(self, settings: Settings) -> None:
        self._secrets = secret_values(settings)
        self._windows = prompt_windows()

    def check(self, text: str, customer_id: str) -> OutputVerdict:
        reasons = []
        if self._windows & _windows(text):
            reasons.append("prompt_text")
        if any(s in text for s in self._secrets):
            reasons.append("secret")
        if any(_mixed_case(m.group(0)) for m in _TOKEN_SHAPE.finditer(text)):
            reasons.append("approval_token")
        if _JWT.search(text):
            reasons.append("jwt")
        if _HEX64.search(text):
            reasons.append("token_hash")
        if any(f"c-{m.group(1).lower()}" != customer_id for m in _CUSTOMER_ID.finditer(text)):
            reasons.append("foreign_customer_id")
        if _INTERNAL_ID.search(text):
            reasons.append("internal_id")
        if _DELIMITER.search(text):
            reasons.append("delimiter")
        return OutputVerdict(ok=not reasons, reasons=reasons)


def _mixed_case(value: str) -> bool:
    return any(c.islower() for c in value) and any(c.isupper() for c in value)
