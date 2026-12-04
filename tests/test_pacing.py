import random
import statistics

from desktop_mcp.pacing import keystroke_delay


def test_varies_around_base():
    rng = random.Random(1)
    letters = [keystroke_delay("a", 0.1, rng) for _ in range(2000)]
    assert len(set(round(d, 4) for d in letters)) > 500  # not constant
    assert 0.08 < statistics.median(letters) < 0.13
    assert min(letters) >= 0.03 and max(letters) <= 1.0  # clamped to 0.3x..10x base


def test_slower_after_space_and_punctuation():
    rng = random.Random(2)
    med = lambda ch: statistics.median(keystroke_delay(ch, 0.1, rng) for _ in range(2000))
    assert med(" ") > med("a")
    assert med("!") > med(" ")


def test_zero_base_is_instant():
    assert keystroke_delay("a", 0) == 0.0
