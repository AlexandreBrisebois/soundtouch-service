"""Monotonic fade steps computed from elapsed time."""
import math


def next_fade_target(
    start_vol: int,
    end_vol: int,
    current_vol: int,
    elapsed: float,
    duration: float,
    *,
    curve: str = 'linear',
) -> tuple[int, float]:
    """Compute the next monotonic fade target and due offset from elapsed time."""
    if duration <= 0.0:
        return end_vol, 0.0
    if curve == 'gentle':
        progress = min(1.0, max(0.0, elapsed) / duration)
        if start_vol < end_vol:
            total = end_vol - start_vol
            exponent = 1.6
            steps_elapsed = min(total, int(math.floor((progress ** exponent) * total + 1e-9)))
            target = max(current_vol + 1, min(end_vol, start_vol + steps_elapsed))
            due = duration * (((target - start_vol) / total) ** (1.0 / exponent))
            return target, due
        total = start_vol - end_vol
        if total <= 0:
            return end_vol, 0.0
        exponent = 1.4
        steps_elapsed = min(total, int(math.floor((progress ** exponent) * total + 1e-9)))
        target = min(current_vol - 1, max(end_vol, start_vol - steps_elapsed))
        due = duration * (((start_vol - target) / total) ** (1.0 / exponent))
        return target, due
    if start_vol < end_vol:
        total = end_vol - start_vol
        steps_elapsed = min(total, int(math.floor(max(0.0, elapsed) * total / duration + 1e-9)))
        target = max(current_vol + 1, min(end_vol, start_vol + steps_elapsed))
        due = duration * (target - start_vol) / total
        return target, due
    total = start_vol - end_vol
    if total <= 0:
        return end_vol, 0.0
    steps_elapsed = min(total, int(math.floor(max(0.0, elapsed) * total / duration + 1e-9)))
    target = min(current_vol - 1, max(end_vol, start_vol - steps_elapsed))
    due = duration * (start_vol - target) / total
    return target, due
