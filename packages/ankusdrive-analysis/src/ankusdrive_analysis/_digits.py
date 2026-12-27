"""How an answer is rounded: fixed decimals alone turn a watch part's 0.02 N.m into 0.0."""
from __future__ import annotations

import math


def sig(value, decimals: int = 0):
    """``value`` rounded to ``decimals`` places, and never to fewer than six significant digits. None, zero
    and infinity pass. Not for a difference that ought to be zero: its last bits would show."""
    if not value or not math.isfinite(value):
        return value
    return round(value, max(decimals, 5 - math.floor(math.log10(abs(value)))))


def given(**values) -> dict:
    """Those of these arguments the caller gave, to be echoed as they were and not rounded."""
    return {name: value for name, value in values.items() if value is not None}
