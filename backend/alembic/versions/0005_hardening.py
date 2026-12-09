"""Hardening columns (security audit 2026-12-08). All nullable, so the upgrade is instant and re-runnable.

- customers.name: the customer's name, so the PII masker masks it anywhere in a message (SA-10). Seeded from the
  synthetic fixtures.
- orders.note: a customer-controlled delivery note. The lookup tool returns it inside an untrusted-data block
  (spotlighting); it is an indirect prompt-injection carrier by design.
- refund_ledger.decided_by / decided_at: the approver who approved or rejected a pending refund (SA-03).
- refund_ledger.reviewed_by / reviewed_at: the human review of an auto-approved standard refund (SA-19).

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("customers", sa.Column("name", sa.String(120))),
    ("orders", sa.Column("note", sa.Text())),
    ("refund_ledger", sa.Column("decided_by", sa.String(64))),
    ("refund_ledger", sa.Column("decided_at", sa.DateTime(timezone=True))),
    ("refund_ledger", sa.Column("reviewed_by", sa.String(64))),
    ("refund_ledger", sa.Column("reviewed_at", sa.DateTime(timezone=True))),
)


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.add_column(table, column, if_not_exists=True)


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        op.drop_column(table, column.name)
