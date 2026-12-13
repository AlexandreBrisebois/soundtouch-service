"""Cancelable, conservative per-speaker playback operations.

Only fresh device readback establishes speaker-reported Playing, never audibility.
No command is retried. Failed/ambiguous writes leave volume as-is, without rollback.
"""
import copy
import math
import threading
import time
import uuid
from typing import Any, Callable, Mapping, TypedDict

from app.core import control, discovery, status

START_DEADLINE_SECONDS = 30.0
RECOVERY_DEADLINE_SECONDS = 15.0
MAX_FADE_SECONDS = 3600.0
SHUTDOWN_SETTLE_SECONDS = 60.0
TERMINAL = {'completed', 'playing', 'failed', 'unknown', 'skipped', 'canceled'}


class Operation(TypedDict):
    speaker: str
    outcome: dict[str, Any]
    canceled: threading.Event
    changed: threading.Event
    volume_done: threading.Event
    device_id: str | None
    expected: status.ContentIdentity | dict[str, str] | None
    expected_volume: int | None
    deadline: float
    mode: str
    initial_state: str
    verified: bool
    pending_volume: int | None
    preempt_fade_up: bool
    collection_container: dict[str, Any] | None
    collection_members: set[str] | None
    radio_idle: dict[str, Any] | None
    recovery: dict[str, Any] | None


_lock = threading.RLock()
_operations: dict[str, Operation] = {}
_write_locks: dict[str, threading.RLock] = {}
_bindings: dict[str, str] = {}
_device_owners: dict[str, Operation] = {}
_radio_idle: dict[str, dict[str, Any]] = {}
_quarantined: set[str] = set()


def reset() -> None:
    """Clear volatile state; no pending operation is resumed after restart."""
    from app.core import radio_relay
    radio_relay.reset()
    with _lock:
        for op in _operations.values():
            op['canceled'].set()
            op['changed'].set()
        _operations.clear()
        _write_locks.clear()
        _bindings.clear()
        _device_owners.clear()
        _radio_idle.clear()
        _quarantined.clear()


def quarantine(operation_id: str) -> None:
    with _lock:
        _quarantined.add(operation_id)


def quarantined(operation_id: str | None) -> bool:
    with _lock:
        return operation_id in _quarantined


def last(speaker: str) -> dict[str, Any] | None:
    with _lock:
        op = _operations.get(speaker)
        return dict(op['outcome']) if op else None


def current(op: Operation) -> bool:
    with _lock:
        return _operations.get(op['speaker']) is op and not op['canceled'].is_set()


def update_outcome(op: Operation, **fields: Any) -> None:
    """Thread-safe partial update for an operation's public outcome dict."""
    with _lock:
        op['outcome'].update(fields)


def confirm_schedule_owner(op: Operation) -> None:
    """Record only an automatic occurrence with freshly verified playback."""
    with _lock:
        if current(op) and op['outcome'].get('automatic_schedule'):
            op['outcome']['schedule_playback_verified'] = True


def schedule_owner(speaker: str, operation_id: str) -> bool:
    """Check occurrence provenance without adopting current speaker state."""
    with _lock:
        op = _operations.get(speaker)
        return bool(op and current(op)
                    and op['outcome'].get('operation_id') == operation_id
                    and op['outcome'].get('automatic_schedule')
                    and op['outcome'].get('schedule_playback_verified')
                    and op['outcome'].get('state') not in {'canceled', 'failed', 'skipped'}
                    and (not op['outcome'].get('terminal')
                         or op['outcome'].get('state') == 'playing'
                         or op['outcome'].get('reason') == 'volume_not_confirmed'))


def snapshot_schedule_lease(speaker: str, operation_id: str) -> dict[str, Any] | None:
    """Return a serializable lease snapshot for verified non-relay playback."""
    with _lock:
        if not schedule_owner(speaker, operation_id):
            return None
        op = _operations[speaker]
        if (op['outcome'].get('radio_mode') == 'relay'
                or not op['expected']
                or op['expected_volume'] is None
                or not op['device_id']):
            return None
        return {
            'device_id': op['device_id'],
            'expected': copy.deepcopy(op['expected']),
            'expected_volume': op['expected_volume'],
            'collection_container': copy.deepcopy(op['collection_container']),
            'radio_mode': op['outcome'].get('radio_mode'),
            'station_id': op['outcome'].get('station_id'),
            'schedule_name': op['outcome'].get('schedule_name'),
        }


def restore_schedule_owner(speaker: str, operation_id: str, lease: Mapping[str, Any]) -> bool:
    """Restore a verified automatic-schedule lease after restart without issuing commands."""
    device_id = lease.get('device_id')
    expected = lease.get('expected')
    expected_volume = lease.get('expected_volume')
    if (not isinstance(device_id, str) or not device_id
            or not isinstance(expected, dict)
            or isinstance(expected_volume, bool) or not isinstance(expected_volume, int)
            or not 0 <= expected_volume <= 100):
        return False
    now = time.time()
    with _lock:
        existing = _operations.get(speaker)
        if existing is not None and current(existing):
            return False
        owner = _device_owners.get(device_id)
        if owner is not None and current(owner):
            return False
        volume_done = threading.Event()
        volume_done.set()
        container = lease.get('collection_container')
        outcome: dict[str, Any] = {
            'operation_id': operation_id,
            'schedule_name': lease.get('schedule_name'),
            'state': 'playing',
            'reason': 'restored_after_restart',
            'accepted_at': now,
            'updated_at': now,
            'observed_at': None,
            'terminal': True,
            'audible_confirmed': False,
            'in_flight': False,
            'automatic_schedule': True,
            'schedule_playback_verified': True,
        }
        if isinstance(lease.get('station_id'), str) and lease['station_id']:
            outcome['station_id'] = lease['station_id']
        if isinstance(lease.get('radio_mode'), str) and lease['radio_mode']:
            outcome['radio_mode'] = lease['radio_mode']
        op: Operation = {
            'speaker': speaker, 'canceled': threading.Event(), 'changed': threading.Event(),
            'volume_done': volume_done, 'device_id': device_id,
            'expected': copy.deepcopy(expected), 'expected_volume': expected_volume,
            'deadline': time.monotonic() + START_DEADLINE_SECONDS,
            'mode': 'on', 'initial_state': '', 'verified': False, 'pending_volume': None,
            'preempt_fade_up': False,
            'collection_container': copy.deepcopy(container) if isinstance(container, dict) else None,
            'collection_members': None, 'radio_idle': None, 'recovery': None,
            'outcome': outcome,
        }
        _operations[speaker] = op
        _bindings[speaker] = device_id
        _device_owners[device_id] = op
        _write_locks.setdefault(device_id, threading.RLock())
        return True


