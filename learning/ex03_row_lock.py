"""Exercise 3: why SELECT ... FOR UPDATE prevents double booking.

`book_all` simulates N customers trying to book the same slot. Each "transaction" must hold `lock` while it
checks the slot AND books it (that is what FOR UPDATE gives you in Postgres). Without the lock, two coroutines can
both see "free" before either writes, and both think they won.
"""

import asyncio


async def book_all(customers: list[str]) -> tuple[list[str], str | None]:
    """Run one booking coroutine per customer concurrently on ONE shared slot.

    Return (winners, slot_owner): `winners` lists every customer whose booking succeeded (must be exactly one),
    `slot_owner` is who holds the slot at the end. Put `await asyncio.sleep(0)` between the check and the write
    so the race is real, and use an asyncio.Lock around check+write to make it safe.
    """
    raise NotImplementedError("John: implement check-then-book under an asyncio.Lock")


if __name__ == "__main__":
    print(asyncio.run(book_all(["anna", "ben", "cleo"])))
