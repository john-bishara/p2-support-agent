"""Approval queue, roles and tokens."""

from __future__ import annotations

from typing import Any


class ApprovalError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def required_role(amount_eur: Any, policy: Any) -> str:
    raise NotImplementedError


class ApprovalStore:
    def __init__(self, db: Any, policy: Any, outbox_dir: Any) -> None:
        self.db = db