def _resolve_pending_schedule_volume(speaker: str, operation_id: str) -> None:
    """Read-only reconciliation of an acknowledged volume transition."""
    from app.core import direct_radio, radio_relay
    with _lock:
        op = _operations.get(speaker)
        if (not op or not schedule_owner(speaker, operation_id)
                or op['pending_volume'] is None
                or op['outcome'].get('reason') != 'volume_not_confirmed'):
            return
        pending, identity = op['pending_volume'], op['device_id']
        is_relay = op['outcome'].get('radio_mode') == 'relay'
        expected = op['expected']
    device = discovery.resolve_device(speaker, identity)
    if not device or status.get_device_id(device['ip'], timeout=5.0) != identity:
        return
    if is_relay:
        session = radio_relay.for_device(identity)
        if session is None or session['owner'] != operation_id:
            return
        saved_deadline = op['deadline']
        op['deadline'] = max(saved_deadline, time.monotonic() + 5.0)
        try:
            snapshot = direct_radio._snapshot(op)
        except Exception:
            return
        finally:
            op['deadline'] = saved_deadline
        if not direct_radio._owned(snapshot, session['url'], pending):
            return
    else:
        observed = status.get_now_playing(device['ip'], timeout=5.0)
        volume = status.get_volume(device['ip'], timeout=5.0)
        if (observed.get('device_id') != identity or not observed.get('observed_at')
                or observed.get('status', '').upper() not in {'PLAYING', 'BUFFERING'}
                or not expected or volume != pending):
            return
        saved_deadline = op['deadline']
        op['deadline'] = max(saved_deadline, time.monotonic() + 5.0)
        try:
            if not _matches_op(op, observed, device['ip']):
                return
        finally:
            op['deadline'] = saved_deadline
    with _lock:
        if schedule_owner(speaker, operation_id) and op['pending_volume'] == pending:
            op['expected_volume'] = pending
            op['pending_volume'] = None


def _preempt_fade_up(op: Operation) -> threading.Event | None:
    """Stop further fade-up writes and return the event of one still in flight."""
    op['preempt_fade_up'] = True
    if op['pending_volume'] is None:
        op['changed'].set()
    elif not op['volume_done'].is_set():
        return op['volume_done']
    return None


def _speaker_operation(speaker: str) -> Operation | None:
    with _lock:
        op = _device_owners.get(_bindings.get(speaker, '')) or _operations.get(speaker)
        return op if op is not None and current(op) else None


def _audio_replaced(op: Operation) -> bool:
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
    return not _matches_op(op, data, device['ip'])


def _other_routine(speaker: str, schedule_name: str) -> str | None:
    """Name why another routine's automatic occurrence keeps this speaker."""
    op = _speaker_operation(speaker)
    if (op is None or not op['outcome'].get('automatic_schedule')
            or op['outcome'].get('schedule_name') == schedule_name):
        return None
    if not op['outcome']['terminal']:
        return ('other_routine_owns_speaker' if op['outcome'].get('schedule_playback_verified')
                else 'other_routine_starting')
    if not schedule_owner(op['speaker'], op['outcome']['operation_id']) or _audio_replaced(op):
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


def begin_routine_off(speaker: str, operation_id: str | None,
                      schedule: Mapping[str, Any]) -> tuple[Operation | None, str]:
    """OFF for a non-radio routine takes whatever plays, unless another routine owns it."""
    if quarantined(operation_id):
        return None, 'shutdown_ownership_unconfirmed'
    other = _other_routine(speaker, schedule['name'])
    if other is not None:
        return None, other
    wait_event: threading.Event | None = None
    with _lock:
        previous = _speaker_operation(speaker)
        if previous is not None and previous['mode'] == 'on' and not previous['outcome']['terminal']:
            wait_event = _preempt_fade_up(previous)
    if wait_event is not None:
        wait_event.wait(timeout=8.5)
    with _lock:
        if _shutting_down(speaker):
            return None, 'shutdown_already_in_progress'
        op = begin(speaker, schedule['name'], schedule.get('speaker_id'), preserve_radio=True)
        op['outcome'].update(stops_operation_id=operation_id, scheduled_shutdown=True,
                             adopts_current_audio=True, fade_state='pending',
                             shutdown_state='pending')
        if schedule.get('fade_curve'):
            op['outcome']['fade_curve'] = schedule['fade_curve']
        return op, 'end_queued'


def begin_schedule_off(speaker: str, operation_id: str, schedule: Mapping[str, Any]) -> Operation | None:
    """Atomically transfer only the exact verified automatic occurrence to OFF."""
    from app.core import radio_relay
    wait_event: threading.Event | None = None
    with _lock:
        if schedule_owner(speaker, operation_id):
            previous = _operations[speaker]
            if (previous['outcome'].get('schedule_name') == schedule.get('name')
                    and (not schedule.get('speaker_id') or previous['device_id'] == schedule['speaker_id'])
                    and not previous['outcome'].get('terminal')):
                wait_event = _preempt_fade_up(previous)
    if wait_event is not None:
        wait_event.wait(timeout=8.5)
    _resolve_pending_schedule_volume(speaker, operation_id)
    with _lock:
        if not schedule_owner(speaker, operation_id):
            return None
        previous = _operations[speaker]
        if (previous['outcome'].get('schedule_name') != schedule.get('name')
                or (schedule.get('speaker_id') and previous['device_id'] != schedule['speaker_id'])):
            return None
        session = radio_relay.for_device(previous['device_id'])
        if (session is None and previous['recovery'] is not None
                and previous['outcome'].get('state') in {'playing', 'recovery_pending', 'recovering'}):
            station_id = previous['outcome'].get('station_id')
            device_id = previous['device_id']
            op = begin(speaker, previous['outcome']['schedule_name'], device_id)
            op['mode'] = 'recovery_cancel'
            op['outcome'].update(
                station_id=station_id, speaker_id=device_id, radio_mode='relay',
                recovery_state='canceled', stops_operation_id=operation_id,
                scheduled_shutdown=True, fade_state='skipped', shutdown_state='completed')
            return op
        if previous['pending_volume'] is not None:
            return None
        expected, volume = previous['expected'], previous['expected_volume']
        container = copy.deepcopy(previous['collection_container'])
        members = set(previous['collection_members']) if previous['collection_members'] is not None else None
        station_id = previous['outcome'].get('station_id')
        radio_mode = previous['outcome'].get('radio_mode')
        fade_curve = previous['outcome'].get('fade_curve')
        if session is not None and session['owner'] != operation_id:
            return None
        if session is None and (not expected or volume is None):
            return None
        op = begin(speaker, previous['outcome']['schedule_name'], previous['device_id'],
                   preserve_radio=session is not None)
        op['collection_container'] = container
        op['collection_members'] = members
        if station_id:
            op['outcome']['station_id'] = station_id
        if radio_mode:
            op['outcome']['radio_mode'] = radio_mode
        if fade_curve:
            op['outcome']['fade_curve'] = fade_curve
        op['outcome']['stops_operation_id'] = operation_id
        op['outcome']['scheduled_shutdown'] = True
        op['outcome']['fade_state'] = 'pending'
        op['outcome']['shutdown_state'] = 'pending'
        if session is None:
            op['mode'] = 'native_station_off'
            op['expected'], op['expected_volume'] = expected, volume
        return op


def finish(op: Operation, state: str, reason: str, observed_at: float | None = None) -> None:
    with _lock:
        if not current(op):
            return
        if op['outcome']['terminal']:
            return
        if state == 'playing' and op['outcome'].get('radio_mode') == 'relay':
            from app.core import radio_relay
            session = radio_relay.for_device(op['device_id'])
            live = session is not None and radio_relay.active(session, op['outcome']['operation_id'])
            op['outcome']['relay_active'] = live
            if not live:
                state, reason = 'unknown', 'radio_session_ended'
        if state in TERMINAL:
            op['verified'] = False
            preserve_for_end = (
                state == 'unknown'
                and reason == 'volume_not_confirmed'
                and op['outcome'].get('automatic_schedule')
                and op['outcome'].get('schedule_playback_verified')
            )
            if state != 'playing' and not preserve_for_end:
                from app.core import radio_relay
                radio_relay.cancel_owner(op['outcome']['operation_id'])
        op['outcome'].update(state=state, reason=reason, updated_at=time.time(),
                             observed_at=observed_at, terminal=state in TERMINAL)


