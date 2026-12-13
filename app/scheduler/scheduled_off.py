"""When a scheduled OFF is due, and whether it is still wanted."""
import time
from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping

from app.core.models import Schedule

MISSED_END_SECONDS = 60.0


def _local_instants(day: datetime, value: str) -> list[float]:
    """Resolve a wall minute to distinct real instants, including DST folds."""
    hour, minute = map(int, value.split(':'))
    result = set()
    for is_dst in (0, 1):
        stamp = time.mktime((day.year, day.month, day.day, hour, minute, 0, 0, 0, is_dst))
        observed = time.localtime(stamp)
        if (observed.tm_year, observed.tm_mon, observed.tm_mday, observed.tm_hour, observed.tm_min) == (
                day.year, day.month, day.day, hour, minute):
            result.add(stamp)
    return sorted(result)


def occurrence_end(start: float, schedule: Schedule) -> float | None:
    """Return the captured end, resolving a spring gap forward to a valid minute."""
    on_time, off_time = schedule.get('on_time'), schedule.get('off_time')
    if not on_time or not off_time or on_time == off_time:
        return None
    local_start = datetime.fromtimestamp(start)
    day = local_start.replace(hour=0, minute=0, second=0, microsecond=0)
    if off_time < on_time:
        day += timedelta(days=1)
    hour, minute = map(int, off_time.split(':'))
    candidate = day.replace(hour=hour, minute=minute)
    for _ in range(24 * 60):
        instants = [stamp for stamp in _local_instants(candidate, candidate.strftime('%H:%M')) if stamp > start]
        if instants:
            return min(instants)
        candidate += timedelta(minutes=1)
    return None


def routine_off_due(speaker: str, schedule: Schedule, now: float, minute: str,
                    ends: Iterable[Mapping[str, Any]]) -> bool:
    """A non-radio OFF time applies even when no ON captured an end for it."""
    on_time, off_time = schedule.get('on_time'), schedule.get('off_time')
    if schedule.get('station_id') or minute != off_time or on_time == off_time:
        return False
    today = datetime.fromtimestamp(now)
    started = today - timedelta(days=1) if on_time and minute < on_time else today
    days = schedule.get('days')
    if days and started.strftime('%A').lower() not in days:
        return False
    due = today.strftime('%Y-%m-%d ') + minute
    for entry in ends:
        if entry['speaker'] != speaker or entry['schedule']['name'] != schedule['name']:
            continue
        ends_at = datetime.fromtimestamp(entry['end']).strftime('%Y-%m-%d %H:%M')
        if entry.get('state') in {'pending', 'dispatching'} or ends_at == due:
            return False
    return True


def routine_removed(speaker: str, schedule: Schedule,
                    config: Mapping[str, list[Schedule]]) -> bool:
    return all(item['name'] != schedule['name'] for item in config.get(speaker, []))


def end_refusal(speaker: str, schedule: Schedule, owned: bool, late: float,
                config: Mapping[str, list[Schedule]]) -> str | None:
    """Radio ends need ownership; other ends apply to any audio when they are on time."""
    if schedule.get('station_id'):
        return None if owned else 'schedule_no_longer_owner'
    if any(item['name'] == schedule['name'] and item.get('paused')
           for item in config.get(speaker, [])):
        return 'schedule_paused'
    if late > MISSED_END_SECONDS and not owned:
        return 'end_missed'
    if not owned and routine_removed(speaker, schedule, config):
        return 'routine_removed'
    return None
