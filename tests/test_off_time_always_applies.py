"""The OFF time of a non-radio routine always applies, driven through the scheduler."""
import json
import time as real_time
from concurrent.futures import Future

import pytest

from app.core import library, playback, quarantine, routine_off
from app.scheduler import jobs, scheduled_off
from tests.test_radio_relay import device as device, radio as radio, start

NAS = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'album/1'}
MANUAL = {'source': 'SPOTIFY', 'sourceAccount': 'me', 'location': 'playlist/9'}
POWER = ('power', 1)


class Pool:
    def __init__(self):
        self.held = None

    def submit(self, callback, *args, **kwargs):
        future = Future()
        if self.held is None:
            future.set_result(callback(*args, **kwargs))
        else:
            self.held.append((callback, args))
        return future

    def release(self):
        held, self.held = self.held, None
        for callback, args in held:
            callback(*args)


class Speaker:
    def __init__(self):
        self.status = 'Standby'
        self.source = 'STANDBY'
        self.content = None
        self.volume = 15
        self.calls = []
        self.acknowledges = True
        self.on_write = lambda value: None

    def listen(self, content=MANUAL, volume=20):
        self.status, self.source = 'Playing', content['source']
        self.content, self.volume = dict(content), volume

    def standby(self):
        self.status, self.source, self.content = 'Standby', 'STANDBY', None

    def observe(self, *_, **__):
        return {'device_id': 'ABC', 'observed_at': real_time.time(), 'status': self.status,
                'source_type': self.source, 'content_identity': self.content and dict(self.content)}

    def set_volume(self, _ip, value, **__):
        self.calls.append(('volume', value))
        self.volume = value
        self.on_write(value)
        return self.acknowledges

    def play_preset(self, _ip, preset_num=1, **__):
        self.calls.append(('preset', preset_num))
        self.listen(NAS, self.volume)
        return True

    def power(self, _ip, **__):
        self.calls.append(POWER)
        self.standby()
        return True


def forget_everything():
    playback.reset()
    with jobs._end_lock:
        jobs._scheduled_ends.clear()
    with jobs._occurrence_lock:
        jobs._processed_occurrences.clear()


@pytest.fixture
def speaker(monkeypatch):
    forget_everything()
    fake = Speaker()
    monkeypatch.delenv('WISP_SCHEDULED_ENDS_FILE', raising=False)
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: {
        'name': 'Room', 'ip': 'fake', 'device_id': 'ABC'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda *a, **k: 'ABC')
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(NAS))
    monkeypatch.setattr(playback.status, 'get_now_playing', fake.observe)
    monkeypatch.setattr(playback.status, 'get_volume', lambda *a, **k: fake.volume)
    monkeypatch.setattr(playback.control, 'set_volume', fake.set_volume)
    monkeypatch.setattr(playback.control, 'play_preset', fake.play_preset)
    monkeypatch.setattr(playback.control, 'power_action', fake.power)
    monkeypatch.setattr(playback, 'wait', lambda op, delay: playback.current(op))
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', Pool())
    monkeypatch.setattr(jobs, 'current_config', {})
    yield fake
    forget_everything()


def routine(name='Morning', on='06:15', off='07:30', **extra):
    return {'name': name, 'days': ['wednesday'], 'on_time': on, 'off_time': off, 'preset': 1,
            'source': None, 'volume': 5, 'fade_in_duration': 0.0, 'fade_out_duration': 1.0,
            'paused': False, **extra}


