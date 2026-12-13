"""Fade steps: each call names the next volume and when it is due."""
import pytest

from app.core import fade


@pytest.mark.parametrize('start,end,now,elapsed,duration,curve,volume,due', [
    (0, 20, 0, 50.0, 100.0, 'linear', 10, 50.0),
    (0, 20, 0, 50.0, 100.0, 'gentle', 6, 47.1195),
    (0, 20, 10, 50.0, 100.0, 'linear', 11, 55.0),
    (0, 20, 0, 500.0, 100.0, 'linear', 20, 100.0),
    (0, 20, 0, -5.0, 100.0, 'linear', 1, 5.0),
    (20, 0, 20, 50.0, 100.0, 'linear', 10, 50.0),
    (20, 0, 20, 50.0, 100.0, 'gentle', 13, 47.2427),
    (20, 0, 8, 50.0, 100.0, 'linear', 7, 65.0),
    (20, 0, 20, 500.0, 100.0, 'linear', 0, 100.0),
    (20, 0, 20, -5.0, 100.0, 'linear', 19, 5.0),
    (0, 20, 0, 500.0, 100.0, 'gentle', 20, 100.0),
    (20, 0, 20, 500.0, 100.0, 'gentle', 0, 100.0),
    (0, 20, 10, 50.0, 100.0, 'gentle', 11, 68.8219),
    (20, 0, 4, 50.0, 100.0, 'gentle', 3, 89.04),
    (0, 20, 0, 50.0, 0.0, 'linear', 20, 0.0),
    (5, 5, 5, 1.0, 10.0, 'linear', 5, 0.0),
    (5, 5, 5, 1.0, 10.0, 'gentle', 5, 0.0),
    (4, 8, 4, 3.0, 8.0, 'linear', 5, 2.0),
    (8, 4, 8, 3.0, 8.0, 'linear', 7, 2.0),
    (4, 24, 4, 50.0, 100.0, 'linear', 14, 50.0),
    (4, 24, 4, 50.0, 100.0, 'gentle', 10, 47.1195),
    (24, 4, 24, 50.0, 100.0, 'linear', 14, 50.0),
    (24, 4, 24, 50.0, 100.0, 'gentle', 17, 47.2427),
])
def test_next_fade_target(start, end, now, elapsed, duration, curve, volume, due):
    target, offset = fade.next_fade_target(start, end, now, elapsed, duration, curve=curve)
    assert target == volume
    assert offset == pytest.approx(due, abs=0.001)
