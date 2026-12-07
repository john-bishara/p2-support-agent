import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex03_row_lock import book_all  # noqa: E402


def test_exactly_one_winner() -> None:
    customers = [f"c{i}" for i in range(10)]
    winners, owner = asyncio.run(book_all(customers))
    assert len(winners) == 1
    assert owner == winners[0]


def test_single_customer_wins() -> None:
    assert asyncio.run(book_all(["anna"])) == (["anna"], "anna")