def scheduler(monkeypatch, routines, frames):
    """Run the real loop; each frame is (HH:MM, action performed before that pass)."""
    real_localtime = real_time.localtime
    stamps = [real_time.strptime('2026-10-21 ' + minute, '%Y-%m-%d %H:%M') for minute, _ in frames]
    index = [0]

    class Stop:
        def is_set(self):
            return index[0] >= len(frames)

        def wait(self, _):
            index[0] += 1
            if index[0] < len(frames) and frames[index[0]][1]:
                frames[index[0]][1]()

    with monkeypatch.context() as patch:
        patch.setattr(jobs, '_stop_event', Stop())
        patch.setattr(jobs, 'load_config', lambda: {'Room': routines})
        patch.setattr(jobs.time, 'localtime',
                      lambda *a: real_localtime(*a) if a else stamps[min(index[0], len(stamps) - 1)])
        jobs.run_scheduler_loop()


def morning(monkeypatch, speaker, meanwhile=None, **extra):
    scheduler(monkeypatch, [routine(**extra)], [
        ('06:14', None), ('06:15', None), ('07:00', meanwhile), ('07:30', None)])


def assert_powered_off_once(speaker):
    assert speaker.status == 'Standby'
    assert speaker.calls.count(POWER) == 1
    assert speaker.calls[-2:] == [('volume', 0), POWER]
    assert playback.last('Room')['reason'] == 'speaker_reported_standby'


def changed_volume_in_wisp(speaker):
    assert jobs.manual_control('Room', lambda ip: speaker.set_volume(ip, 30))


def changed_volume_on_speaker(speaker):
    speaker.volume = 30


def changed_source_on_speaker(speaker):
    speaker.listen(MANUAL)


def played_another_preset_in_wisp(speaker):
    assert jobs.manual_control('Room', lambda ip: speaker.listen(MANUAL) or True)


def cancelled_automation(speaker):
    jobs.cancel_operation('Room', reason='user_cancelled')


@pytest.mark.parametrize('takeover', [
    changed_volume_in_wisp, changed_volume_on_speaker, changed_source_on_speaker,
    played_another_preset_in_wisp, cancelled_automation])
def test_off_time_stops_what_the_owner_changed_after_the_scheduled_start(monkeypatch, speaker, takeover):
    morning(monkeypatch, speaker, meanwhile=lambda: takeover(speaker))
    assert_powered_off_once(speaker)


def test_off_time_stops_music_that_made_the_scheduled_start_skip(monkeypatch, speaker):
    speaker.listen(MANUAL)
    morning(monkeypatch, speaker)
    assert ('preset', 1) not in speaker.calls
    assert_powered_off_once(speaker)


def test_off_only_routine_stops_whatever_is_playing(monkeypatch, speaker):
    speaker.listen(MANUAL)
    morning(monkeypatch, speaker, on=None)
    assert_powered_off_once(speaker)


def test_off_only_routine_leaves_standby_alone(monkeypatch, speaker):
    morning(monkeypatch, speaker, on=None)
    assert speaker.calls == []
    assert playback.last('Room')['reason'] == 'already_standby'


def test_off_never_toggles_power_on_unknown_state(monkeypatch, speaker):
    speaker.listen(MANUAL)
    speaker.status = 'Unknown'
    morning(monkeypatch, speaker, on=None)
    assert speaker.calls == []
    assert playback.last('Room')['state'] == 'unknown'


@pytest.mark.parametrize('extra', [{'paused': True}, {'days': ['monday']}, {'on': '07:30'}])
def test_paused_unselected_and_equal_time_routines_do_nothing(monkeypatch, speaker, extra):
    speaker.listen(MANUAL)
    settings = {'on': None, **extra}
    morning(monkeypatch, speaker, **settings)
    assert speaker.calls == []


@pytest.mark.parametrize('days,expected', [(['tuesday'], 1), (['wednesday'], 0)])
def test_overnight_off_belongs_to_the_selected_start_day(monkeypatch, speaker, days, expected):
    speaker.listen(MANUAL)
    morning(monkeypatch, speaker, on='23:00', days=days)
    assert speaker.calls.count(POWER) == expected


def test_routine_paused_during_playback_does_not_turn_off(monkeypatch, speaker):
    settings = routine()
    scheduler(monkeypatch, [settings], [
        ('06:14', None), ('06:15', None), ('07:00', lambda: settings.update(paused=True)),
        ('07:30', None)])
    assert POWER not in speaker.calls