def cancel(speaker: str, reason: str = 'manual_override', *, preserve_radio: bool = False) -> None:
    with _lock:
        op = _operations.get(speaker)
        owner = _device_owners.get(_bindings.get(speaker, ''))
        for identity in (_bindings.get(speaker), op['device_id'] if op else None):
            if identity:
                _radio_idle.pop(identity, None)
        for target in (op, owner):
            if target is not None:
                if not preserve_radio:
                    from app.core import radio_relay
                    radio_relay.cancel_owner(target['outcome']['operation_id'])
                target['canceled'].set()
                target['changed'].set()
                target['verified'] = False
                if target['outcome']['terminal']:
                    continue
                target['outcome'].update(state='canceled', reason=reason,
                                          updated_at=time.time(), terminal=True)


def begin(speaker: str, schedule_name: str | None = None,
          device_id: str | None = None, *, preserve_radio: bool = False,
          allow_radio_idle: bool = False) -> Operation:
    with _lock:
        from app.core import radio_relay
        identity = device_id or _bindings.get(speaker)
        idle = _radio_idle.pop(identity or '', None) if allow_radio_idle else None
        previous_radio = radio_relay.for_device(device_id or _bindings.get(speaker)) if preserve_radio else None
        cancel(speaker, 'superseded', preserve_radio=preserve_radio)
        now = time.time()
        volume_done = threading.Event()
        volume_done.set()
        op: Operation = {
            'speaker': speaker, 'canceled': threading.Event(), 'changed': threading.Event(),
            'volume_done': volume_done,
            'device_id': device_id or _bindings.get(speaker),
            'expected': None, 'expected_volume': None,
            'deadline': time.monotonic() + START_DEADLINE_SECONDS,
            'mode': 'on', 'initial_state': '', 'verified': False, 'pending_volume': None,
            'preempt_fade_up': False,
            'collection_container': None, 'collection_members': None,
            'radio_idle': idle, 'recovery': None,
            'outcome': {'operation_id': uuid.uuid4().hex, 'schedule_name': schedule_name,
                        'state': 'accepted', 'reason': 'queued', 'accepted_at': now,
                        'updated_at': now, 'observed_at': None, 'terminal': False,
                        'audible_confirmed': False, 'in_flight': False},
        }
        _operations[speaker] = op
        if previous_radio is not None:
            radio_relay.transfer(previous_radio, op['outcome']['operation_id'])
        return op


def begin_station_stop(speaker: str, device_id: str, station_id: str,
                       operation_id: str) -> Operation | None:
    """Compare the exact listening owner before transferring any ownership."""
    from app.core import radio_relay
    with _lock:
        previous = _operations.get(speaker)
        if (previous is not None and current(previous) and previous['recovery'] is not None
                and previous['outcome']['state'] in {'playing', 'recovery_pending', 'recovering'}
                and previous['device_id'] == device_id
                and previous['outcome'].get('operation_id') == operation_id
                and previous['outcome'].get('station_id') == station_id
                and previous['outcome'].get('listening_session') is True):
            op = begin(speaker, previous['outcome']['schedule_name'], device_id)
            op['mode'] = 'recovery_cancel'
            op['outcome'].update(
                station_id=station_id, speaker_id=device_id, listening_session=True,
                radio_mode='relay', recovery_state='canceled',
                stops_operation_id=operation_id)
            return op
        if (previous is None or not current(previous) or previous['device_id'] != device_id
                or previous['outcome'].get('operation_id') != operation_id
                or previous['outcome'].get('station_id') != station_id
                or previous['outcome'].get('listening_session') is not True
                or previous['outcome']['state'] != 'playing'):
            return None
        mode = previous['outcome'].get('radio_mode')
        session = radio_relay.for_device(device_id)
        if mode == 'relay':
            if session is None or session['owner'] != operation_id or session['station_id'] != station_id:
                return None
        elif mode != 'native' or session is not None or not previous['expected']:
            return None
        expected = previous['expected']
        op = begin(speaker, previous['outcome']['schedule_name'], device_id, preserve_radio=True)
        op['expected'] = expected
        op['mode'] = 'listening_stop'
        op['outcome'].update(station_id=station_id, speaker_id=device_id,
                             listening_session=True, radio_mode=mode, stops_operation_id=operation_id)
        return op


def begin_collection_stop(speaker: str, device_id: str,
                          operation_id: str) -> Operation | None:
    """Transfer only the exact manually started collection owner to STOP."""
    from app.core import radio_relay
    with _lock:
        previous = _operations.get(speaker)
        if (previous is None or not current(previous) or previous['device_id'] != device_id
                or previous['outcome'].get('operation_id') != operation_id
                or previous['outcome'].get('collection_session') is not True
                or previous['outcome']['state'] != 'playing' or not previous['expected']
                or radio_relay.for_device(device_id) is not None):
            return None
        expected = previous['expected']
        op = begin(speaker, previous['outcome']['schedule_name'], device_id)
        op['expected'] = expected
        op['mode'] = 'listening_stop'
        op['outcome'].update(collection_session=True, speaker_id=device_id,
                             radio_mode='native', stops_operation_id=operation_id)
        return op


def _reconcile_native_session(speaker: str, device_id: str, operation_id: str,
                              station_id: str | None = None) -> bool:
    """Explicit fresh checking can recover an exact unknown native start, never replay it."""
    from app.core import radio_relay
    with _lock:
        op = _operations.get(speaker)
        def eligible() -> bool:
            return bool(op is not None and current(op) and op['device_id'] == device_id
                        and _device_owners.get(device_id) is op and op['mode'] == 'on'
                        and op['outcome'].get('operation_id') == operation_id
                        and op['outcome']['state'] == 'unknown'
                        and op['outcome'].get('in_flight') is not True and op['expected']
                        and (op['outcome'].get('station_id') == station_id
                             and op['outcome'].get('listening_session') is True
                             and op['outcome'].get('radio_mode') == 'native'
                             if station_id is not None
                             else op['outcome'].get('collection_session') is True))
        if not eligible():
            return False
        assert op is not None
        mutex = _write_locks.setdefault(device_id, threading.RLock())
    with mutex:
        with _lock:
            if not eligible() or radio_relay.for_device(device_id) is not None:
                return False
        found = discovery.resolve_device(speaker, device_id)
        if not found or found.get('device_id') != device_id:
            return False
        if status.get_device_id(found['ip'], timeout=3) != device_id:
            return False
        started = time.time()
        observed = status.get_now_playing(found['ip'], timeout=3)
        observed_at = observed.get('observed_at')
        if (observed.get('device_id') != device_id
                or observed.get('status', '').upper() != 'PLAYING'
                or isinstance(observed_at, bool) or not isinstance(observed_at, (int, float))
                or not started <= observed_at <= time.time()
                or not matches(op['expected'] or {}, observed)):
            return False
        with _lock:
            if not eligible() or radio_relay.for_device(device_id) is not None:
                return False
            op['outcome'].update(state='playing', reason='speaker_reported_playing_after_check',
                                 updated_at=time.time(), observed_at=observed_at,
                                 terminal=True, audible_confirmed=False)
            return True


