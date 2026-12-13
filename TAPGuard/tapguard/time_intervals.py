"""Exact integer interval helpers for uncertain action durations."""
from __future__ import annotations


def percent_interval(delay: int, percent: int) -> tuple[int, int]:
    """Return [floor(d*(1-p/100)), ceil(d*(1+p/100))] using integers only."""
    d = max(0, int(delay))
    p = int(percent)
    if not 0 <= p <= 100:
        raise ValueError("percent must be between 0 and 100")
    lo = d * (100 - p) // 100
    hi = (d * (100 + p) + 99) // 100
    return lo, hi