def test_off_time_edited_during_playback_keeps_the_captured_end_and_applies_the_new_one(monkeypatch, speaker):
    settings = routine()
    scheduler(monkeypatch, [settings], [
        ('06:14', None), ('06:15', None), ('07:00', lambda: settings.update(off_time='08:00')),
        ('07:30', None), ('08:00', speaker.listen)])
    assert speaker.calls.count(POWER) == 2
    assert speaker.status == 'Standby'


@pytest.mark.parametrize('takeover,reason', [
    (changed_source_on_speaker, 'playback_changed'), (cancelled_automation, 'end_missed')])
def test_off_missed_while_running_is_not_replayed_on_replaced_audio(monkeypatch, speaker, takeover, reason):
    scheduler(monkeypatch, [routine()], [
        ('06:14', None), ('06:15', None), ('07:35', lambda: takeover(speaker))])
    assert POWER not in speaker.calls
    assert jobs.get_schedule_runtime('Room')[0]['end_reason'] == reason


def test_off_missed_while_running_still_ends_its_own_audio(monkeypatch, speaker):
    scheduler(monkeypatch, [routine()], [('06:14', None), ('06:15', None), ('07:35', None)])
    assert speaker.status == 'Standby'
    assert speaker.calls[-2:] == [('volume', 5), POWER]


def test_off_still_applies_after_a_restart_without_persisted_ends(monkeypatch, speaker):
    scheduler(monkeypatch, [routine()], [('06:14', None), ('06:15', None)])
    forget_everything()
    scheduler(monkeypatch, [routine()], [('07:00', None), ('07:30', None)])
    assert_powered_off_once(speaker)


@pytest.mark.parametrize('listening', [False, True])
def test_persisted_end_survives_a_restart(monkeypatch, speaker, tmp_path, listening):
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(tmp_path / 'ends.json'))
    if listening:
        speaker.listen(MANUAL)
    scheduler(monkeypatch, [routine()], [('06:14', None), ('06:15', None)])
    forget_everything()
    speaker.listen(MANUAL)
    assert jobs._restore_scheduled_ends(real_time.mktime((2026, 10, 21, 7, 0, 0, 0, 0, -1))) == (1, 0)
    scheduler(monkeypatch, [routine()], [('07:00', None), ('07:30', None)])
    assert_powered_off_once(speaker)


def test_restored_lease_still_protects_another_routines_audio(monkeypatch, speaker, tmp_path):
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(tmp_path / 'ends.json'))
    routines = [routine('Kitchen', on='07:00', off='09:00'), routine('Bedtime', on=None, off='07:30')]
    scheduler(monkeypatch, routines, [('06:59', None), ('07:00', None)])
    forget_everything()
    jobs._restore_scheduled_ends(real_time.mktime((2026, 10, 21, 7, 10, 0, 0, 0, -1)))
    scheduler(monkeypatch, routines, [('07:29', None), ('07:30', None)])
    assert speaker.status == 'Playing'
    assert POWER not in speaker.calls


def test_off_time_leaves_another_routines_audio_alone(monkeypatch, speaker):
    bedtime = routine('Bedtime', on=None, off='07:30')
    scheduler(monkeypatch, [routine('Kitchen', on='07:00', off=None), bedtime],
              [('06:59', None), ('07:00', None), ('07:30', None)])
    assert speaker.status == 'Playing'
    assert POWER not in speaker.calls
    runtime = jobs.get_schedule_runtime('Room')[1]
    assert (runtime['end_state'], runtime['end_reason']) == ('skipped', 'other_routine_owns_speaker')


