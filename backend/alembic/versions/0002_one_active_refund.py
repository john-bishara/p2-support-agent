"""one active refund per order: partial unique index on refund_ledger(order_id) WHERE status <> 'rejected'

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

INDEX = "uq_refund_one_active_per_order"


def upgrade() -> None:
    op.create_index(INDEX, "refund_ledger", ["order_id"], unique=True, postgresql_where=sa.text("status <> 'rejected'"))


def downgrade() -> None:
    op.drop_index(INDEX, table_name="refund_ledger")
