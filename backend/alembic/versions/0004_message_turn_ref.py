"""messages.turn_ref: one stored turn per channel delivery, so a retried WhatsApp attempt replaces its rows.
The index build commits the new column first; if that build fails, the upgrade is simply run again (it is
re-runnable: see upgrade()).

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

INDEX = "uq_messages_turn_ref_role"


def upgrade() -> None:
    # Re-runnable: if an earlier CONCURRENTLY build failed, the column is already committed and a (possibly INVALID)
    # index may be left while alembic still records 0003. The api runs `alembic upgrade head` on every start, so
    # this must succeed again without manual SQL. Dropping a leftover index is safe: upgrade only runs at 0003.
    op.add_column("messages", sa.Column("turn_ref", sa.String(160)), if_not_exists=True)
    # CONCURRENTLY: no write lock on `messages` while the index builds (every chat turn writes there). Postgres
    # refuses it inside a transaction, so it runs in an autocommit block (env.py: one transaction per migration).
    with op.get_context().autocommit_block():
        op.drop_index(INDEX, table_name="messages", postgresql_concurrently=True, if_exists=True)
        op.create_index(
            INDEX,
            "messages",
            ["turn_ref", "role"],
            unique=True,
            postgresql_where=sa.text("turn_ref IS NOT NULL"),
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(INDEX, table_name="messages", postgresql_concurrently=True)
    op.drop_column("messages", "turn_ref")