@pytest.mark.parametrize('replace', [changed_volume_on_speaker, changed_source_on_speaker])
def test_replaced_audio_is_no_longer_another_routines(monkeypatch, speaker, replace):
    bedtime = routine('Bedtime', on=None, off='07:30')
    scheduler(monkeypatch, [routine('Kitchen', on='07:00', off=None), bedtime],
              [('06:59', None), ('07:00', None), ('07:30', lambda: replace(speaker))])
    assert_powered_off_once(speaker)


def test_off_waits_for_another_routine_that_is_still_starting(monkeypatch, speaker):
    speaker.listen(MANUAL)
    pool = jobs.BACKGROUND_WORKER_POOL
    routines = [routine('Bedtime', on=None, off='07:30'), routine('Kitchen', on='07:30', off=None)]

    def hold():
        pool.held = []

    def start_other():
        start, pool.held = pool.held[0], pool.held[1:]
        start[0](*start[1])
        pool.release()

    scheduler(monkeypatch, routines, [('07:29', None), ('07:30', hold), ('07:31', start_other),
                                      ('07:31', None)])
    assert_powered_off_once(speaker)


def held_ends(monkeypatch, *names):
    pool = jobs.BACKGROUND_WORKER_POOL

    def hold():
        pool.held = []

    scheduler(monkeypatch, [routine(name, on=None) for name in names],
              [('07:29', None), ('07:30', hold)])
    held, pool.held = pool.held, None
    return held


def test_two_routines_ending_together_send_one_power(monkeypatch, speaker):
    speaker.listen(MANUAL)
    first, second = held_ends(monkeypatch, 'One', 'Two')

    def slow_power(ip, **kwargs):
        monkeypatch.setattr(playback.control, 'power_action', speaker.power)
        second[0](*second[1])
        return speaker.power(ip)

    monkeypatch.setattr(playback.control, 'power_action', slow_power)
    first[0](*first[1])
    assert_powered_off_once(speaker)


def test_unconfirmed_standby_is_not_toggled_again_straight_away(monkeypatch, speaker):
    speaker.listen(MANUAL)
    first, second = held_ends(monkeypatch, 'One', 'Two')
    clock = [0.0]

    def tick():
        clock[0] += 1.0
        return clock[0]

    monkeypatch.setattr(playback.time, 'monotonic', tick)
    monkeypatch.setattr(playback.control, 'power_action', lambda *a, **k: speaker.calls.append(POWER) or True)
    first[0](*first[1])
    second[0](*second[1])
    assert speaker.calls.count(POWER) == 1
    assert playback.last('Room')['reason'] == 'standby_not_verified'


@pytest.mark.parametrize('takeover', [changed_volume_on_speaker, changed_source_on_speaker])
def test_takeover_during_the_off_fade_cancels_it(monkeypatch, speaker, takeover):
    speaker.listen(MANUAL, volume=4)
    speaker.on_write = lambda value: value == 3 and takeover(speaker)
    morning(monkeypatch, speaker, on=None)
    assert POWER not in speaker.calls
    assert playback.last('Room')['state'] == 'canceled'


def test_track_advancement_during_the_off_fade_is_not_a_takeover(monkeypatch, speaker):
    speaker.listen(NAS, volume=4)
    speaker.on_write = lambda value: value == 2 and speaker.content.update(location='track/2')
    morning(monkeypatch, speaker, on=None)
    assert_powered_off_once(speaker)


@pytest.mark.parametrize('restart', [False, True])
def test_ambiguous_acknowledgement_still_quarantines_the_occurrence(monkeypatch, speaker, tmp_path, restart):
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(tmp_path / 'ends.json'))
    speaker.acknowledges = False
    scheduler(monkeypatch, [routine()], [('06:14', None), ('06:15', None), ('06:16', None)])
    speaker.acknowledges = True
    speaker.listen(MANUAL)
    before = list(speaker.calls)
    if restart:
        jobs._persist_scheduled_ends()
        forget_everything()
        jobs._restore_scheduled_ends(real_time.mktime((2026, 10, 21, 7, 0, 0, 0, 0, -1)))
    scheduler(monkeypatch, [routine()], [('07:00', None), ('07:30', None)])
    assert speaker.calls == before
    assert jobs.get_schedule_runtime('Room')[0]['end_reason'] == 'shutdown_ownership_unconfirmed'