def reconcile_station_session(speaker: str, device_id: str, station_id: str,
                              operation_id: str) -> bool:
    return _reconcile_native_session(speaker, device_id, operation_id, station_id)


def reconcile_collection_session(speaker: str, device_id: str,
                                 operation_id: str) -> bool:
    return _reconcile_native_session(speaker, device_id, operation_id)


def run_station_stop(op: Operation) -> None:
    """Explicit radio STOP, never the generic power-toggle OFF path."""
    if not current(op):
        return
    if op['mode'] == 'recovery_cancel':
        finish(op, 'completed', 'radio_recovery_canceled_no_speaker_command')
        return
    finish(op, 'starting', 'stopping_radio')
    if _resolve(op) is None:
        return
    from app.core import radio_relay, relay_playback
    session = radio_relay.for_device(op['device_id'])
    if op['outcome'].get('radio_mode') == 'relay':
        if session is None or session['owner'] != op['outcome']['operation_id']:
            finish(op, 'canceled', 'radio_session_no_longer_owned')
            return
        relay_playback.run_off(op, session, 0)
        return
    data = _read(op)
    if data is None:
        return
    if not matches(op['expected'] or {}, data):
        finish(op, 'canceled', 'radio_station_changed')
        return
    ip = _address(op)
    if ip is None:
        return
    volume = status.get_volume(ip, timeout=_budget(op))
    if volume is None:
        finish(op, 'unknown', 'volume_observation_unavailable')
        return
    op['initial_state'] = data.get('status', '').upper()
    op['expected_volume'], op['verified'] = volume, True
    if not _guard(op):
        return
    if not _write(op, lambda address: _guard(op) and control.stop_action(address, timeout=_budget(op, 3))):
        return
    after = _read(op)
    if after is None:
        return
    stopped = after.get('status', '').upper() in {'STOPPED', 'STANDBY'}
    if stopped and (after.get('source_type') == 'STANDBY' or matches(op['expected'] or {}, after)):
        finish(op, 'completed', 'radio_stopped_verified', after.get('observed_at'))
    else:
        finish(op, 'unknown', 'radio_stop_readback_unknown')


def has_radio(speaker: str, device_id: str | None = None) -> bool:
    from app.core import radio_relay
    with _lock:
        identity = device_id or _bindings.get(speaker)
        owner = _device_owners.get(identity or '') or _operations.get(speaker)
        native = (owner is not None and current(owner)
                  and owner['outcome'].get('radio_mode') == 'native'
                  and (owner['outcome']['state'] == 'playing' or owner['verified']))
        return radio_relay.for_device(identity) is not None or native


def begin_relay_recovery(owner: str, ended: dict[str, Any]) -> tuple[Operation, str] | None:
    """Create one volatile grant only after a recovery worker is reserved."""
    with _lock:
        op = next((candidate for candidate in _operations.values()
                   if candidate['outcome']['operation_id'] == owner and current(candidate)), None)
        candidate = op['recovery'] if op is not None else None
        if (op is not None and candidate is not None and candidate.get('phase') == 'candidate'
                and time.monotonic() >= candidate.get('expires_at', 0)):
            op['recovery'] = None
            op['outcome'].update(
                state='unknown', reason='radio_recovery_expired', terminal=True,
                relay_active=False, recovery_state='declined',
                recovery_reason='radio_recovery_expired', recovery_attempts=0,
                updated_at=time.time())
            op['changed'].set()
            return None
        if (op is None or op['outcome']['state'] != 'playing'
                or op['outcome'].get('radio_mode') != 'relay'
                or op['outcome'].get('recovery_attempts', 0) != 0
                or candidate is None or candidate.get('phase') != 'candidate'
                or op['device_id'] != ended.get('device_id')
                or op['outcome'].get('station_id') != ended.get('station_id')
                or op['outcome'].get('schedule_name') != ended.get('schedule_name')
                or not isinstance(ended.get('saved_url'), str)
                or not isinstance(ended.get('url'), str)):
            return None
        target = op['outcome'].get('target_volume', op['expected_volume'])
        if not isinstance(target, int) or not 0 <= target <= 100:
            return None
        generation = uuid.uuid4().hex
        op['recovery'] = {
            'phase': 'granted',
            'generation': generation, 'operation_id': owner,
            'device_id': ended['device_id'], 'speaker_ip': ended.get('speaker_ip'),
            'station_id': ended['station_id'], 'schedule_name': ended.get('schedule_name'),
            'saved_url': ended['saved_url'], 'prior_url': ended['url'],
            'target_volume': target,
            'fade_duration': op['outcome'].get('fade_in_duration', 0),
            'expires_at': time.monotonic() + RECOVERY_DEADLINE_SECONDS,
        }
        op['verified'] = False
        op['outcome'].update(
            state='recovery_pending', reason='radio_client_disconnected', terminal=False,
            relay_active=False, recovery_state='pending', recovery_reason='radio_client_disconnected',
            recovery_attempts=1, updated_at=time.time(), audible_confirmed=False)
        op['changed'].set()
        return op, generation


def recovery_grant(op: Operation, generation: str, *, claim: bool = False) -> dict[str, Any] | None:
    """Return a copy only while this exact volatile generation remains current."""
    with _lock:
        grant = op['recovery']
        if (not current(op) or grant is None or grant.get('generation') != generation):
            return None
        if time.monotonic() >= grant['expires_at']:
            op['recovery'] = None
            op['outcome'].update(state='unknown', reason='radio_recovery_expired', terminal=True,
                                 recovery_state='declined', recovery_reason='radio_recovery_expired',
                                 updated_at=time.time())
            op['changed'].set()
            return None
        if claim:
            if not grant.get('claimed'):
                grant['claimed'] = True
                grant['expires_at'] = (time.monotonic()
                                       + min(MAX_FADE_SECONDS, max(0, grant['fade_duration']))
                                       + 60.0)
            op['outcome'].update(state='recovering', reason='radio_recovery_started',
                                 recovery_state='recovering', recovery_reason='radio_recovery_started',
                                 updated_at=time.time())
            op['changed'].set()
        return dict(grant)


def end_recovery(op: Operation, generation: str, reason: str,
                 *, recovery_state: str = 'failed') -> None:
    with _lock:
        grant = op['recovery']
        if not current(op) or grant is None or grant.get('generation') != generation:
            return
        op['recovery'] = None
        op['outcome'].update(state='unknown', reason=reason, terminal=True,
                             recovery_state=recovery_state, recovery_reason=reason,
                             relay_active=False, updated_at=time.time())
        op['changed'].set()


def complete_recovery(op: Operation, generation: str) -> None:
    with _lock:
        grant = op['recovery']
        if (not current(op) or grant is None or grant.get('generation') != generation):
            return
        from app.core import radio_relay
        session = radio_relay.for_device(op['device_id'])
        if (session is None or session['owner'] != op['outcome']['operation_id']
                or session['station_id'] != grant['station_id']):
            op['recovery'] = None
            op['outcome'].update(
                state='unknown', reason='radio_recovery_session_ended_before_commit',
                terminal=True, relay_active=False, recovery_state='failed',
                recovery_reason='radio_recovery_session_ended_before_commit',
                updated_at=time.time())
            op['changed'].set()
            return
        op['recovery'] = None
        op['verified'] = False
        op['expected_volume'] = grant['target_volume']
        op['outcome'].update(
            state='playing', reason='radio_relay_recovered', terminal=True,
            relay_active=True, physical_stop_may_be_needed=True,
            recovery_state='recovered', recovery_reason='radio_relay_recovered',
            recovered_at=time.time(), updated_at=time.time(), audible_confirmed=False)
        op['changed'].set()


