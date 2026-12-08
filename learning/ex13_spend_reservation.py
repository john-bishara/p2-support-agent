"""Exercise 13: the pre-call worst-case reservation behind every paid run (PLAN-EXT E1, support_v2.spend.ledger).

Before a paid model call we "hold" its worst-case cost. The call may start only if what is already spent, plus
what other calls are holding right now, plus this call's worst case stays at or under the run's --max-cost.
"""


def may_call(spent_usd: float, held_usd: float, worst_case_usd: float, max_cost_usd: float) -> bool:
    """Return True if a call with this worst case may start without any chance of crossing max_cost_usd.

    spent_usd: measured cost of the calls already finished in this run.
    held_usd: worst cases reserved by calls still running.
    worst_case_usd: this call's worst case (all input tokens plus every allowed output token).
    max_cost_usd: the run's hard cap.
    Hint: one comparison is enough; think about "at or under" versus "under".
    """
    raise NotImplementedError("Exercise 13: implement may_call")
