"""refund_ledger.auto_approved, reversed_by, reversed_at (SA-19, re-review Minor 8 and 10).

- auto_approved: the rules approved the refund on their own. Only these rows are listed for review and may be
  reversed. Rows from before migration 0005 have no approver recorded, so `decided_by IS NULL` cannot tell a human
  approval from an automatic one. The backfill uses structure instead: an automatic approval never had an approval
  token, while a human approval always redeemed one. So an approved (or reversed) row with no approver and no
  token is marked TRUE; every other old row stays NULL, which counts as NOT automatic.
- reversed_by / reversed_at: who reversed it. reviewed_by / reviewed_at keep the reviewer.

Columns are nullable (instant, re-runnable with IF NOT EXISTS); the backfill only touches rows still NULL.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

_COLUMNS = (
    sa.Column("auto_approved", sa.Boolean()),
    sa.Column("reversed_by", sa.String(64)),
    sa.Column("reversed_at", sa.DateTime(timezone=True)),
)
_BACKFILL = """
UPDATE refund_ledger AS r SET auto_approved = TRUE
WHERE r.auto_approved IS NULL AND r.status IN ('approved', 'reversed') AND r.decided_by IS NULL
  AND NOT EXISTS (SELECT 1 FROM approval_tokens t WHERE t.refund_id = r.id)
"""


def upgrade() -> None:
    for column in _COLUMNS:
        op.add_column("refund_ledger", column, if_not_exists=True)
    op.execute(_BACKFILL)


def downgrade() -> None:
    for column in reversed(_COLUMNS):
        op.drop_column("refund_ledger", column.name)
