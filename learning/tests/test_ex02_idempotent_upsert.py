import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex02_idempotent_upsert import upsert_counts  # noqa: E402


def test_first_run_inserts_everything() -> None:
    assert upsert_counts([{"id": "a"}, {"id": "b"}], set()) == (2, 0, {"a", "b"})


def test_second_run_inserts_nothing() -> None:
    assert upsert_counts([{"id": "a"}, {"id": "b"}], {"a", "b"}) == (0, 2, {"a", "b"})


def test_duplicates_in_input_count_once() -> None:
    assert upsert_counts([{"id": "a"}, {"id": "a"}], set()) == (1, 1, {"a"})
