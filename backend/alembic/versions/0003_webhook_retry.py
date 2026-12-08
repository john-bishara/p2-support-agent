"""webhook retry state: next_attempt_at (when the retry worker may pick the event up) and the stored reply

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

INDEX = "ix_webhook_events_due"


def upgrade() -> None:
    op.add_column("webhook_events", sa.Column("next_attempt_at", sa.DateTime(timezone=True)))
    op.add_column("webhook_events", sa.Column("reply_masked", sa.Text))
    op.create_index(INDEX, "webhook_events", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index(INDEX, table_name="webhook_events")
    op.drop_column("webhook_events", "reply_masked")
    op.drop_column("webhook_events", "next_attempt_at")