@pytest.mark.parametrize('on', ['06:15', None])
def test_radio_routine_still_leaves_audio_it_does_not_own(monkeypatch, speaker, on):
    speaker.listen(MANUAL)
    morning(monkeypatch, speaker, on=on, station_id='b' * 32)
    assert speaker.calls == []
    assert speaker.status == 'Playing'


@pytest.mark.parametrize('station,released', [(None, False), ('b' * 32, True)])
def test_runtime_reports_release_only_for_radio(monkeypatch, speaker, station, released):
    settings = routine(**({'station_id': station} if station else {}))
    monkeypatch.setattr(jobs, 'current_config', {'Room': [settings]})
    monkeypatch.setattr(jobs, '_startup_ownership_lost', True)
    monkeypatch.setattr(jobs, '_scheduled_ends', {'op': {
        'speaker': 'Room', 'schedule': settings, 'end': 100.0, 'state': 'skipped',
        'reason': 'schedule_no_longer_owner', 'late_seconds': 0.0}})
    runtime = jobs.get_schedule_runtime('Room')[0]
    assert runtime['ownership_released'] is released
    assert runtime['startup_ownership_lost'] is released


@pytest.mark.parametrize('station,state', [(None, None), ('b' * 32, 'skipped')])
def test_runtime_off_only_refusal_is_for_radio_only(monkeypatch, speaker, station, state):
    settings = routine(on=None, **({'station_id': station} if station else {}))
    monkeypatch.setattr(jobs, 'current_config', {'Room': [settings]})
    assert jobs.get_schedule_runtime('Room')[0]['end_state'] == state


def test_persisted_end_gains_its_lease_once_playback_is_verified(monkeypatch, speaker, tmp_path):
    ends = tmp_path / 'ends.json'
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(ends))
    pool = jobs.BACKGROUND_WORKER_POOL

    def hold():
        pool.held = []

    scheduler(monkeypatch, [routine()], [('06:14', None), ('06:15', hold), ('06:16', pool.release)])
    assert json.loads(ends.read_text())['ends'][0]['lease']['expected'] == NAS


@pytest.mark.parametrize('change,kept', [({'lease': None}, 1), ({'lease': 'bad'}, 0)])
def test_restore_accepts_a_missing_lease_but_not_a_damaged_one(speaker, monkeypatch, tmp_path, change, kept):
    ends = tmp_path / 'ends.json'
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(ends))
    ends.write_text(json.dumps({'version': 1, 'ends': [{
        'operation_id': 'op', 'speaker': 'Room', 'schedule': routine(), 'end': 100.0, **change}]}))
    assert jobs._restore_scheduled_ends(100.0) == (kept, 1 - kept)


def kitchen_then_bedtime(monkeypatch, meanwhile):
    scheduler(monkeypatch, [routine('Kitchen', on='07:00', off=None), routine('Bedtime', on=None)],
              [('06:59', None), ('07:00', None), ('07:30', meanwhile)])
    return jobs.get_schedule_runtime('Room')[1]['end_reason']


def unreadable_state(monkeypatch, speaker):
    speaker.status, speaker.volume = 'Unknown', 40


def missing_speaker(monkeypatch, speaker):
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: None)


def another_device_answering(monkeypatch, speaker):
    speaker.volume = 40
    monkeypatch.setattr(playback.status, 'get_now_playing',
                        lambda *a, **k: {**speaker.observe(), 'device_id': 'XYZ'})


