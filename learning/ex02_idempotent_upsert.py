"""Exercise 2: idempotent upsert.

Seeding must be safe to run twice. Implement `upsert_counts`: given a list of rows (dicts with an "id" key)
and the set of ids already in the "table", return (inserted, skipped) and the new set of ids. Rows whose id
is already present are skipped (this mirrors Postgres INSERT ... ON CONFLICT DO NOTHING). Duplicates inside
`rows` count once.
"""


def upsert_counts(rows: list[dict[str, str]], existing_ids: set[str]) -> tuple[int, int, set[str]]:
    """Return (inserted, skipped, ids_after)."""
    raise NotImplementedError("John: implement the idempotent upsert")
