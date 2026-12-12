"""Hotel time. Every API answer carries hotel_time; decisions use it, never the wall clock.

Times are kept as float minutes since midnight (06:00 -> 360.0).
Between API answers, `now()` extrapolates with the measured speed of the hotel clock.
"""
from __future__ import annotations

import re
import time

DAY_START = 6 * 60
DAY_END = 22 * 60
_HHMM = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def to_minutes(value) -> float | None:
    """Parse '08:30', '2026-12-12T08:30:00Z', 510 or '510' into minutes since midnight."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    m = _HHMM.search(s)
    if m:
        h, mi, sec = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        return h * 60 + mi + sec / 60
    try:
        return float(s)
    except ValueError:
        return None


def fmt(minutes: float | None) -> str:
    if minutes is None:
        return "--:--"
    m = int(round(minutes))
    return f"{m // 60:02d}:{m % 60:02d}"


class HotelClock:
    def __init__(self) -> None:
        self.last_hotel: float | None = None
        self.last_real: float = 0.0
        self.rate: float | None = None          # hotel minutes per real second
        self._anchor: tuple[float, float] | None = None

    def observe(self, hotel_time) -> None:
        m = to_minutes(hotel_time)
        if m is None:
            return
        now = time.monotonic()
        if self._anchor is None:
            self._anchor = (m, now)
        else:
            m0, t0 = self._anchor
            if now - t0 >= 4.0 and m > m0:
                r = (m - m0) / (now - t0)
                self.rate = r if self.rate is None else 0.7 * self.rate + 0.3 * r
                self._anchor = (m, now)
        if self.last_hotel is None or m >= self.last_hotel - 0.01:
            self.last_hotel = m
            self.last_real = now

    def now(self) -> float:
        if self.last_hotel is None:
            return float(DAY_START)
        if not self.rate:
            return self.last_hotel
        drift = self.rate * (time.monotonic() - self.last_real)
        return self.last_hotel + min(drift, 15.0)

    def real_seconds(self, hotel_minutes: float) -> float | None:
        """How many real seconds a span of hotel minutes takes, if the speed is known."""
        return hotel_minutes / self.rate if self.rate else None
