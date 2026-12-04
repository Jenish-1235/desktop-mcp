"""Human-like keystroke timing. Pure functions so they can be tested without macOS."""

from __future__ import annotations

import random


def keystroke_delay(ch: str, base: float, rng: random.Random | None = None) -> float:
    """Seconds to wait after typing `ch`, varying around `base` the way people type:
    jitter on every key, longer after spaces and punctuation, and the occasional short pause."""
    if base <= 0:
        return 0.0
    rng = rng or random
    d = base * rng.lognormvariate(0, 0.35)  # median = base, right-skewed like real typing
    if ch == " ":
        d *= rng.uniform(1.2, 1.8)
    elif ch in ".,!?;:":
        d *= rng.uniform(1.8, 3.0)
    if rng.random() < 0.04:  # brief hesitation now and then
        d += base * rng.uniform(3, 6)
    return min(max(d, base * 0.3), base * 10)