@pytest.mark.parametrize('lose', [unreadable_state, missing_speaker, another_device_answering])
def test_another_routines_audio_is_left_alone_without_contrary_evidence(monkeypatch, speaker, lose):
    reason = kitchen_then_bedtime(monkeypatch, lambda: lose(monkeypatch, speaker))
    assert reason == 'other_routine_owns_speaker'
    assert POWER not in speaker.calls


def test_another_routine_in_standby_no_longer_holds_the_speaker(monkeypatch, speaker):
    assert kitchen_then_bedtime(monkeypatch, speaker.standby) == 'already_standby'


def test_another_routines_folder_still_owns_its_later_tracks(monkeypatch, speaker):
    folder = {**NAS, 'type': 'dir'}
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(folder))
    monkeypatch.setattr(playback.control, 'play_preset',
                        lambda *a, **k: speaker.listen(folder, speaker.volume) or True)
    monkeypatch.setattr(library, 'navigate', lambda *a: {
        'items': [{**NAS, 'location': 'track/2'}], 'next_start': None})
    reason = kitchen_then_bedtime(monkeypatch, lambda: speaker.content.update(location='track/2'))
    assert reason == 'other_routine_owns_speaker'


def test_off_waits_for_another_routine_that_then_starts_playing(monkeypatch, speaker):
    pool = jobs.BACKGROUND_WORKER_POOL
    routines = [routine('Bedtime', on=None), routine('Kitchen', on='07:30', off=None)]

    def hold():
        pool.held = []

    def end_runs_first():
        start, end = pool.held
        pool.held = None
        end[0](*end[1])
        start[0](*start[1])

    scheduler(monkeypatch, routines, [('07:29', None), ('07:30', hold), ('07:31', end_runs_first),
                                      ('07:31', None)])
    assert speaker.status == 'Playing'
    assert jobs.get_schedule_runtime('Room')[0]['end_reason'] == 'other_routine_owns_speaker'


def test_a_second_end_after_a_completed_shutdown_still_applies(monkeypatch, speaker):
    speaker.listen(MANUAL)
    first, second = held_ends(monkeypatch, 'One', 'Two')
    first[0](*first[1])
    speaker.listen(MANUAL)
    second[0](*second[1])
    assert speaker.calls.count(POWER) == 2
    assert speaker.status == 'Standby'


def test_off_does_not_add_a_power_toggle_to_a_running_sleep_timer(monkeypatch, speaker):
    speaker.listen(MANUAL)
    (end,) = held_ends(monkeypatch, 'Morning')
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: {
        'ip': 'fake', 'device_id': 'ABC'})

    def slow_power(ip, **kwargs):
        monkeypatch.setattr(playback.control, 'power_action', speaker.power)
        end[0](*end[1])
        return speaker.power(ip)

    monkeypatch.setattr(playback.control, 'power_action', slow_power)
    jobs._execute_sleep_off('Room', 0)
    assert speaker.calls.count(POWER) == 1
    assert speaker.status == 'Standby'


def test_off_waits_for_the_fade_up_write_in_flight(monkeypatch, speaker):
    op = playback.begin('Room', 'Morning', 'ABC')
    op['pending_volume'] = 3
    op['volume_done'].clear()
    seen = []
    monkeypatch.setattr(op['volume_done'], 'wait',
                        lambda timeout: seen.append((op['preempt_fade_up'], playback.current(op))))
    off, reason = routine_off.begin('Room', None, routine(), False)
    assert seen == [(True, True)]
    assert reason == 'end_queued' and off is not None


@pytest.mark.parametrize('audio', [{'source': 'BLUETOOTH'}, MANUAL, NAS])
def test_off_fades_audio_with_or_without_a_location(monkeypatch, speaker, audio):
    speaker.listen(audio, volume=3)
    morning(monkeypatch, speaker, on=None)
    assert_powered_off_once(speaker)


@pytest.mark.parametrize('audio,change', [
    (MANUAL, {'location': 'playlist/10'}), (NAS, {'sourceAccount': 'other/0'})])
