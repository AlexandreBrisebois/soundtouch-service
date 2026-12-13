"""Who a scheduled OFF may take over: radio needs its own session, other routines do not."""
import threading
import time
from typing import Any, Mapping

from app.core import discovery, playback, quarantine, status

SHUTDOWN_SETTLE_SECONDS = 60.0


def _speaker_operation(speaker: str) -> playback.Operation | None:
    with playback._lock:
        for op in (playback._operations.get(speaker),
                   playback._device_owners.get(playback._bindings.get(speaker, ''))):
            if op is not None and playback.current(op):
                return op
        return None


def _audio_replaced(op: playback.Operation) -> bool:
    """True only when fresh evidence contradicts a finished occurrence."""
    if op['outcome'].get('radio_mode') == 'relay':
        return False
    device = discovery.resolve_device(op['speaker'], op['device_id'])
    if not device:
        return False
    data = status.get_now_playing(device['ip'], timeout=5.0)
    state = data.get('status', '').upper()
    if data.get('device_id') != op['device_id'] or state not in {
            'STANDBY', 'PLAYING', 'BUFFERING', 'PAUSED', 'STOPPED'}:
        return False
    if state == 'STANDBY':
        return True
    volume = status.get_volume(device['ip'], timeout=5.0)
    if volume not in (None, op['expected_volume'], op['pending_volume']):
        return True
    op['deadline'] = time.monotonic() + 5.0
    return not playback._matches_op(op, data, device['ip'])


def _other_routine(speaker: str, schedule_name: str) -> str | None:
    """Name why another routine's automatic occurrence keeps this speaker."""
    op = _speaker_operation(speaker)
    if (op is None or not op['outcome'].get('automatic_schedule')
            or op['outcome'].get('schedule_name') == schedule_name):
        return None
    if not op['outcome']['terminal']:
        return ('other_routine_owns_speaker' if op['outcome'].get('schedule_playback_verified')
                else 'other_routine_starting')
    if (not playback.schedule_owner(op['speaker'], op['outcome']['operation_id'])
            or _audio_replaced(op)):
        return None
    return 'other_routine_owns_speaker'


def _shutting_down(speaker: str) -> bool:
    """A second shutdown could send a second POWER toggle and wake the speaker."""
    op = _speaker_operation(speaker)
    if op is None or not (op['mode'] in {'off', 'relay_stop'}
                          or op['outcome'].get('scheduled_shutdown')):
        return False
    return not op['outcome']['terminal'] or (
        op['outcome'].get('shutdown_state') == 'unknown'
        and time.time() - op['outcome']['updated_at'] < SHUTDOWN_SETTLE_SECONDS)


def _take_over(speaker: str, operation_id: str | None,
               schedule: Mapping[str, Any]) -> tuple[playback.Operation | None, str]:
    """Take whatever plays, unless another routine owns it."""
    if quarantine.holds(operation_id):
        return None, 'shutdown_ownership_unconfirmed'
    other = _other_routine(speaker, schedule['name'])
    if other is not None:
        return None, other
    wait_event: threading.Event | None = None
    with playback._lock:
        previous = _speaker_operation(speaker)
        if previous is not None and previous['mode'] == 'on' and not previous['outcome']['terminal']:
            wait_event = playback._preempt_fade_up(previous)
    if wait_event is not None:
        wait_event.wait(timeout=8.5)
    with playback._lock:
        if _shutting_down(speaker):
            return None, 'shutdown_already_in_progress'
        op = playback.begin(speaker, schedule['name'], schedule.get('speaker_id'), preserve_radio=True)
        op['outcome'].update(stops_operation_id=operation_id, scheduled_shutdown=True,
                             adopts_current_audio=True, fade_state='pending',
                             shutdown_state='pending')
        if schedule.get('fade_curve'):
            op['outcome']['fade_curve'] = schedule['fade_curve']
        return op, 'end_queued'


def begin(speaker: str, operation_id: str | None, schedule: Mapping[str, Any],
          own_only: bool) -> tuple[playback.Operation | None, str]:
    """Radio, overdue and removed-routine ends act only on their own occurrence."""
    if operation_id is not None and (schedule.get('station_id') or own_only):
        op = playback.begin_schedule_off(speaker, operation_id, schedule)
        if op is not None:
            return op, 'end_queued'
        return None, ('shutdown_ownership_unconfirmed'
                      if playback.schedule_owner(speaker, operation_id)
                      else 'schedule_no_longer_owner')
    return _take_over(speaker, operation_id, schedule)
