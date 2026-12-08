"""Chat history for the model: the session's last stored messages (masked), as alternating user/assistant turns.

Placeholders (a message refused before masking, or one flagged as prompt injection) never enter the history, so a
flagged text cannot reach the model one turn later.
"""

from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from support_v2.agent.tools import ToolContext
from support_v2.db.models import Message
from support_v2.domain.tx import run_in_transaction

HISTORY_MESSAGES = 10
NOT_STORED = "[not stored: refused before masking]"
WITHHELD = "[withheld: flagged as prompt injection]"
NOT_JUDGED = "[withheld: not judged (guard unavailable)]"  # the learned guard failed or timed out (review M7)


async def load_history(tool: ToolContext, limit: int = HISTORY_MESSAGES) -> list[dict[str, Any]]:
    """The session's last `limit` stored messages (masked), as alternating user/assistant turns."""
    stmt = (
        select(Message.role, Message.content_masked)
        .where(Message.session_id == tool.session_id, Message.customer_id == tool.customer_id)
        .order_by(Message.id.desc())
        .limit(limit)
    )

    async def read(session: AsyncSession) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in (await session.execute(stmt)).all()]

    rows = await run_in_transaction(tool.session_factory, read)
    return _alternate(reversed(rows))


def _alternate(rows: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    """The model API needs user/assistant alternation starting with user: merge repeats, drop empty rows."""
    out: list[dict[str, Any]] = []
    for role, content in rows:
        if not content.strip() or content in (NOT_STORED, WITHHELD, NOT_JUDGED) or role not in ("user", "assistant"):
            continue
        if not out and role == "assistant":
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + content
        else:
            out.append({"role": role, "content": content})
    if out and out[-1]["role"] == "user":
        out.pop()  # an unanswered message: the new message follows as the next user turn
    return out