def release_recovery_gate(op: Operation, generation: str, session: Any) -> bool:
    """Linearize grant validation and gate release against Stop/replacement."""
    from app.core import radio_relay
    with _lock:
        grant = op['recovery']
        if (not current(op) or grant is None or grant.get('generation') != generation
                or time.monotonic() >= grant['expires_at']
                or session['owner'] != op['outcome']['operation_id']):
            return False
        return radio_relay.release(session, op['outcome']['operation_id'])


def relay_recovery_unavailable(owner: str) -> None:
    with _lock:
        op = next((candidate for candidate in _operations.values()
                   if candidate['outcome']['operation_id'] == owner and current(candidate)), None)
        if op is None or op['outcome']['state'] != 'playing':
            return
        op['recovery'] = None
        op['outcome'].update(state='unknown', reason='radio_recovery_worker_unavailable',
                             terminal=True, relay_active=False, recovery_state='failed',
                             recovery_reason='radio_recovery_worker_unavailable',
                             recovery_attempts=0, updated_at=time.time())
        op['changed'].set()


def relay_ended(owner: str, reason: str, ended: dict[str, Any] | None = None) -> None:
    """A live audio feed ending invalidates a previous terminal Playing outcome."""
    eligible = False
    with _lock:
        for op in _operations.values():
            if op['outcome']['operation_id'] == owner and current(op):
                if op['mode'] == 'relay_stop':
                    op['changed'].set()
                    return
                eligible = (reason == 'radio_client_disconnected' and ended is not None
                            and op['outcome']['state'] == 'playing'
                            and op['outcome'].get('radio_mode') == 'relay'
                            and op['outcome'].get('recovery_attempts', 0) == 0)
                if eligible and ended is not None:
                    op['recovery'] = {
                        'phase': 'candidate', 'expires_at': time.monotonic() + RECOVERY_DEADLINE_SECONDS,
                        **ended,
                    }
                    break
                recovering = op['outcome']['state'] in {'recovery_pending', 'recovering'}
                if recovering or op['recovery'] is not None:
                    op['recovery'] = None
                op['outcome'].update(state='unknown', reason=reason, terminal=True,
                                     updated_at=time.time(), relay_active=False,
                                     **({'recovery_state': 'failed', 'recovery_reason': reason}
                                        if recovering else {}))
                op['changed'].set()
                return
        else:
            return
    if eligible:
        from app.scheduler import jobs
        jobs.queue_relay_recovery(owner, ended or {})


def record_radio_idle(op: Operation, observed: dict[str, Any]) -> None:
    with _lock:
        if (current(op) and op['device_id'] and op['outcome']['state'] == 'completed'
                and observed['source'] == 'INVALID_SOURCE' and observed['bose_state'] == ''
                and observed['state'] == 'PAUSED_PLAYBACK' and observed['transport_status'] == 'OK'):
            _radio_idle[op['device_id']] = {'volume': observed['volume']}


def wait(op: Operation, delay: float) -> bool:
    """Interruptible wait, including long configured fades."""
    until = time.monotonic() + max(0.0, delay)
    while current(op):
        remaining = until - time.monotonic()
        if remaining <= 0:
            return True
        op['changed'].wait(min(5.0, remaining))
        op['changed'].clear()
        if not current(op):
            return False
        if op['verified'] and not _guard(op):
            return False
    return False


def _resolve(op: Operation) -> dict[str, str] | None:
    if not current(op):
        return None
    device = discovery.resolve_device(op['speaker'], op['device_id'])
    if not device or not device.get('device_id'):
        finish(op, 'unknown', 'speaker_identity_unavailable')
        return None
    identity = device['device_id']
    if op['device_id'] is not None and identity != op['device_id']:
        finish(op, 'unknown', 'speaker_identity_changed')
        return None
    with _lock:
        if not current(op):
            return None
        previous = _device_owners.get(identity)
        if previous is not None and previous is not op and current(previous):
            cancel(previous['speaker'], 'superseded')
        _bindings[op['speaker']] = identity
        op['device_id'] = identity
        _device_owners[identity] = op
        _write_locks.setdefault(identity, threading.RLock())
    return device


def _budget(op: Operation, maximum: float = 5.0) -> float:
    return max(0.0, min(maximum, op['deadline'] - time.monotonic()))


def _address(op: Operation, verify: bool = True) -> str | None:
    """Resolve current address; writes independently verify stable device identity."""
    if not current(op):
        return None
    if time.monotonic() >= op['deadline']:
        finish(op, 'unknown', 'operation_deadline')
        return None
    device = discovery.resolve_device(op['speaker'], op['device_id'])
    if verify and (not device or status.get_device_id(device['ip'], timeout=_budget(op)) != op['device_id']):
        if time.monotonic() < op['deadline'] and current(op):
            discovery.invalidate_device(op['speaker'], op['device_id'])
            device = discovery.resolve_device(op['speaker'], op['device_id'])
    if not device or (verify and status.get_device_id(
            device['ip'], timeout=_budget(op)) != op['device_id']):
        finish(op, 'unknown', 'speaker_identity_unavailable')
        return None
    if time.monotonic() >= op['deadline']:
        finish(op, 'unknown', 'operation_deadline')
        return None
    return device['ip'] if current(op) else None


def _write(op: Operation, callback: Callable[[str], bool]) -> bool:
    if not current(op):
        return False
    key = op['device_id'] or op['speaker']
    with _lock:
        mutex = _write_locks.setdefault(key, threading.RLock())
    with mutex:
        if op['verified'] and op['changed'].is_set():
            op['changed'].clear()
            if not _guard(op):
                return False
        ip = _address(op)
        if ip is None or not current(op):
            return False
        with _lock:
            if not current(op):
                return False
            op['outcome']['in_flight'] = True
        try:
            confirmed = callback(ip)
        finally:
            with _lock:
                op['outcome']['in_flight'] = False
        if not confirmed:
            quarantine(op['outcome']['operation_id'])
            finish(op, 'unknown', 'command_not_confirmed')
            return False
        return current(op)


def manual(speaker: str, callback: Callable[[str], bool]) -> bool:
    """Cancel first, resolve and verify the current address inside the write lock."""
    cancel(speaker)
    with _lock:
        bound = _bindings.get(speaker)
    device = discovery.resolve_device(speaker, bound)
    if not device or not device.get('device_id'):
        return False
    identity = device['device_id']
    with _lock:
        owner = _device_owners.get(identity)
        if owner:
            cancel(owner['speaker'])
        _bindings[speaker] = identity
        mutex = _write_locks.setdefault(identity, threading.RLock())
    with mutex:
        device = discovery.resolve_device(speaker, identity)
        if not device or status.get_device_id(device['ip']) != identity:
            return False
        return bool(callback(device['ip']))


