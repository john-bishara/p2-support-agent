"""refund_status gains 'reversed': a reviewer reverses a refund the rules approved on their own (SA-19, review #6).

A reversed row keeps its place in uq_refund_one_active_per_order (status <> 'rejected'), so the same order cannot be
auto-approved again by asking again: the request path answers "already exists" (refund_service.ACTIVE_STATUSES).

ADD VALUE runs in an autocommit block (like 0004): the label exists before anything could use it, and IF NOT EXISTS
makes the step re-runnable. Postgres cannot drop one enum label, so the downgrade keeps it (0001's downgrade drops
the whole type); a downgraded app never writes it, and a 'reversed' row stays readable as text.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE refund_status ADD VALUE IF NOT EXISTS 'reversed'")


def downgrade() -> None:
    """Keeps the label (see the module docstring)."""
