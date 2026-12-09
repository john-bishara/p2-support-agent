import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex06_sliding_window import SlidingWindow  # noqa: E402


def test_21st_request_refused_then_allowed_after_window():
    w = SlidingWindow(limit=20, window_s=60)
    assert [w.allow(1_000 + i) for i in range(21)] == [True] * 20 + [False]
    assert w.allow(1_000 + 59_000) is False
    assert w.allow(1_000 + 60_000) is True  # the request at t=1000 is exactly 60 s old: outside the window


def test_refused_requests_are_not_recorded():
    w = SlidingWindow(limit=2, window_s=10)
    assert w.allow(0) and w.allow(1)
    assert not w.allow(5) and not w.allow(6)
    assert w.allow(10_001)  # only the two recorded ones expire; refusals left nothing behind
