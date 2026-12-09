"""Move the reverser out of reviewed_by on rows reversed before 0007 (re-review 2, Minor 3).

Under 0006 a reversal wrote the reverser into reviewed_by / reviewed_at (overwriting the reviewer, if any); 0007
added reversed_by / reversed_at but did not move it. Data only, for rows still `reversed` with no reversed_by:

1. With an `approval.reverse` audit row that says "reversed" for the refund (the audit row is written in the same
   transaction as the reversal, so it exists for every reversal made by the app): reversed_by / reversed_at come
   from its actor and time, and reviewed_by / reviewed_at from the last `approval.review` row that says "reviewed"
   before it (NULL if there is none: the refund was never confirmed).
2. Without one (a row changed by hand): reversed_by / reversed_at = reviewed_by / reviewed_at, the best guess, and
   the reviewer columns stay as they are; whether someone also reviewed it cannot be told.

Re-runnable (it only touches rows whose reversed_by is still NULL). The downgrade changes nothing: the data stays
valid under 0007.

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

_FROM_AUDIT = """
WITH reversal AS (
    SELECT DISTINCT ON ((a.detail->>'refund_id')::int)
           (a.detail->>'refund_id')::int AS refund_id, a.detail->>'actor' AS actor, a.ts
    FROM audit_log a
    WHERE a.event = 'approval.reverse' AND a.detail->>'result' = 'reversed'
    ORDER BY (a.detail->>'refund_id')::int, a.ts DESC, a.id DESC
)
UPDATE refund_ledger AS r
SET reversed_by = v.actor,
    reversed_at = v.ts,
    reviewed_by = (SELECT a.detail->>'actor' FROM audit_log a
                   WHERE a.event = 'approval.review' AND a.detail->>'result' = 'reviewed'
                     AND (a.detail->>'refund_id')::int = r.id AND a.ts <= v.ts
                   ORDER BY a.ts DESC, a.id DESC LIMIT 1),
    reviewed_at = (SELECT a.ts FROM audit_log a
                   WHERE a.event = 'approval.review' AND a.detail->>'result' = 'reviewed'
                     AND (a.detail->>'refund_id')::int = r.id AND a.ts <= v.ts
                   ORDER BY a.ts DESC, a.id DESC LIMIT 1)
FROM reversal v
WHERE v.refund_id = r.id AND r.status = 'reversed' AND r.reversed_by IS NULL
"""
_BEST_GUESS = """
UPDATE refund_ledger SET reversed_by = reviewed_by, reversed_at = reviewed_at
WHERE status = 'reversed' AND reversed_by IS NULL
"""


def upgrade() -> None:
    op.execute(_FROM_AUDIT)
    op.execute(_BEST_GUESS)


def downgrade() -> None:
    """Nothing to undo (see the module docstring)."""