def _read(op: Operation, *, allow_unselected: bool = False) -> status.PlaybackState | None:
    ip = _address(op, verify=False)
    if ip is None:
        return None
    read_started = time.time()
    data = status.get_now_playing(ip, timeout=_budget(op))
    if not current(op):
        return None
    if data.get('device_id') != op['device_id']:
        finish(op, 'unknown', 'playback_identity_unavailable')
        return None
    if not isinstance(data.get('observed_at'), (int, float)):
        finish(op, 'unknown', 'playback_observation_unavailable')
        return None
    observed_at = data['observed_at']
    if (allow_unselected and data.get('source_type') == 'INVALID_SOURCE'
            and data.get('status') == 'Unknown' and data.get('raw_state') == 'UNKNOWN'
            and not isinstance(observed_at, bool)
            and read_started <= observed_at <= time.time()):
        return data
    if (data.get('status', '').upper() not in
            {'STANDBY', 'PLAYING', 'PAUSED', 'BUFFERING', 'STOPPED'}
            or data.get('source_type') in {None, '', 'UNKNOWN'}):
        finish(op, 'unknown', 'playback_observation_unavailable')
        return None
    return data


def matches(expected: status.ContentIdentity | dict[str, str], data: status.PlaybackState) -> bool:
    if expected.get('source') == 'AUX':
        return data.get('source_type') == 'AUX'
    actual = data.get('content_identity') or {}
    return bool(expected.get('source') and expected.get('location')) and all(
        actual.get(key) == value for key, value in expected.items() if value
        and not (key == 'type' and expected.get('source') == 'STORED_MUSIC' and not actual.get('type'))
    )


def _collection_member_locations(op: Operation, ip: str) -> set[str] | None:
    """Resolve child locations inside a verified STORED_MUSIC container once, failing closed."""
    if op['collection_members'] is not None:
        return op['collection_members']
    container = op['collection_container']
    if (not isinstance(container, dict)
            or container.get('source') != 'STORED_MUSIC'
            or not container.get('sourceAccount')
            or not container.get('location')
            or not container.get('name')):
        return None
    from app.core import library
    deadline = time.monotonic() + min(_budget(op, 5.0), 5.0)
    members: set[str] = set()
    start: int | None = 1
    for _ in range(20):
        if start is None or time.monotonic() >= deadline:
            break
        try:
            page = library.navigate(ip, {'account': container['sourceAccount']}, container, start)
        except (ValueError, KeyError, TypeError):
            return None
        for item in page.get('items', []):
            if (isinstance(item, dict) and item.get('source') == 'STORED_MUSIC'
                    and item.get('sourceAccount') == container['sourceAccount']
                    and item.get('location')):
                members.add(str(item['location']))
        start = page.get('next_start')
    if start is not None:
        return None
    op['collection_members'] = members
    return members


def _matches_op(op: Operation, data: status.PlaybackState, ip: str | None = None) -> bool:
    expected = op['expected'] or {}
    if matches(expected, data):
        return True
    if expected.get('source') != 'STORED_MUSIC' or op['collection_container'] is None:
        return False
    actual = data.get('content_identity') or {}
    if (actual.get('source') != 'STORED_MUSIC'
            or actual.get('sourceAccount') != expected.get('sourceAccount')
            or not actual.get('location')):
        return False
    address = ip or _address(op, verify=False)
    if address is None:
        return False
    members = _collection_member_locations(op, address)
    return bool(members and actual['location'] in members)


def _same_session(op: Operation, data: status.PlaybackState) -> bool:
    expected = op['expected'] or {}
    current_status = data.get('status', '').upper()
    if op['mode'] == 'off':
        allowed_status = (current_status in {'PLAYING', 'BUFFERING'}
                          if op['initial_state'] in {'PLAYING', 'BUFFERING'}
                          else current_status == op['initial_state'])
        adopted = op['outcome'].get('adopts_current_audio')
        if op['outcome'].get('scheduled_shutdown') and not adopted:
            return _matches_op(op, data) and allowed_status
        actual = data.get('content_identity') or {'source': data.get('source_type', '')}
        if adopted and expected.get('source') == 'STORED_MUSIC':
            return allowed_status and all(
                actual.get(key) == expected.get(key) for key in ('source', 'sourceAccount'))
        return bool(expected.get('source')) and actual == expected and allowed_status
    return _matches_op(op, data) and current_status in {'PLAYING', 'BUFFERING'}


def _radio_idle_event_conflicts(evidence: dict[str, Any], data: dict[str, Any]) -> bool:
    return (('status' in data and not (data.get('source_type') == 'INVALID_SOURCE'
                                     and data.get('status') == 'Unknown'
                                     and data.get('raw_state') == 'UNKNOWN'))
            or ('volume' in data and data['volume'] != evidence['volume']))


def observe_external(speaker: str, data: dict[str, Any]) -> None:
    """Wake the owner to reconcile fresh reads, never trust delayed event echoes.

    WebSocket events can arrive out of order, including Wisp's own old volume or
    source notifications. They prompt a fresh guard before the next write rather
    than themselves establishing either success or a manual override.
    """
    with _lock:
        identity = _bindings.get(speaker)
        evidence = _radio_idle.get(identity or '')
        if evidence is not None and _radio_idle_event_conflicts(evidence, data):
            _radio_idle.pop(identity or '', None)
        op = _operations.get(speaker)
        for candidate in (op, _device_owners.get(identity or '')):
            if (candidate is not None and current(candidate) and candidate['radio_idle'] is not None
                    and _radio_idle_event_conflicts(candidate['radio_idle'], data)):
                candidate['radio_idle'] = None
        if op and current(op) and op['verified']:
            op['changed'].set()


def _guard(op: Operation) -> bool:
    """Fresh content/transport/volume read before each fade write; manual changes win."""
    data = _read(op)
    if data is None:
        return False
    if not _same_session(op, data):
        finish(op, 'canceled', 'playback_changed', data.get('observed_at'))
        return False
    ip = _address(op, verify=False)
    if ip is None:
        return False
    volume = status.get_volume(ip, timeout=_budget(op))
    if volume is None:
        finish(op, 'unknown', 'volume_observation_unavailable')
        return False
    if volume != op['expected_volume']:
        finish(op, 'canceled', 'volume_changed')
        return False
    return current(op)


def _volume(op: Operation, value: int) -> bool:
    op['volume_done'].clear()
    try:
        ip = _address(op)
        if ip is None:
            return False
        baseline_state = _read(op, allow_unselected=not op['verified'])
        baseline = status.get_volume(ip, timeout=_budget(op))
        if baseline_state is None or baseline is None:
            finish(op, 'unknown', 'volume_observation_unavailable')
            return False
        if op['verified'] and not _same_session(op, baseline_state):
            finish(op, 'canceled', 'playback_changed')
            return False
        if op['verified'] and baseline != op['expected_volume']:
            finish(op, 'canceled', 'volume_changed')
            return False
        if op['mode'] == 'on' and op['preempt_fade_up']:
            return False
        op['pending_volume'] = value
        if not _write(op, lambda ip: control.set_volume(ip, value, timeout=_budget(op, 3.0))):
            op['pending_volume'] = None
            return False
        deadline = min(op['deadline'], time.monotonic() + 5.0)
        previous = baseline
        while current(op) and time.monotonic() < deadline:
            ip = _address(op)
            if ip is None:
                return False
            state = _read(op, allow_unselected=not op['verified'])
            if state is None:
                return False
            if (op['verified'] and not _same_session(op, state)) or (
                    not op['verified'] and (state.get('status') != baseline_state.get('status')
                    or state.get('source_type') != baseline_state.get('source_type')
                    or state.get('content_identity') != baseline_state.get('content_identity'))):
                finish(op, 'canceled', 'playback_changed')
                return False
            observed = status.get_volume(ip, timeout=min(_budget(op), max(0.0, deadline - time.monotonic())))
            if observed is not None:
                if not min(previous, value) <= observed <= max(previous, value):
                    finish(op, 'canceled', 'volume_changed')
                    return False
                if observed == value:
                    break
                previous = observed
            op['changed'].wait(min(.25, max(0.0, deadline - time.monotonic())))
            op['changed'].clear()
            if not current(op):
                return False
        else:
            if current(op):
                finish(op, 'unknown', 'volume_not_confirmed')
            return False
        op['expected_volume'] = value
        op['pending_volume'] = None
        return current(op)
    finally:
        op['volume_done'].set()


