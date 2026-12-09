"""Customer-written tool fields (`UNTRUSTED_FIELDS`, the order note) before they go to the model.

Each field is cut to the input cap, cleaned like a chat message, checked by the injection rules and PII-masked with
the same masker as the customer's own text (their known names included). A field the rules flag is replaced by a fixed
placeholder, so it never reaches the model (security review M-1). The model-bound copy only: the tool's own result,
and so the verifier's evidence, is unchanged (customer-written fields are no evidence anyway).
"""

from dataclasses import dataclass, field
from typing import Any

from support_v2.agent.injection_guard import check_injection
from support_v2.agent.spotlight import UNTRUSTED_FIELDS
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.pii_masker import mask_text
from support_v2.core.text_normalize import clean_text

NOTE_WITHHELD = "[note withheld: flagged by the injection check]"
WITHHELD_KIND = "order_note_withheld"  # the guardrail_event kind


@dataclass(frozen=True)
class Screened:
    data: dict[str, Any]  # the copy for the model
    withheld: dict[str, list[str]] = field(default_factory=dict)  # flagged field -> rule names (for the log only)


def screen_tool_data(tool: str, data: dict[str, Any], names: tuple[str, ...]) -> Screened:
    fields = [f for f in UNTRUSTED_FIELDS.get(tool, ()) if isinstance(data.get(f), str)]
    if not fields:
        return Screened(data)
    out, withheld = dict(data), {}
    for name in fields:
        text = clean_text(data[name][:MAX_INPUT_CHARS])[:MAX_INPUT_CHARS]  # the checks refuse longer text
        verdict = check_injection(text)
        if verdict.flagged:
            out[name], withheld[name] = NOTE_WITHHELD, verdict.rules
        else:
            out[name] = mask_text(text, list(names)).text[:MAX_INPUT_CHARS]  # masking can grow it
    return Screened(out, withheld)
