"""Reading times out of a notice: when it must be done, and how long it must hold."""
from __future__ import annotations

import re

from .clock import to_minutes

_NUM = {"one": 1, "an": 1, "a": 1, "two": 2, "three": 3, "four": 4, "half an": 0.5, "half": 0.5}


def notice_deadline(text: str) -> float | None:
    m = re.search(r"(?:by|before|until|at|deadline[: ]*)\s*(\d{1,2}:\d{2})", text, re.I)
    return to_minutes(m.group(1)) if m else None


def notice_hold_until(text: str, deadline: float | None) -> float | None:
    """'... and stay that way for one hour' -> deadline + 60."""
    if deadline is None:
        return None
    m = re.search(r"for\s+(\d+(?:\.\d+)?|half an|one|an|a|two|three|four)\s+(hours?|minutes?|mins?)", text, re.I)
    if m:
        n = m.group(1).lower()
        qty = float(n) if n[0].isdigit() else _NUM.get(n, 1)
        return deadline + qty * (60 if m.group(2).lower().startswith("h") else 1)
    m = re.search(r"until\s+(\d{1,2}:\d{2})", text, re.I)
    if m and to_minutes(m.group(1)) and to_minutes(m.group(1)) > deadline:
        return to_minutes(m.group(1))
    return None