def _next_fade_target(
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


def run_on(op: Operation, preset: int | None, volume: int, source: str | None = None,
           fade_in_duration: float = 300, force: bool = False, favorite_id: str | None = None, station_id: str | None = None, allow_archived_station: bool = False, collection: dict[str, Any] | None = None, fade_curve: str | None = None, shuffle: bool | None = None) -> None:
    if not current(op):
        return
    finish(op, 'starting', 'checking_speaker')
    if _resolve(op) is None:
        return
    owned_idle = bool(station_id and op['radio_idle'] is not None)
    data = _read(op, allow_unselected=force or owned_idle)
    if data is None:
        return
    if data.get('status', '').upper() != 'STANDBY' and not force and not (
            owned_idle and data.get('source_type') == 'INVALID_SOURCE'):
        finish(op, 'skipped', 'speaker_active', data.get('observed_at'))
        return
    ip = _address(op)
    if ip is None:
        return
    expected: status.ContentIdentity | dict[str, str] | None
    collection_content = None
    if collection is not None:
        from app.core import collections
        try:
            if station_id or favorite_id or source is not None or preset is not None:
                raise ValueError('Conflicting collection music source.')
            if collection.get('speaker_id') != op['device_id']:
                raise ValueError('Collection speaker identity changed.')
            collection_content = collections.resolve(collection, op['speaker'])
            expected = {key: collection_content[key] for key in ('source', 'sourceAccount', 'location', 'type') if collection_content.get(key)}
            op['collection_container'] = dict(collection_content)
            update_outcome(op, source_kind='collection')
        except (ValueError, KeyError, TypeError) as exc:
            finish(op, 'skipped', 'collection_unavailable: ' + str(exc))
            return
    elif station_id:
        from app.core import favorites, library, radio_relay, relay_playback
        try:
            saved = favorites.station(station_id, allow_removed=allow_archived_station)
            update_outcome(op, station_id=station_id)
            ready = radio_relay.readiness(saved['url'], ip)
            if not ready['available']:
                finish(op, 'failed', ready['reason'])
                return
            update_outcome(op, radio_mode=ready['mode'])
            if ready['mode'] == 'relay':
                relay_playback.run_on(op, station_id, saved['url'], volume, fade_in_duration, force)
                return
            if not force and data.get('status', '').upper() != 'STANDBY':
                finish(op, 'skipped', 'native_station_requires_standby')
                return
            station_content = favorites.station_content(station_id, allow_removed=allow_archived_station)
            expected = {key: station_content[key] for key in ('source', 'sourceAccount', 'location', 'type') if station_content.get(key)}
            source_ready = any(item['source'] == 'LOCAL_INTERNET_RADIO' and item['ready'] for item in library.read_sources(ip))
            if not source_ready or '/select' not in favorites.capabilities(ip):
                finish(op, 'unknown', 'station_source_unavailable')
                return
        except (ValueError, KeyError, TypeError):
            finish(op, 'unknown', 'station_unavailable')
            return
    else:
        expected = {'source': 'AUX'} if source == 'AUX' else status.get_preset_identity(ip, preset or 1, timeout=_budget(op))
    if not expected or (source != 'AUX' and not expected.get('location')):
        finish(op, 'unknown', 'preset_identity_unavailable')
        return
    if favorite_id:
        from app.core import favorites, library
        try:
            favorite = favorites.get(favorite_id)
            if (favorite.get('state') != 'readback_matched'
                    or favorite.get('speaker_id') != op['device_id']
                    or favorite.get('slot') != preset
                    or not library.same_content(favorite['content'], dict(expected))):
                finish(op, 'unknown', 'favorite_preset_changed')
                return
            sources = library.read_sources(ip)
            if not any(s['source'] == expected['source'] and s['ready'] and
                       (s['source'] != 'STORED_MUSIC' or s['account'] == expected.get('sourceAccount')) for s in sources):
                finish(op, 'unknown', 'favorite_source_unavailable')
                return
            if favorite['kind'] == 'radio' and expected['location'] != f"{favorites.radio_base()}/api/radio/{favorite_id}":
                finish(op, 'unknown', 'radio_base_changed')
                return
            fav_content = favorite.get('content')
            if (isinstance(fav_content, dict) and fav_content.get('source') == 'STORED_MUSIC'
                    and str(fav_content.get('type', '')).lower() in {'dir', 'folder', 'playlist'}
                    and fav_content.get('name')):
                op['collection_container'] = dict(fav_content)
        except (ValueError, KeyError, TypeError):
            finish(op, 'unknown', 'favorite_unavailable')
            return
    op['expected'] = expected
    if (op['collection_container'] is None
            and expected.get('source') == 'STORED_MUSIC'
            and str(expected.get('type', '')).lower() in {'dir', 'folder', 'playlist'}
            and expected.get('sourceAccount')
            and expected.get('location')):
        op['collection_container'] = {
            'source': expected['source'],
            'sourceAccount': expected['sourceAccount'],
            'location': expected['location'],
            'type': expected.get('type', 'dir'),
            'name': expected['location'],
        }
    if not force:
        latest = _read(op)
        if latest is None:
            return
        if latest.get('status', '').upper() != 'STANDBY':
            finish(op, 'skipped', 'speaker_active', latest.get('observed_at'))
            return
    if not _volume(op, 0):
        return
    selected = _write(op, lambda ip: control.select_content(ip, collection_content, timeout=_budget(op, 3.0)) if collection_content is not None else control.select_content(ip, station_content, timeout=_budget(op, 3.0)) if station_id else control.send_key(ip, 'AUX_INPUT', timeout=_budget(op, 3.0)) if source == 'AUX'
                      else control.play_preset(ip, preset or 1, timeout=_budget(op, 3.0)))
    if not selected:
        return
    while current(op) and time.monotonic() < op['deadline']:
        data = _read(op)
        if data is None:
            return
        if _matches_op(op, data) and data.get('status', '').upper() == 'PLAYING':
            break
        if not wait(op, 0.25):
            return
    else:
        finish(op, 'unknown', 'playback_not_verified')
        return
    op['verified'] = True
    confirm_schedule_owner(op)
    do_shuffle = bool(shuffle if shuffle is not None else op['outcome'].get('shuffle', False))
    if do_shuffle and (expected.get('source') == 'STORED_MUSIC' or collection_content is not None):
        shuffle_ip = _address(op)
        if shuffle_ip is not None and _guard(op):
            control.shuffle_action(shuffle_ip, True, timeout=_budget(op, 3.0))
    curve = fade_curve or str(op['outcome'].get('fade_curve') or 'linear')
    duration = min(MAX_FADE_SECONDS, max(0.0, fade_in_duration))
    op['deadline'] = time.monotonic() + duration + 120.0
    if duration > 0 and volume > 0:
        fade_started = time.monotonic()
        current_volume = 0
        while current_volume < volume:
            if op['preempt_fade_up'] or not current(op):
                return
            _, due = _next_fade_target(0, volume, current_volume, time.monotonic() - fade_started, duration, curve=curve)
            if not wait(op, max(0.0, fade_started + due - time.monotonic())):
                return
            if op['preempt_fade_up'] or not current(op):
                return
            value, _ = _next_fade_target(0, volume, current_volume, time.monotonic() - fade_started, duration, curve=curve)
            if not _guard(op):
                return
            if not _volume(op, value):
                return
            current_volume = value
    elif volume > 0:
        if op['preempt_fade_up'] or not current(op):
            return
        if not _guard(op):
            return
        if not _volume(op, volume):
            return
    if op['preempt_fade_up'] or not current(op):
        return
    if not _guard(op):
        return
    finish(op, 'playing', 'speaker_reported_playing', data.get('observed_at'))


def run_off(op: Operation, fade_out_duration: float = 60) -> None:
    """Preserve existing OFF semantics, but never act after detected takeover."""
    if not current(op):
        return
    scheduled = bool(op['outcome'].get('scheduled_shutdown'))
    if op['mode'] == 'recovery_cancel':
        finish(op, 'completed', 'radio_recovery_canceled_no_speaker_command')
        return
    protected_station = op['mode'] == 'native_station_off'
    op['mode'] = 'off'
    if scheduled:
        with _lock:
            op['outcome'].setdefault('fade_state', 'pending')
            op['outcome'].setdefault('shutdown_state', 'pending')
    finish(op, 'starting', 'checking_speaker')
    if _resolve(op) is None:
        if scheduled and op['outcome'].get('state') != 'canceled':
            update_outcome(op, fade_state='unknown', shutdown_state='unknown')
        return
    from app.core import radio_relay, relay_playback
    session = radio_relay.for_device(op['device_id'])
    if session is not None and session['owner'] == op['outcome']['operation_id']:
        relay_playback.run_off(op, session, fade_out_duration, power_off=scheduled)
        return
    data = _read(op)
    if data is None:
        if scheduled and op['outcome'].get('state') != 'canceled':
            update_outcome(op, fade_state='unknown', shutdown_state='unknown')
        return
    if data.get('status', '').upper() == 'STANDBY':
        if scheduled:
            update_outcome(op, fade_state='skipped', shutdown_state='completed')
            finish(op, 'completed', 'already_standby', data.get('observed_at'))
        else:
            finish(op, 'skipped', 'already_standby', data.get('observed_at'))
        return
    if protected_station and not _matches_op(op, data):
        if scheduled:
            update_outcome(op, fade_state='canceled', shutdown_state='canceled')
        reason = ('radio_station_changed'
                  if (op['outcome'].get('station_id') or op['outcome'].get('radio_mode') == 'native')
                  else 'playback_changed')
        finish(op, 'canceled', reason)
        return
    previous_volume = op['expected_volume']
    op['initial_state'] = data.get('status', '').upper()
    if not protected_station:
        op['expected'] = data.get('content_identity') or {'source': data.get('source_type', '')}
    ip = _address(op)
    if ip is None:
        if scheduled and op['outcome'].get('state') != 'canceled':
            update_outcome(op, fade_state='unknown', shutdown_state='unknown')
        return
    volume = status.get_volume(ip, timeout=_budget(op))
    if volume is None:
        if scheduled:
            update_outcome(op, fade_state='unknown', shutdown_state='unknown')
        finish(op, 'unknown', 'volume_observation_unavailable')
        return
    if protected_station and volume != previous_volume:
        if scheduled:
            update_outcome(op, fade_state='canceled', shutdown_state='canceled')
        finish(op, 'canceled', 'volume_changed')
        return
    op['expected_volume'] = volume
    op['verified'] = True
    curve = str(op['outcome'].get('fade_curve') or 'linear')
    duration = min(MAX_FADE_SECONDS, max(0.0, fade_out_duration))
    op['deadline'] = time.monotonic() + duration + 120.0
    if duration > 0 and volume > 0:
        if scheduled:
            update_outcome(op, fade_state='starting')
        fade_started = time.monotonic()
        current_volume = volume
        while current_volume > 0:
            _, due = _next_fade_target(volume, 0, current_volume, time.monotonic() - fade_started, duration, curve=curve)
            if not wait(op, max(0.0, fade_started + due - time.monotonic())) or not _guard(op):
                if scheduled:
                    state = 'canceled' if op['outcome'].get('state') == 'canceled' else 'unknown'
                    update_outcome(op, fade_state=state, shutdown_state=state)
                return
            value, _ = _next_fade_target(volume, 0, current_volume, time.monotonic() - fade_started, duration, curve=curve)
            if not _volume(op, value):
                if scheduled:
                    state = 'canceled' if op['outcome'].get('state') == 'canceled' else 'unknown'
                    update_outcome(op, fade_state=state, shutdown_state=state)
                return
            current_volume = value
        if scheduled:
            update_outcome(op, fade_state='completed')
    elif scheduled:
        update_outcome(op, fade_state='skipped')
    if not _guard(op):
        if scheduled:
            state = 'canceled' if op['outcome'].get('state') == 'canceled' else 'unknown'
            update_outcome(op, shutdown_state=state)
        return
    if scheduled:
        update_outcome(op, shutdown_state='starting')
    if not _write(op, lambda ip: control.power_action(ip, timeout=_budget(op, 3.0))):
        if scheduled:
            state = 'canceled' if op['outcome'].get('state') == 'canceled' else 'unknown'
            update_outcome(op, shutdown_state=state)
        return
    op['deadline'] = min(op['deadline'], time.monotonic() + 5.0)
    last_data: status.PlaybackState | None = None
    while current(op) and time.monotonic() < op['deadline']:
        check_ip = _address(op, verify=False)
        if check_ip is None:
            if scheduled:
                state = 'canceled' if op['outcome'].get('state') == 'canceled' else 'unknown'
                update_outcome(op, shutdown_state=state)
            return
        last_data = status.get_now_playing(check_ip, timeout=_budget(op))
        if not current(op):
            if scheduled and op['outcome'].get('state') == 'canceled':
                update_outcome(op, shutdown_state='canceled')
            return
        observed_at = last_data.get('observed_at')
        if (last_data.get('device_id') == op['device_id']
                and isinstance(observed_at, (int, float)) and not isinstance(observed_at, bool)
                and last_data.get('status', '').upper() == 'STANDBY'):
            if scheduled:
                update_outcome(op, shutdown_state='completed')
            finish(op, 'completed', 'speaker_reported_standby', observed_at)
            return
        remaining = op['deadline'] - time.monotonic()
        if remaining <= 0:
            break
        op['changed'].wait(min(0.25, remaining))
        op['changed'].clear()
    if not current(op):
        if scheduled and op['outcome'].get('state') == 'canceled':
            update_outcome(op, shutdown_state='canceled')
        return
    if scheduled:
        update_outcome(op, shutdown_state='unknown')
    finish(op, 'unknown', 'standby_not_verified', last_data.get('observed_at') if last_data else None)