def test_choosing_other_music_during_the_off_fade_cancels_it(monkeypatch, speaker, audio, change):
    speaker.listen(audio, volume=4)
    speaker.on_write = lambda value: value == 3 and speaker.content.update(change)
    morning(monkeypatch, speaker, on=None)
    assert POWER not in speaker.calls
    assert playback.last('Room')['state'] == 'canceled'


def test_off_leaves_a_start_that_is_still_unverified_to_finish(monkeypatch, speaker):
    pool = jobs.BACKGROUND_WORKER_POOL

    def hold():
        pool.held = []

    scheduler(monkeypatch, [routine(on='06:15', off='06:16')],
              [('06:14', None), ('06:15', hold), ('06:16', None)])
    assert jobs.get_schedule_runtime('Room')[0]['end_state'] == 'pending'


@pytest.mark.parametrize('verified,saved', [(False, 0), (True, 1)])
def test_radio_end_is_persisted_only_with_its_lease(monkeypatch, speaker, tmp_path, verified, saved):
    ends = tmp_path / 'ends.json'
    monkeypatch.setenv('WISP_SCHEDULED_ENDS_FILE', str(ends))
    op = playback.begin('Room', 'Morning', 'ABC')
    op['outcome']['automatic_schedule'] = True
    op['expected'], op['expected_volume'] = dict(MANUAL), 5
    if verified:
        playback.confirm_schedule_owner(op)
    jobs._capture_end('Room', routine(station_id='b' * 32), op['outcome'], real_time.time())
    jobs._reconcile_ends(0.0)
    records = json.loads(ends.read_text())['ends'] if ends.exists() else []
    assert len(records) == saved


def test_radio_end_reports_ownership_lost_before_it_runs(monkeypatch, speaker):
    settings = routine(station_id='b' * 32)
    entry = {'speaker': 'Room', 'schedule': settings, 'end': 1.0, 'state': 'dispatching',
             'reason': None, 'late_seconds': 0.0}
    monkeypatch.setattr(jobs, '_scheduled_ends', {'op': entry})
    jobs._execute_scheduled_off('Room', settings, 'op', 0)
    assert (entry['state'], entry['reason']) == ('skipped', 'schedule_no_longer_owner')


def test_quarantine_is_forgotten_on_reset():
    quarantine.mark('op')
    assert quarantine.holds('op') and not quarantine.holds('other')
    quarantine.clear()
    assert not quarantine.holds('op')


def test_off_is_due_only_at_its_minute_and_once_a_day():
    monday_0730 = real_time.mktime((2026, 10, 19, 7, 30, 0, 0, 0, -1))
    settings = routine(on=None, days=['monday'])
    ran = {'speaker': 'Room', 'schedule': settings, 'end': monday_0730}

    def due(ends, speaker_name='Room', minute='07:30'):
        return scheduled_off.routine_off_due(speaker_name, settings, monday_0730, minute, ends)

    assert due([])
    assert not due([], minute='07:31')
    assert not due([ran])
    assert due([ran], speaker_name='Office')
    assert due([{**ran, 'end': monday_0730 - 86400.0}])


def test_off_takes_over_manual_relay_radio(device, radio):
    start(schedule='Test station')
    off, _ = routine_off.begin('A', None, routine(speaker_id='A'), False)
    playback.run_off(off, 0)
    assert device[1][-2:] == [('A', 'Stop'), ('A', 'power')]
    assert playback.last('A')['reason'] == 'speaker_reported_standby'


def test_quarantine_raised_while_off_waits_for_the_fade_up_stops_every_write(monkeypatch, speaker):
    speaker.listen(MANUAL)
    starting = playback.begin('Room', 'Morning', 'ABC')
    starting['pending_volume'] = 3
    starting['volume_done'].clear()
    monkeypatch.setattr(starting['volume_done'], 'wait',
                        lambda timeout: quarantine.mark('morning-run'))
    off, _ = routine_off.begin('Room', 'morning-run', routine(), False)
    playback.run_off(off, 0)
    assert speaker.calls == []
    assert playback.last('Room')['reason'] == 'shutdown_ownership_unconfirmed'


