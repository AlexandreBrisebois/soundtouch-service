from app.core import playback
from app.scheduler import jobs
from tests.test_playback_operations import device as device  # noqa: F401
import json
import logging
from concurrent.futures import Future
from datetime import datetime

import pytest


def test_queued_run_sanitizes_arguments_and_uses_operation(monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', InlinePool())
    monkeypatch.setattr(jobs.playback, 'run_on', lambda *args: calls.append(args))
    schedule = jobs.sanitize_config({'Room': [{
        'name': 'Morning', 'on_time': '06:15', 'preset': 99, 'volume': 250,
        'fade_in_duration': -1}]})['Room'][0]
    accepted = jobs.queue_on('Room', schedule, force=True)
    assert [(op['speaker'], *rest) for op, *rest in calls] == [('Room', 6, 100, None, 0.0, True)]
    assert calls[0][0]['outcome']['operation_id'] == accepted['operation_id']


def test_queued_end_uses_cancelable_operation(monkeypatch):
    calls = []
    monkeypatch.setattr(jobs, 'CONTROL_WORKER_POOL', InlinePool())
    monkeypatch.setattr(jobs.playback, 'run_off', lambda *args: calls.append(args))
    owner = jobs.playback.begin('Room', 'Morning', 'ABC')
    owner['outcome']['automatic_schedule'] = True
    owner['expected'], owner['expected_volume'] = {'source': 'AUX'}, 10
    jobs.playback.confirm_schedule_owner(owner)
    owner_id = owner['outcome']['operation_id']
    jobs.queue_off('Room', {'name': 'Morning', 'fade_out_duration': 30}, owner_id)
    assert [(op['speaker'], duration) for op, duration in calls] == [('Room', 30)]
    assert calls[0][0]['outcome']['stops_operation_id'] == owner_id
    jobs.playback.cancel('Room')
    assert not jobs.playback.current(calls[0][0])


def test_sanitize_config_normalizes_legacy_entries():
    config = {
        "Living Room": [
            {
                "name": " Weekend Alarm ",
                "days": ["Saturday", "SUNDAY", "noday"],
                "on_time": "09:00",
                "off_time": "10:30",
                "preset": "9",
                "volume": "500",
                "fade_in_duration": "15",
                "fade_out_duration": -4,
                "paused": 1,
            },
            {
                "name": "Bad",
                "days": ["noday"],
                "on_time": "bad",
                "off_time": None,
            },
        ],
        "Bedroom": "not-a-list",
    }

    assert jobs.sanitize_config(config) == {
        "Living Room": [
            {
                "name": "Weekend Alarm",
                "days": ["saturday", "sunday"],
                "on_time": "09:00",
                "off_time": "10:30",
                "preset": 6,
                "source": None,
                "volume": 100,
                "fade_in_duration": 15.0,
                "fade_out_duration": 0.0,
                "paused": True,
            }
        ]
    }


def test_load_config_migrates_legacy_document_to_versioned_format(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    legacy = {
        "Living Room": [
            {
                "name": "Morning",
                "days": ["monday"],
                "on_time": "06:15",
                "off_time": "07:00",
                "preset": 1,
                "volume": 10,
            }
        ]
    }
    config_path.write_text(json.dumps(legacy), encoding="utf-8")
    monkeypatch.setattr(jobs, "CONFIG_FILE_PATH", config_path)

    loaded = jobs.load_config()
    assert loaded is not None
    assert "Living Room" in loaded

    document = json.loads(config_path.read_text(encoding="utf-8"))
    assert document["version"] == jobs.CONFIG_SCHEMA_VERSION
    assert "schedules" in document


def test_load_config_reads_versioned_document(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    versioned = {
        "version": jobs.CONFIG_SCHEMA_VERSION,
        "schedules": {
            "Bedroom": [
                {
                    "name": "Wind Down",
                    "days": ["sunday"],
                    "on_time": "21:00",
                    "off_time": "22:00",
                    "source": "AUX",
                    "volume": 15,
                }
            ]
        },
    }
    config_path.write_text(json.dumps(versioned), encoding="utf-8")
    monkeypatch.setattr(jobs, "CONFIG_FILE_PATH", config_path)

    loaded = jobs.load_config()
    assert loaded == {
        "Bedroom": [
            {
                "name": "Wind Down",
                "days": ["sunday"],
                "on_time": "21:00",
                "off_time": "22:00",
                "preset": None,
                "source": "AUX",
                "volume": 15,
                "fade_in_duration": jobs.DEFAULT_FADE_IN_DURATION_SECONDS,
                "fade_out_duration": jobs.DEFAULT_FADE_OUT_DURATION_SECONDS,
                "paused": False,
            }
        ]
    }


def test_sanitize_config_emits_structured_warning_fields(caplog):
    bad_config = {
        "Living Room": [
            {
                "name": "Bad",
                "days": ["notaday"],
                "on_time": "06:15",
                "off_time": "07:00",
            }
        ]
    }

    with caplog.at_level(logging.WARNING, logger="app.scheduler.jobs"):
        result = jobs.sanitize_config(bad_config)

    assert result == {}
    matching = [
        rec for rec in caplog.records
        if rec.msg == "Skipping schedule: no valid day names."
    ]
    assert matching
    assert matching[0].event_fields["speaker"] == "Living Room"
    assert matching[0].event_fields["schedule"] == "Bad"


def test_background_worker_pool_recreated_after_shutdown(monkeypatch):
    """Verify that start_daemon() recreates the pool after shutdown_daemon() teardown."""
    monkeypatch.setattr(jobs, "_config_worker_thread", None)
    monkeypatch.setattr(jobs, "_scheduler_thread", None)
    monkeypatch.setattr(jobs, "BACKGROUND_WORKER_POOL", None)

    # Prevent real threads from starting
    class FakeThread:
        def __init__(self, *args, **kwargs):
            pass
        def start(self):
            pass
        def is_alive(self):
            return False
        def join(self, timeout=None):
            pass

    monkeypatch.setattr(jobs.threading, "Thread", FakeThread)

    # start_daemon() should create the pool when it is None
    jobs.start_daemon()
    assert jobs.BACKGROUND_WORKER_POOL is not None
    pool_first = jobs.BACKGROUND_WORKER_POOL

    # shutdown_daemon() should shut down and reset the pool to None
    jobs.shutdown_daemon(timeout=0.1)
    assert jobs.BACKGROUND_WORKER_POOL is None

    # start_daemon() should recreate the pool after shutdown
    jobs.start_daemon()
    assert jobs.BACKGROUND_WORKER_POOL is not None
    assert jobs.BACKGROUND_WORKER_POOL is not pool_first

    # Cleanup
    jobs.shutdown_daemon(timeout=0.1)


def test_submit_background_task_drops_task_when_pool_is_none(monkeypatch, caplog):
    """Verify submit_background_task() logs a warning and returns when pool is None."""
    monkeypatch.setattr(jobs, "BACKGROUND_WORKER_POOL", None)

    called = []

    with caplog.at_level(logging.WARNING, logger="app.scheduler.jobs"):
        jobs.submit_background_task(lambda: called.append(True))

    assert not called
    assert any(
        rec.levelname == "WARNING" and "task dropped" in rec.message
        for rec in caplog.records
    )



def test_queue_on_coalesces_pending_double_click(monkeypatch):
    jobs.playback.reset()
    class Pool:
        def submit(self, *args, **kwargs):
            calls.append(args)
            class Future:
                def add_done_callback(self, cb):
                    pass
            return Future()
    calls = []
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', Pool())
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    first = jobs.queue_on('Room', schedule, force=True)
    second = jobs.queue_on('Room', schedule, force=True)
    assert first['operation_id'] == second['operation_id']
    assert len(calls) == 1
    jobs.cancel_operation('Room')
    calls[0][0](*calls[0][1:])
    assert jobs.get_last_outcome('Room')['state'] == 'canceled'


def test_worker_exception_finishes_operation(monkeypatch):
    jobs.playback.reset()
    op = jobs.playback.begin('Room')
    def fail(_):
        raise RuntimeError('private URL must not escape')
    jobs._execute_operation(fail, op)
    assert jobs.get_last_outcome('Room')['state'] == 'failed'
    assert jobs.get_last_outcome('Room')['reason'] == 'internal_error'


def test_explicit_speaker_identity_survives_normalization():
    raw = jobs.get_default_config()
    raw['Target Speaker 1'][0]['speaker_id'] = 'ABC123'
    normalized = jobs.sanitize_config(raw)
    assert normalized['Target Speaker 1'][0]['speaker_id'] == 'ABC123'


def test_nonfinite_fades_are_bounded():
    assert jobs._coerce_non_negative_float(float('inf'), 300) == 300
    assert jobs._coerce_non_negative_float(float('nan'), 300) == 300
    assert jobs._coerce_non_negative_float(99999999, 300) == jobs.playback.MAX_FADE_SECONDS


def test_concurrent_run_now_admission_submits_once(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    jobs.playback.reset()
    calls = []
    class Pool:
        def submit(self, *args):
            calls.append(args)
            class Future:
                def add_done_callback(self, callback):
                    pass
            return Future()
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', Pool())
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    barrier = threading.Barrier(2)
    def request():
        barrier.wait(timeout=2)
        return jobs.queue_on('Room', schedule, force=True)
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(request) for _ in range(2)]
        results = [future.result(timeout=2) for future in futures]
    assert len(calls) == 1
    assert results[0]['operation_id'] == results[1]['operation_id']


def scheduler_frames(monkeypatch, stamps, schedule):
    import time
    frames = [time.strptime(stamp, '%Y-%m-%d %H:%M') for stamp in stamps]
    index = [0]
    class Stop:
        def is_set(self):
            return index[0] >= len(frames)
        def wait(self, _):
            index[0] += 1
    monkeypatch.setattr(jobs, '_stop_event', Stop())
    monkeypatch.setattr(jobs, '_processed_occurrences', set())
    monkeypatch.setattr(jobs, 'load_config', lambda: {'Room': [schedule]})
    monkeypatch.setattr(jobs.time, 'localtime', lambda: frames[index[0]])
    calls = []
    monkeypatch.setattr(jobs, 'queue_on', lambda *a: calls.append('on'))
    monkeypatch.setattr(jobs, 'queue_off', lambda *a: calls.append('off'))
    jobs.run_scheduler_loop()
    return calls


def test_scheduler_skips_missed_minutes_and_paused_schedules(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    assert scheduler_frames(monkeypatch, ['2026-10-21 06:14', '2026-10-21 06:16'], schedule) == []
    schedule['paused'] = True
    assert scheduler_frames(monkeypatch, ['2026-10-21 06:15'], schedule) == []


def test_fall_back_wall_minute_fires_once_per_date(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule['on_time'] = '01:30'
    assert scheduler_frames(monkeypatch, ['2026-11-01 01:29', '2026-11-01 01:30',
                                          '2026-11-01 01:00', '2026-11-01 01:30'], schedule) == ['on']


def test_spring_gap_has_no_catchup(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule['on_time'] = '02:30'
    assert scheduler_frames(monkeypatch, ['2026-03-08 01:59', '2026-03-08 03:00'], schedule) == []


def test_next_run_has_offset_zone_and_skips_dst_gap(monkeypatch):
    import os
    import time
    from datetime import datetime, timezone
    previous = os.environ.get('TZ')
    os.environ['TZ'] = 'America/New_York'
    time.tzset()
    try:
        schedule = jobs.get_default_config()['Target Speaker 1'][0]
        schedule.update(on_time='02:30', off_time=None)
        monkeypatch.setattr(jobs, 'current_config', {'Room': [schedule]})
        monkeypatch.setattr(jobs, '_processed_occurrences', set())
        instant = datetime(2026, 3, 8, 6, 0, tzinfo=timezone.utc).timestamp()
        monkeypatch.setattr(jobs.time, 'time', lambda: instant)
        runtime = jobs.get_schedule_runtime('Room')[0]
        assert runtime['timezone'] == 'America/New_York'
        assert runtime['next_run'] == '2026-03-09T02:30:00-04:00'
    finally:
        if previous is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = previous
        time.tzset()


def test_station_queue_preserves_direct_binding_and_routine_parameters(monkeypatch):
    from app.core import playback
    playback.reset()
    queued = []
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', object())
    monkeypatch.setattr(jobs, 'submit_background_task', lambda *args: queued.append(args) or True)
    schedule = jobs._normalize_schedule({'name': 'Radio', 'on_time': '07:00', 'off_time': '08:00', 'station_id': 'b' * 32, 'speaker_id': 'ABC', 'volume': 17, 'fade_in_duration': 20}, 'Room', 0)
    assert schedule['preset'] is None and schedule['source'] is None
    jobs.queue_on('Room', schedule)
    args = queued[0]
    assert args[1] is playback.run_on
    assert args[3:] == (None, 17, None, 20, False, None, 'b' * 32, True)
    assert args[2]['device_id'] == 'ABC'


@pytest.fixture
def scheduler_timezone(monkeypatch):
    import time
    monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_occurrence_end_pairs_overnight_with_start_day(scheduler_timezone):
    from datetime import timezone
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule.update(on_time='23:00', off_time='01:00', days=['monday'])
    start = datetime(2026, 11, 3, 4, 0, tzinfo=timezone.utc).timestamp()
    end = jobs._occurrence_end(start, schedule)
    assert datetime.fromtimestamp(end).strftime('%A %Y-%m-%d %H:%M') == 'Tuesday 2026-11-03 01:00'


def test_occurrence_end_shifts_spring_gap_and_selects_first_fold(scheduler_timezone):
    from datetime import timezone
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule.update(on_time='23:00', off_time='02:30')
    spring = datetime(2026, 3, 8, 4, 0, tzinfo=timezone.utc).timestamp()
    assert datetime.fromtimestamp(jobs._occurrence_end(spring, schedule)).strftime('%H:%M') == '03:00'
    schedule['off_time'] = '01:30'
    fall = datetime(2026, 11, 1, 3, 0, tzinfo=timezone.utc).timestamp()
    end = jobs._occurrence_end(fall, schedule)
    assert datetime.fromtimestamp(end, timezone.utc).strftime('%H:%M') == '05:30'


def test_reconcile_retries_worker_reservation_and_shortens_missed_fade(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule.update(on_time='06:00', off_time='07:00', fade_out_duration=60)
    end = {'speaker': 'Room', 'schedule': schedule, 'end': 100.0,
           'state': 'pending', 'reason': None, 'late_seconds': 0.0}
    monkeypatch.setattr(jobs, '_scheduled_ends', {'op': end})
    monkeypatch.setattr(jobs.playback, 'schedule_owner', lambda *args: True)
    results = iter([None, {'state': 'accepted'}])
    submitted = []
    def queue(speaker, saved, owner, duration):
        submitted.append((speaker, owner, duration))
        return next(results)
    monkeypatch.setattr(jobs, 'queue_off', queue)
    jobs._reconcile_ends(110.0)
    assert end['state'] == 'pending' and end['reason'] == 'worker_unavailable'
    jobs._reconcile_ends(170.0)
    jobs._reconcile_ends(180.0)
    assert submitted == [('Room', 'op', 50.0), ('Room', 'op', 0.0)]
    assert end['state'] == 'dispatching' and end['late_seconds'] == 70


def test_reconcile_never_adopts_replacement_session(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    end = {'speaker': 'Room', 'schedule': schedule, 'end': 100.0,
           'state': 'pending', 'reason': None, 'late_seconds': 0.0}
    monkeypatch.setattr(jobs, '_scheduled_ends', {'old': end})
    monkeypatch.setattr(jobs.playback, 'schedule_owner', lambda *args: False)
    monkeypatch.setattr(jobs.playback, 'last', lambda _: {'operation_id': 'new', 'terminal': False})
    monkeypatch.setattr(jobs, 'queue_off', lambda *args: pytest.fail('must not stop new owner'))
    jobs._reconcile_ends(110.0)
    assert end['state'] == 'skipped'


def test_capture_end_keeps_original_schedule_after_edit(monkeypatch, scheduler_timezone):
    from datetime import timezone
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule.update(on_time='23:00', off_time='01:00', fade_out_duration=60)
    monkeypatch.setattr(jobs, '_scheduled_ends', {})
    start = datetime(2026, 11, 3, 4, 0, tzinfo=timezone.utc).timestamp()
    jobs._capture_end('Room', schedule, {'operation_id': 'op'}, start)
    schedule.update(off_time='04:00', fade_out_duration=10, paused=True)
    saved = jobs._scheduled_ends['op']['schedule']
    assert saved['off_time'] == '01:00' and saved['fade_out_duration'] == 60


def test_end_worker_does_not_claim_success_when_lease_unconfirmed(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    end = {'speaker': 'Room', 'schedule': schedule, 'end': 100.0,
           'state': 'dispatching', 'reason': None, 'late_seconds': 0.0}
    monkeypatch.setattr(jobs, '_scheduled_ends', {'op': end})
    monkeypatch.setattr(jobs.playback, 'begin_schedule_off', lambda *args: None)
    monkeypatch.setattr(jobs.playback, 'schedule_owner', lambda *args: True)
    monkeypatch.setattr(jobs.playback, 'run_off', lambda *args: pytest.fail('must not write'))
    jobs._execute_scheduled_off('Room', schedule, 'op', 0)
    assert end['state'] == 'unknown' and end['reason'] == 'shutdown_ownership_unconfirmed'


def test_off_only_runtime_explains_why_audio_is_not_adopted(monkeypatch):
    schedule = jobs.get_default_config()['Target Speaker 1'][0]
    schedule['on_time'] = None
    monkeypatch.setattr(jobs, 'current_config', {'Room': [schedule]})
    monkeypatch.setattr(jobs, '_scheduled_ends', {})
    runtime = jobs.get_schedule_runtime('Room')[0]
    assert runtime['end_state'] == 'skipped'
    assert runtime['end_reason'] == 'schedule_no_owned_occurrence'


def test_write_config_atomic_and_ebusy_fallback(tmp_path, monkeypatch):
    import errno
    import json
    target = tmp_path / 'nested' / 'config.json'
    monkeypatch.setattr(jobs, 'CONFIG_FILE_PATH', target)
    sample = {'Room': [jobs.get_default_config()['Target Speaker 1'][0]]}

    jobs._write_config(sample)
    assert target.exists()
    assert json.loads(target.read_text(encoding='utf-8'))['schedules']['Room'][0]['name'] == 'Morning Routine'

    def raise_ebusy(_src, _dst):
        raise OSError(errno.EBUSY, 'Device or resource busy')

    monkeypatch.setattr(jobs.os, 'replace', raise_ebusy)
    sample['Room'][0]['volume'] = 25
    jobs._write_config(sample)
    assert json.loads(target.read_text(encoding='utf-8'))['schedules']['Room'][0]['volume'] == 25
    leftover = [p for p in target.parent.iterdir() if p.name.startswith('.config.')]
    assert leftover == []


def test_scheduled_end_persists_and_restores_safely_across_restart(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.core import playback
    playback.reset()
    ends_file = tmp_path / 'state' / 'scheduled_ends.json'
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(ends_file))
    with jobs._end_lock:
        jobs._scheduled_ends.clear()

    identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:1'}
    state = {'status': 'Playing', 'source_type': 'STORED_MUSIC', 'content_identity': dict(identity)}
    speaker_volume = [8]
    power_calls = []

    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda s, did=None: {'name': s, 'ip': '10.0.0.5', 'device_id': 'DEV1'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda ip, timeout=None: 'DEV1')
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda ip, timeout=None: {
        'device_id': 'DEV1', 'observed_at': 100.0, **state,
    })
    monkeypatch.setattr(playback.status, 'get_volume', lambda ip, timeout=None: speaker_volume[0])
    monkeypatch.setattr(playback.control, 'power_action', lambda ip, timeout=None: (
        power_calls.append(ip) or state.update(status='Standby', source_type='STANDBY', content_identity=None) or True
    ))
    monkeypatch.setattr(playback.time, 'time', lambda: 100.0)

    schedule = {
        'name': 'Morning', 'days': ['monday'], 'on_time': '07:00', 'off_time': '07:30',
        'preset': 1, 'source': None, 'volume': 8, 'fade_in_duration': 0.0, 'fade_out_duration': 0.0, 'paused': False,
    }
    op = playback.begin('Room', 'Morning', 'DEV1')
    op['outcome']['automatic_schedule'] = True
    op['device_id'] = 'DEV1'
    op['expected'] = dict(identity)
    op['expected_volume'] = 8
    op['verified'] = True
    playback.confirm_schedule_owner(op)
    playback.finish(op, 'playing', 'speaker_reported_playing', 100.0)

    with jobs._end_lock:
        jobs._scheduled_ends[op['outcome']['operation_id']] = {
            'speaker': 'Room', 'schedule': schedule, 'end': 500.0,
            'state': 'pending', 'reason': None, 'late_seconds': 0.0,
        }
    jobs._persist_scheduled_ends()
    assert ends_file.exists()

    # Simulate container restart: wipe volatile state completely.
    playback.reset()
    with jobs._end_lock:
        jobs._scheduled_ends.clear()

    restored, dropped = jobs._restore_scheduled_ends(450.0)
    assert (restored, dropped) == (1, 0)

    # Case 1: Speaker is still playing the exact scheduled music & volume -> turns off.
    pool = ThreadPoolExecutor(max_workers=2)
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', pool)
    try:
        jobs._reconcile_ends(500.0)
        pool.shutdown(wait=True)
    finally:
        monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', None)
    assert power_calls == ['10.0.0.5']
    assert playback.last('Room')['state'] == 'completed'

    # Case 2: If speaker volume changed while Wisp was down, restored lease cancels without POWER.
    playback.reset()
    with jobs._end_lock:
        jobs._scheduled_ends.clear()
    power_calls.clear()
    state.update(status='Playing', source_type='STORED_MUSIC', content_identity=dict(identity))
    op2 = playback.begin('Room', 'Morning', 'DEV1')
    op2['outcome']['automatic_schedule'] = True
    op2['device_id'] = 'DEV1'
    op2['expected'] = dict(identity)
    op2['expected_volume'] = 8
    playback.confirm_schedule_owner(op2)
    playback.finish(op2, 'playing', 'speaker_reported_playing', 100.0)
    with jobs._end_lock:
        jobs._scheduled_ends[op2['outcome']['operation_id']] = {
            'speaker': 'Room', 'schedule': schedule, 'end': 500.0,
            'state': 'pending', 'reason': None, 'late_seconds': 0.0,
        }
    jobs._persist_scheduled_ends()
    playback.reset()
    with jobs._end_lock:
        jobs._scheduled_ends.clear()
    assert jobs._restore_scheduled_ends(450.0) == (1, 0)

    speaker_volume[0] = 22  # User raised volume while Wisp restarted.
    pool2 = ThreadPoolExecutor(max_workers=2)
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', pool2)
    try:
        jobs._reconcile_ends(500.0)
        pool2.shutdown(wait=True)
    finally:
        monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', None)
    assert power_calls == []
    assert playback.last('Room')['state'] == 'canceled'
    assert playback.last('Room')['reason'] == 'volume_changed'


class InlinePool:
    def submit(self, callback, *args, **kwargs):
        future = Future()
        try:
            future.set_result(callback(*args, **kwargs))
        except Exception as error:
            future.set_exception(error)
        return future


@pytest.fixture
def sleep_timers(monkeypatch):
    timers = []

    class Timer:
        def __init__(self, interval, function, args):
            self.interval, self.function, self.args = interval, function, args
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

        def fire(self):
            self.function(*self.args)

    monkeypatch.setattr(jobs.threading, 'Timer', Timer)
    monkeypatch.setattr(jobs, 'CONTROL_WORKER_POOL', InlinePool())
    yield timers
    jobs.cancel_sleep_timer('Room')


def playing_room(device, monkeypatch):
    state, _, calls = device
    state.update(status='Playing', source_type='AUX', content_identity={'source': 'AUX'})

    def power(_, **kw):
        calls.append(('power', 1))
        state.update(status='Standby', source_type='STANDBY')
        return True

    monkeypatch.setattr(playback.control, 'power_action', power)


def test_fired_sleep_timer_fades_the_playing_room_down_and_powers_it_off(
        device, sleep_timers, monkeypatch):
    playing_room(device, monkeypatch)
    jobs.schedule_sleep_timer('Room', 30, fade_out_seconds=120)
    assert sleep_timers[0].interval == 1800
    assert device[2] == []
    sleep_timers[0].fire()
    levels = [value for name, value in device[2] if name == 'volume']
    assert levels == sorted(levels, reverse=True) and len(levels) > 1 and levels[-1] == 0
    assert device[2][-1] == ('power', 1)
    outcome = jobs.get_last_outcome('Room')
    assert outcome['schedule_name'] == 'Sleep Timer'
    assert outcome['state'] == 'completed'
    assert outcome['reason'] == 'speaker_reported_standby'
    assert jobs.get_sleep_timer('Room') == {'speaker': 'Room', 'active': False}


def test_fired_sleep_timer_leaves_a_standby_room_alone(device, sleep_timers):
    jobs.schedule_sleep_timer('Room', 1)
    sleep_timers[0].fire()
    assert device[2] == []
    assert jobs.get_last_outcome('Room') is None
    assert jobs.get_sleep_timer('Room')['active'] is False


def test_replaced_sleep_timer_cannot_stop_the_room(device, sleep_timers, monkeypatch):
    playing_room(device, monkeypatch)
    jobs.schedule_sleep_timer('Room', 1)
    jobs.schedule_sleep_timer('Room', 60)
    sleep_timers[0].fire()
    assert device[2] == []
    assert jobs.get_sleep_timer('Room')['minutes'] == 60


def test_manual_control_reaches_the_speaker_and_cancels_automation(device):
    playback.begin('Room', 'Morning')
    addresses = []
    assert jobs.manual_control('Room', lambda ip: addresses.append(ip) or True) is True
    assert addresses == ['fake']
    assert jobs.get_last_outcome('Room')['state'] == 'canceled'
    assert jobs.get_last_outcome('Room')['reason'] == 'manual_override'


@pytest.mark.parametrize('submit', [jobs.submit_background_task, jobs.submit_control_task])
def test_failed_worker_task_is_logged_without_its_message(monkeypatch, caplog, submit):
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', InlinePool())
    monkeypatch.setattr(jobs, 'CONTROL_WORKER_POOL', InlinePool())

    def explode():
        raise ValueError('private-token')

    with caplog.at_level(logging.ERROR):
        assert submit(explode) is True
    assert 'Background task failed (ValueError).' in caplog.messages
    assert 'private-token' not in caplog.text


def test_successful_and_canceled_worker_tasks_log_no_failure(monkeypatch, caplog):
    canceled = Future()
    canceled.cancel()

    class Pool:
        def submit(self, callback):
            return canceled

    with caplog.at_level(logging.ERROR):
        monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', InlinePool())
        assert jobs.submit_background_task(lambda: None)
        monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', Pool())
        assert jobs.submit_background_task(lambda: None)
    assert not caplog.records
