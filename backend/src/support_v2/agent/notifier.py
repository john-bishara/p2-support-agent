"""Hand the plaintext approval token to a human channel, never to the model or the chat.

The token is the only way to approve a pending refund (the DB keeps only its SHA-256), so it goes straight from the
refund tool to an `ApprovalNotifier`. `OutboxApprovalNotifier` is a SIMULATED approver e-mail, in two parts (SA-03):
- the OUTBOX notice `data/approval_outbox/<ledger_id>.json` (gitignored): order, amount and the token's SHA-256 only.
  The admin API lists these; a reader of the API therefore cannot approve anything.
- the MAILBOX letter `<mailbox>/<ledger_id>.json`: the same plus the plaintext token. This stands in for the approver's
  own inbox: no endpoint serves it.
"""

import asyncio
import hashlib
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
    """Simulated approver e-mail: the hash-only notice into `directory`, the token letter into `mailbox`
    (default `directory / "mailbox"`). The outbox is written first: if it fails, no letter exists either."""

    def __init__(self, directory: Path = DEFAULT_OUTBOX_DIR, mailbox: Path | None = None) -> None:
        self.directory = directory
        self.mailbox = mailbox if mailbox is not None else directory / "mailbox"

    async def notify(self, ledger_id: int, order_id: str, amount_cents: int, token: str) -> None:
        notice = {
            "simulated": True,
            "ledger_id": ledger_id,
            "order_id": order_id,
            "amount": format_eur(amount_cents),
            "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            "created_at": datetime.now(UTC).isoformat(),
        }
        letter = {key: value for key, value in notice.items() if key != "token_sha256"} | {"token": token}
        await asyncio.to_thread(_write, self.directory, ledger_id, json.dumps(notice, indent=2))
        await asyncio.to_thread(_write, self.mailbox, ledger_id, json.dumps(letter, indent=2))


def _write(directory: Path, ledger_id: int, text: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{ledger_id}.json"
    tmp = target.with_suffix(".json.tmp")
    try:
        # 0o600: owner-only, the letter holds a live token (Windows applies only the read-only bit).
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, OUTBOX_FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, target)  # a reader never sees a half-written notice
    finally:
        tmp.unlink(missing_ok=True)  # only still there if the write or the replace failed
