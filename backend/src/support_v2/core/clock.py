"""The business clock: for DATE rules only (the 14-day refund window's "today", delivery-slot checks).

With P2V2_REFERENCE_DATE set, "now" is the reference date at the real time of day; without it, real UTC time. The
date never drifts (not after a real midnight, not after a restart), because it is not derived from the start day.
Approval tokens (issue, redeem, reissue, expiry) and webhook retry timing always use REAL UTC time, never this clock:
a token lifetime must not depend on a shifted clock.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime

from support_v2.core.config import Settings


@dataclass(frozen=True)
class Clock:
    reference_date: date | None = None

    @classmethod
    def for_settings(cls, settings: Settings, real_now: datetime | None = None) -> "Clock":
        """`real_now` is accepted for tests; the clock no longer depends on the day it is built."""
        return cls(settings.reference_date)

    def now(self, real_now: datetime | None = None) -> datetime:
        real = real_now or datetime.now(UTC)
        if self.reference_date is None:
            return real
        return datetime.combine(self.reference_date, real.astimezone(UTC).timetz())

    def today(self) -> date:
        return self.now().date()
