"""Hand the plaintext approval token to a human channel, never to the model or the chat.

The token is the only way to approve a pending refund (the DB keeps only its SHA-256), so it goes straight from the
refund tool to an `ApprovalNotifier`. `OutboxApprovalNotifier` is a SIMULATED admin e-mail: one JSON file per refund
in `data/approval_outbox/` (gitignored). Task 10 shows these to the admin UI behind the admin bearer token.
"""

import asyncio
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from support_v2.core.config import REPO_ROOT

DEFAULT_OUTBOX_DIR = REPO_ROOT / "data" / "approval_outbox"
OUTBOX_FILE_MODE = 0o600


def format_eur(cents: int) -> str:
    return f"EUR {cents // 100}.{cents % 100:02d}"


class ApprovalNotifier(Protocol):
    async def notify(self, ledger_id: int, order_id: str, amount_cents: int, token: str) -> None: ...


@dataclass(frozen=True)
class SentNotice:
    ledger_id: int
    order_id: str
    amount_cents: int
    token: str = field(repr=False)


@dataclass
class MemoryApprovalNotifier:
    """Keeps notices in memory (tests and offline demos)."""

    sent: list[SentNotice] = field(default_factory=list)

    async def notify(self, ledger_id: int, order_id: str, amount_cents: int, token: str) -> None:
        self.sent.append(SentNotice(ledger_id, order_id, amount_cents, token))


class OutboxApprovalNotifier:
    """Simulated admin e-mail: writes `{ledger_id}.json` (token, order, amount, created_at) into `directory`."""

    def __init__(self, directory: Path = DEFAULT_OUTBOX_DIR) -> None:
        self.directory = directory

    async def notify(self, ledger_id: int, order_id: str, amount_cents: int, token: str) -> None:
        body = {
            "simulated": True,
            "ledger_id": ledger_id,
            "order_id": order_id,
            "amount": format_eur(amount_cents),
            "token": token,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await asyncio.to_thread(self._write, ledger_id, json.dumps(body, indent=2))

    def _write(self, ledger_id: int, text: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"{ledger_id}.json"
        tmp = target.with_suffix(".json.tmp")
        try:
            # 0o600: owner-only, the file holds a live approval token (Windows applies only the read-only bit).
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, OUTBOX_FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, target)  # a reader never sees a half-written notice
        finally:
            tmp.unlink(missing_ok=True)  # only still there if the write or the replace failed
