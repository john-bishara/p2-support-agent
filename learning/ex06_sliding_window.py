"""Exercise 6: a sliding-window counter without Redis.

`SlidingWindow.allow(now_ms)` returns True and records the request if fewer than `limit` requests happened in the
last `window_s` seconds (counting only timestamps t with now_ms - window_s*1000 < t <= now_ms); otherwise it returns
False and does NOT record the request. Timestamps arrive in non-decreasing order.
Hint: keep a collections.deque of timestamps, pop old ones from the left first, then compare len() with the limit.
"""


class SlidingWindow:
    def __init__(self, limit: int = 20, window_s: int = 60) -> None:
        self.limit = limit
        self.window_s = window_s

    def allow(self, now_ms: int) -> bool:
        """Record and allow the request, or refuse it without recording."""
        raise NotImplementedError("John: drop timestamps older than the window, then check len() < limit")