def test_a_queued_routine_is_seen_past_a_stale_device_owner(speaker):
    earlier = playback.begin('Room', 'Earlier', 'ABC')
    assert playback._resolve(earlier) is not None
    playback.cancel('Room')
    queued = playback.begin('Room', 'Breakfast', 'ABC')
    queued['outcome']['automatic_schedule'] = True
    assert routine_off.begin('Room', None, routine(), False) == (None, 'other_routine_starting')
    assert playback.current(queued)


def test_off_time_moved_later_the_same_day_is_due_again():
    monday_0730 = real_time.mktime((2026, 10, 19, 7, 30, 0, 0, 0, -1))
    monday_2100 = real_time.mktime((2026, 10, 19, 21, 0, 0, 0, 0, -1))
    moved = routine(on=None, off_time='21:00', days=['monday'])
    ran = {'speaker': 'Room', 'schedule': moved, 'end': monday_0730, 'state': 'completed'}

    def due(entry):
        return scheduled_off.routine_off_due('Room', moved, monday_2100, '21:00', [entry])

    assert due(ran)
    assert due({**ran, 'state': 'pending'})
    assert not due({**ran, 'state': 'dispatching'})
    assert not due({**ran, 'end': monday_2100})


@pytest.mark.parametrize('change,powered', [
    (lambda routines: routines.clear(), 0),
    (lambda routines: routines[0].update(name='Renamed', paused=True), 0),
    (lambda routines: routines[0].update(name='Renamed'), 1),
])
def test_removed_routine_does_not_turn_off_music_the_owner_started(monkeypatch, speaker, change, powered):
    routines = [routine()]

    def meanwhile():
        change(routines)
        speaker.listen(MANUAL)

    scheduler(monkeypatch, routines, [
        ('06:14', None), ('06:15', None), ('07:00', meanwhile), ('07:30', None)])
    assert speaker.calls.count(POWER) == powered


def test_removed_routine_still_ends_its_own_untouched_audio(monkeypatch, speaker):
    routines = [routine()]
    scheduler(monkeypatch, routines, [
        ('06:14', None), ('06:15', None), ('07:00', routines.clear), ('07:30', None)])
    assert_powered_off_once(speaker)


def test_off_leaves_another_routines_relay_radio_alone(device, radio):
    other = start(schedule='Station routine')
    other['outcome']['automatic_schedule'] = True
    playback.confirm_schedule_owner(other)
    calls = list(device[1])
    assert routine_off.begin('A', None, routine(speaker_id='A'), False) == (
        None, 'other_routine_owns_speaker')
    assert device[1] == calls and playback.current(other)


def test_an_end_that_finds_a_shutdown_running_retries_until_the_speaker_is_settled(monkeypatch, speaker):
    speaker.listen(MANUAL)
    running = playback.begin('Room', 'Earlier', 'ABC')
    running['outcome']['scheduled_shutdown'] = True
    monkeypatch.setattr(jobs, 'CONTROL_WORKER_POOL', Pool())
    settings = routine(on=None)
    monkeypatch.setattr(jobs, 'current_config', {'Room': [settings]})
    with jobs._end_lock:
        jobs._scheduled_ends['run'] = {'speaker': 'Room', 'schedule': settings, 'end': 500.0,
                                       'state': 'pending', 'reason': None, 'late_seconds': 0.0}
    jobs._reconcile_ends(500.0)
    assert jobs._scheduled_ends['run']['state'] == 'pending'
    assert speaker.calls == []
    playback.finish(running, 'canceled', 'playback_changed')
    jobs._reconcile_ends(501.0)
    assert speaker.calls.count(POWER) == 1
    assert speaker.status == 'Standby'
