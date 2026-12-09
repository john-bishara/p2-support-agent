"""The spend ledger from async code: blocking file I/O in the executor, safe under cancellation (judge review I1, I6).

- `reserve_shielded`: the reserve runs in a worker thread and is shielded. If the caller is cancelled while the
  thread holds or waits for the ledger lock, the thread still finishes the reserve; a done-callback then releases
  that reservation (settles it at USD 0), so a cancelled call never leaves a hold behind.
- `settle_shielded`: an awaited settle in the executor, shielded. A cancel while it waits (also while it is still
  queued behind busy workers) no longer cancels the settle itself: it runs anyway (re-review R1). `then` runs after
  the ledger settle in the same job (the chat model's spend meter: the ledger is the hard cap, the meter a log).
- `settle_soon`: hand a settle to the executor without awaiting it, for a cancelled task (which must not await) or a
  done-callback (which runs on the loop thread). The settle takes the ledger's file lock, which can poll for seconds:
  it never runs on the event loop. A failed settle is logged (the error class only).
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from support_v2.spend.ledger import Reservation, RunBudget, SpendRefused

log = logging.getLogger("support_v2.spend")

async def reserve_shielded[T: tuple[RunBudget, Any]](reserve: Callable[[], T]) -> T:
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, reserve)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        future.add_done_callback(_release)
        raise


def _release(future: "asyncio.Future[Any]") -> None:
    if future.cancelled() or future.exception() is not None:  # retrieved: no "never retrieved" warning
        return
    budget, held = future.result()
    settle_soon(budget, held, 0.0, future.get_loop())


def _settle_job(budget: RunBudget, held: Reservation, usd: float, then: Callable[[], None] | None) -> None:
    budget.settle(held, usd)  # first: the ledger is the hard cap
    if then is not None:
        try:
            then()
        except Exception as exc:  # best effort: the ledger is already settled
            log.error("after the ledger settle: %s failed", type(exc).__name__)


async def settle_shielded(
    budget: RunBudget, held: Reservation, usd: float, then: Callable[[], None] | None = None
) -> None:
    """Settle in the executor; raises the settle's own error (SpendRefused). A cancel of the caller does not stop it."""
    future = asyncio.get_running_loop().run_in_executor(None, _settle_job, budget, held, usd, then)
    future.add_done_callback(_log_failure)
    await asyncio.shield(future)


def settle_soon(
    budget: RunBudget,
    held: Reservation,
    actual_usd: float,
    loop: asyncio.AbstractEventLoop | None = None,
    then: Callable[[], None] | None = None,
) -> None:
    loop = loop or asyncio.get_running_loop()
    done = loop.run_in_executor(None, _settle_job, budget, held, actual_usd, then)
    done.add_done_callback(_log_failure)


def _log_failure(future: "asyncio.Future[None]") -> None:
    exc = None if future.cancelled() else future.exception()
    if isinstance(exc, SpendRefused):
        log.error("the spend ledger could not settle a call (%s): run close_run by hand", type(exc).__name__)
    elif exc is not None:
        log.error("the spend ledger settle failed (%s)", type(exc).__name__)
