"""Offline checks for occurrence-bound scheduled playback, fades, and shutdown."""

import threading
import time as real_time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core import collections, direct_radio, favorites, library, playback, radio_relay, radio_upstream, relay_playback
from app.scheduler import jobs


@pytest.fixture(autouse=True)
def clear_operations():
    playback.reset()
    with jobs._end_lock:
        jobs._scheduled_ends.clear()
    with jobs._occurrence_lock:
        jobs._processed_occurrences.clear()
    yield
    playback.reset()
    with jobs._end_lock:
        jobs._scheduled_ends.clear()
    with jobs._occurrence_lock:
        jobs._processed_occurrences.clear()


def owner():
    op = playback.begin('Room', 'Morning', 'ABC')
    op['outcome']['automatic_schedule'] = True
    op['expected'] = {'source': 'STORED_MUSIC', 'location': 'album/1'}
    op['expected_volume'] = 12
    return op


def test_off_requires_verified_exact_occurrence():
    op = owner()
    ident = op['outcome']['operation_id']
    schedule = {'name': 'Morning', 'speaker_id': 'ABC'}
    assert not playback.schedule_owner('Room', ident)
    assert playback.begin_schedule_off('Room', ident, schedule) is None
    playback.confirm_schedule_owner(op)
    assert playback.begin_schedule_off('Room', 'stale', schedule) is None
    assert playback.begin_schedule_off('Room', ident, {'name': 'Other'}) is None
    off = playback.begin_schedule_off('Room', ident, schedule)
    assert off is not None
    assert off['expected'] == op['expected']
    assert off['expected_volume'] == 12
    assert not playback.schedule_owner('Room', ident)


def test_manual_override_invalidates_later_end():
    op = owner()
    playback.confirm_schedule_owner(op)
    ident = op['outcome']['operation_id']
    playback.cancel('Room')
    assert playback.begin_schedule_off('Room', ident, {'name': 'Morning'}) is None


def test_unresolved_volume_refuses_end_without_revoking_owner():
    op = owner()
    playback.confirm_schedule_owner(op)
    op['pending_volume'] = 13
    ident = op['outcome']['operation_id']
    assert playback.begin_schedule_off('Room', ident, {'name': 'Morning'}) is None
    assert playback.schedule_owner('Room', ident)


def test_manual_run_cannot_gain_schedule_ownership():
    op = owner()
    op['outcome']['automatic_schedule'] = False
    playback.confirm_schedule_owner(op)
    assert not playback.schedule_owner('Room', op['outcome']['operation_id'])


def test_settled_acknowledged_transition_allows_end(monkeypatch):
    op = owner()
    playback.confirm_schedule_owner(op)
    op['pending_volume'] = 13
    playback.finish(op, 'unknown', 'volume_not_confirmed')
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a: {'ip': 'fake'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda *a, **k: 'ABC')
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda *a, **k: {
        'device_id': 'ABC', 'observed_at': 1, 'status': 'Playing',
        'content_identity': {'source': 'STORED_MUSIC', 'location': 'album/1'}})
    monkeypatch.setattr(playback.status, 'get_volume', lambda *a, **k: 13)
    off = playback.begin_schedule_off('Room', op['outcome']['operation_id'], {'name': 'Morning'})
    assert off is not None
    assert off['expected_volume'] == 13


@pytest.fixture
def lifecycle(monkeypatch):
    clock = [1000.0]
    for mod in (playback, relay_playback, direct_radio, jobs):
        monkeypatch.setattr(mod.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: {
        'name': 'Room', 'ip': '192.0.2.10', 'device_id': 'ABC'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda *a, **k: 'ABC')
    state = {
        'status': 'Standby',
        'source_type': 'STANDBY',
        'device_id': 'ABC',
        'content_identity': None,
    }
    volume = [12]
    calls = []
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda *a, **k: {
        **state, 'observed_at': real_time.time()})
    monkeypatch.setattr(playback.status, 'get_volume', lambda *a, **k: volume[0])

    def set_volume(ip, value, **kw):
        calls.append(('volume', value))
        volume[0] = value
        return True

    def power_action(ip, **kw):
        calls.append(('power', 1))
        state.update(status='Standby', source_type='STANDBY', content_identity=None)
        return True

    monkeypatch.setattr(playback.control, 'set_volume', set_volume)
    monkeypatch.setattr(playback.control, 'power_action', power_action)
    monkeypatch.setattr(playback, 'wait', lambda op, delay: clock.__setitem__(0, clock[0] + delay) or playback.current(op))

    queued = []
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', object())
    monkeypatch.setattr(jobs, 'submit_background_task', lambda fn, *args: queued.append((fn, args)) or True)

    def run_all():
        while queued:
            fn, args = queued.pop(0)
            fn(*args)

    return clock, state, volume, calls, run_all


def test_scheduled_nas_preset_tolerates_buffering_and_fades_to_standby(lifecycle, monkeypatch):
    clock, state, volume, calls, run_all = lifecycle
    identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'folder:1', 'type': 'dir'}
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(identity))
    reads = [0]

    def now_playing(*a, **k):
        reads[0] += 1
        current_state = dict(state, observed_at=real_time.time())
        if current_state['status'] == 'Playing' and reads[0] in (4, 14):
            current_state['status'] = 'Buffering'
        return current_state

    monkeypatch.setattr(playback.status, 'get_now_playing', now_playing)

    def play_preset(ip, preset_num=1, **kw):
        calls.append(('preset', preset_num))
        state.update(status='Playing', source_type='STORED_MUSIC', content_identity=dict(identity))
        return True

    monkeypatch.setattr(playback.control, 'play_preset', play_preset)
    schedule = {
        'name': 'Morning NAS', 'days': ['monday'], 'on_time': '07:00', 'off_time': '07:05',
        'preset': 1, 'source': None, 'volume': 4, 'fade_in_duration': 4.0, 'fade_out_duration': 4.0, 'paused': False,
    }
    outcome = jobs.queue_on('Room', schedule)
    assert outcome is not None
    jobs._capture_end('Room', schedule, outcome, 1000.0)
    run_all()
    assert playback.last('Room')['state'] == 'playing'
    assert volume[0] == 4

    end_time = jobs._scheduled_ends[outcome['operation_id']]['end']
    clock[0] = end_time
    jobs._reconcile_ends(end_time)
    run_all()
    assert state['status'] == 'Standby'
    final = playback.last('Room')
    assert final['state'] == 'completed'
    assert final['reason'] == 'speaker_reported_standby'
    assert final['fade_state'] == 'completed'
    assert final['shutdown_state'] == 'completed'
    assert jobs._scheduled_ends[outcome['operation_id']]['state'] == 'completed'
    assert [c for c in calls if c[0] == 'volume'] == [
        ('volume', 0), ('volume', 1), ('volume', 2), ('volume', 3), ('volume', 4),
        ('volume', 3), ('volume', 2), ('volume', 1), ('volume', 0),
    ]
    assert calls[-1] == ('power', 1)


def test_scheduled_collection_tracks_verified_children_and_rejects_unrelated_same_label(lifecycle, monkeypatch):
    clock, state, volume, calls, run_all = lifecycle
    binding = {
        'version': 1, 'library_id': 'lib-1', 'speaker_id': 'ABC',
        'content': {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0',
                    'location': 'folder:1', 'type': 'dir', 'name': 'Morning Mix',
                    'playable': True, 'presetable': True},
        'ancestors': [],
    }
    monkeypatch.setattr(collections, 'resolve', lambda *a: dict(binding['content']))
    monkeypatch.setattr(library, 'navigate', lambda ip, src, container, start: {
        'items': [
            {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:1', 'name': 'Track 1'},
            {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:2', 'name': 'Track 2'},
        ],
        'total': 2, 'start': 1, 'next_start': None,
    })

    def select_content(ip, content, **kw):
        calls.append(('select', content['location']))
        # Speaker starts immediately on child track 1 instead of folder:1
        state.update(status='Playing', source_type='STORED_MUSIC', content_identity={
            'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:1', 'type': 'track'})
        return True

    monkeypatch.setattr(playback.control, 'select_content', select_content)
    schedule = {
        'name': 'Collection', 'speaker_id': 'ABC', 'source_kind': 'collection', 'collection': binding,
        'days': ['monday'], 'on_time': '07:00', 'off_time': '07:05',
        'volume': 3, 'fade_in_duration': 3.0, 'fade_out_duration': 3.0, 'paused': False,
    }
    outcome = jobs.queue_on('Room', schedule)
    assert outcome is not None
    jobs._capture_end('Room', schedule, outcome, 1000.0)
    # Advance to track:2 during fade-in, then execute fade-out while on track:2
    original_wait = playback.wait

    def advance_track(op, delay):
        if op['mode'] == 'on' and op['expected_volume'] == 1:
            state['content_identity'] = {
                'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:2', 'type': 'track'}
        return original_wait(op, delay)

    monkeypatch.setattr(playback, 'wait', advance_track)
    run_all()
    assert playback.last('Room')['state'] == 'playing'
    assert volume[0] == 3

    end_time = jobs._scheduled_ends[outcome['operation_id']]['end']
    clock[0] = end_time
    jobs._reconcile_ends(end_time)
    run_all()
    assert playback.last('Room')['state'] == 'completed'
    assert state['status'] == 'Standby'

    # Now start again and replace with an unrelated STORED_MUSIC item not in the bound collection
    playback.reset()
    jobs._scheduled_ends.clear()
    state.update(status='Standby', source_type='STANDBY', content_identity=None)
    calls.clear()
    outcome2 = jobs.queue_on('Room', schedule)
    assert outcome2 is not None
    jobs._capture_end('Room', schedule, outcome2, 2000.0)
    run_all()
    assert playback.last('Room')['state'] == 'playing'
    state['content_identity'] = {
        'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'unrelated:99', 'type': 'track'}
    before = list(calls)
    end_time2 = jobs._scheduled_ends[outcome2['operation_id']]['end']
    clock[0] = end_time2
    jobs._reconcile_ends(end_time2)
    run_all()
    assert calls == before
    assert playback.last('Room')['state'] == 'canceled'
    assert jobs._scheduled_ends[outcome2['operation_id']]['state'] == 'canceled'


def test_scheduled_native_radio_full_lifecycle(lifecycle, monkeypatch):
    clock, state, volume, calls, run_all = lifecycle
    monkeypatch.setenv('WISP_BASE_URL', 'http://192.0.2.5:9001')
    content = {'source': 'LOCAL_INTERNET_RADIO', 'type': 'stationurl',
               'location': 'http://192.0.2.5:9001/api/stations/' + 'b' * 32 + '/stream', 'name': 'Jazz'}
    monkeypatch.setattr(favorites, 'station', lambda *a, **k: {'url': 'https://radio.example/live.mp3'})
    monkeypatch.setattr(favorites, 'station_content', lambda *a, **k: dict(content))
    monkeypatch.setattr(favorites, 'capabilities', lambda _: {'/select'})
    monkeypatch.setattr(library, 'read_sources', lambda _: [{'source': 'LOCAL_INTERNET_RADIO', 'ready': True}])

    def select_content(ip, item, **kw):
        calls.append(('select', item['location']))
        state.update(status='Playing', source_type='LOCAL_INTERNET_RADIO',
                     content_identity={k: item[k] for k in ('source', 'type', 'location')})
        return True

    monkeypatch.setattr(playback.control, 'select_content', select_content)
    schedule = {
        'name': 'Native Radio', 'speaker_id': 'ABC', 'station_id': 'b' * 32,
        'days': ['monday'], 'on_time': '08:00', 'off_time': '08:05',
        'volume': 3, 'fade_in_duration': 3.0, 'fade_out_duration': 3.0, 'paused': False,
    }
    outcome = jobs.queue_on('Room', schedule)
    assert outcome is not None
    jobs._capture_end('Room', schedule, outcome, 1000.0)
    run_all()
    assert playback.last('Room')['state'] == 'playing'
    assert volume[0] == 3

    end_time = jobs._scheduled_ends[outcome['operation_id']]['end']
    clock[0] = end_time
    jobs._reconcile_ends(end_time)
    run_all()
    assert playback.last('Room')['state'] == 'completed'
    assert playback.last('Room')['fade_state'] == 'completed'
    assert playback.last('Room')['shutdown_state'] == 'completed'
    assert state['status'] == 'Standby'


def test_scheduled_relay_radio_full_lifecycle_with_disconnect_on_stop(monkeypatch):
    from tests.test_radio_relay import Socket
    now = [1000.0]
    for mod in (playback, relay_playback, direct_radio, jobs):
        monkeypatch.setattr(mod.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda name, *a: {
        'ip': '192.0.2.10', 'device_id': 'ABC', 'name': name})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda ip, **kw: 'ABC')
    monkeypatch.setattr(favorites, 'capabilities', lambda ip: set())
    monkeypatch.setenv('WISP_BASE_URL', 'http://192.0.2.5:9001')
    monkeypatch.setattr(favorites, 'station', lambda *a, **k: {'url': 'https://radio.example/live.mp3'})
    monkeypatch.setattr(direct_radio, '_capabilities', lambda op: None)

    class Upstream:
        content_type = 'audio/mpeg'
        def read_chunk(self):
            return b'MP3'
        def close(self):
            pass

    monkeypatch.setattr(radio_upstream, 'open_station_stream', lambda url: Upstream())
    room = {'source': 'STANDBY', 'bose': '', 'volume': 5, 'target': 5,
            'muted': 'false', 'uri': '', 'state': 'STOPPED', 'status': 'OK', 'group': False}
    calls = []
    consumers = []

    def get_xml(ip, path, root, **kw):
        import xml.etree.ElementTree as ET
        e = ET.Element(root, deviceID='ABC')
        if path == 'volume':
            for k, v in (('actualvolume', room['volume']), ('targetvolume', room['target']), ('muteenabled', room['muted'])):
                ET.SubElement(e, k).text = str(v)
        elif path == 'now_playing':
            e.set('source', room['source'])
            ET.SubElement(e, 'playStatus').text = room['bose']
        return e

    monkeypatch.setattr(direct_radio.status, '_get_xml', get_xml)

    def soap(ip, action, timeout, **args):
        import xml.etree.ElementTree as ET
        e = ET.Element('response')
        if action == 'SetAVTransportURI':
            calls.append(('SetAVTransportURI', args['CurrentURI']))
            room.update(uri=args['CurrentURI'], source='UPNP', bose='PLAY_STATE',
                        state='PLAYING', volume=10, target=10)
            token = args['CurrentURI'].split('/')[-2]
            iterator, cleanup = radio_relay.consumer(token, ip, Socket())
            assert next(iterator) == b''
            consumers.append((iterator, cleanup))
        elif action == 'GetPositionInfo':
            ET.SubElement(e, 'TrackURI').text = room['uri']
        elif action == 'GetTransportInfo':
            ET.SubElement(e, 'CurrentTransportState').text = room['state']
            ET.SubElement(e, 'CurrentTransportStatus').text = room['status']
        elif action == 'Stop':
            calls.append(('Stop',))
            room.update(source='INVALID_SOURCE', bose='', state='PAUSED_PLAYBACK',
                        uri='http://different-dummy.example/no-audio.mp3')
            consumers[-1][1]('radio_client_disconnected')
        return e

    monkeypatch.setattr(direct_radio, '_soap', soap)
    monkeypatch.setattr(direct_radio.control, 'set_volume', lambda ip, v, **kw: calls.append(('volume', v)) or room.update(volume=v, target=v) or True)
    monkeypatch.setattr(playback.control, 'power_action', lambda ip, **kw: calls.append(('power',)) or room.update(source='STANDBY', bose='', state='STOPPED') or True)
    monkeypatch.setattr(playback, 'wait', lambda op, delay: now.__setitem__(0, now[0] + delay) or playback.current(op))

    queued = []
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', object())
    monkeypatch.setattr(jobs, 'submit_background_task', lambda fn, *args: queued.append((fn, args)) or True)
    schedule = {
        'name': 'Relay Radio', 'speaker_id': 'ABC', 'station_id': 'b' * 32,
        'days': ['monday'], 'on_time': '08:00', 'off_time': '08:05',
        'volume': 2, 'fade_in_duration': 2.0, 'fade_out_duration': 2.0, 'paused': False,
    }
    try:
        outcome = jobs.queue_on('Room', schedule)
        assert outcome is not None
        jobs._capture_end('Room', schedule, outcome, 1000.0)
        while queued:
            fn, args = queued.pop(0)
            fn(*args)
        assert playback.last('Room')['state'] == 'playing'
        assert room['volume'] == 2

        end_time = jobs._scheduled_ends[outcome['operation_id']]['end']
        now[0] = end_time
        jobs._reconcile_ends(end_time)
        while queued:
            fn, args = queued.pop(0)
            fn(*args)
        final = playback.last('Room')
        assert final['state'] == 'completed'
        assert final['reason'] == 'speaker_reported_standby'
        assert final['fade_state'] == 'completed'
        assert final['shutdown_state'] == 'completed'
        assert room['source'] == 'STANDBY'
        assert ('Stop',) in calls and ('power',) in calls
    finally:
        for _, cleanup in consumers:
            cleanup()


@pytest.mark.parametrize('during_write', [False, True])
def test_off_preempts_in_progress_fade_up_without_increasing_volume(monkeypatch, during_write):
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: {
        'name': 'Room', 'ip': 'fake', 'device_id': 'ABC'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda *a, **k: 'ABC')
    identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'folder:1'}
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(identity))
    state = {'status': 'Standby', 'source_type': 'STANDBY', 'device_id': 'ABC', 'content_identity': None}
    volume = [10]
    writes = []
    reached_step_two = threading.Event()
    allow_step_two_confirm = threading.Event()

    monkeypatch.setattr(playback.status, 'get_now_playing', lambda *a, **k: {
        **state, 'observed_at': real_time.time()})

    def get_volume(*a, **k):
        if during_write and reached_step_two.is_set() and not allow_step_two_confirm.is_set():
            allow_step_two_confirm.wait(timeout=2.0)
        return volume[0]

    def set_volume(ip, value, **kw):
        writes.append(('volume', value))
        volume[0] = value
        if during_write and value == 2:
            reached_step_two.set()
        return True

    def play_preset(ip, preset_num=1, **kw):
        writes.append(('preset', preset_num))
        state.update(status='Playing', source_type='STORED_MUSIC', content_identity=dict(identity))
        return True

    def power_action(ip, **kw):
        writes.append(('power', 1))
        state.update(status='Standby', source_type='STANDBY', content_identity=None)
        return True

    monkeypatch.setattr(playback.status, 'get_volume', get_volume)
    monkeypatch.setattr(playback.control, 'set_volume', set_volume)
    monkeypatch.setattr(playback.control, 'play_preset', play_preset)
    monkeypatch.setattr(playback.control, 'power_action', power_action)

    # Real background executor to test genuine thread preemption during fade-up.
    pool = ThreadPoolExecutor(max_workers=2)
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', pool)
    schedule = {
        'name': 'Morning', 'days': ['monday'], 'on_time': '07:00', 'off_time': '07:01',
        'preset': 1, 'source': None, 'volume': 8, 'fade_in_duration': 1.6, 'fade_out_duration': 0.1, 'paused': False,
    }
    try:
        outcome = jobs.queue_on('Room', schedule)
        assert outcome is not None
        jobs._capture_end('Room', schedule, outcome, 1000.0)
        if during_write:
            assert reached_step_two.wait(timeout=3.0)
        else:
            deadline = real_time.monotonic() + 3.0
            while real_time.monotonic() < deadline:
                if ('volume', 2) in writes:
                    break
                real_time.sleep(0.01)
            assert ('volume', 2) in writes
        off_op = []

        def trigger_off():
            off_op.append(playback.begin_schedule_off('Room', outcome['operation_id'], schedule))

        t = threading.Thread(target=trigger_off)
        t.start()
        if during_write:
            real_time.sleep(0.05)
            allow_step_two_confirm.set()
        t.join(timeout=5.0)
        assert off_op and off_op[0] is not None
        playback.run_off(off_op[0], fade_out_duration=0.1)
        assert playback.last('Room')['state'] == 'completed'
        assert state['status'] == 'Standby'
        vol_values = [val for kind, val in writes if kind == 'volume']
        assert max(vol_values) <= 3
        assert vol_values[-1] == 0
        assert writes[-1] == ('power', 1)
    finally:
        allow_step_two_confirm.set()
        pool.shutdown(wait=True)


def test_fade_in_coalesces_obsolete_steps_under_lag(lifecycle, monkeypatch):
    clock, state, volume, calls, run_all = lifecycle
    identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'folder:1'}
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(identity))
    monkeypatch.setattr(playback.control, 'play_preset', lambda ip, n=1, **kw: state.update(
        status='Playing', source_type='STORED_MUSIC', content_identity=dict(identity)) or True)
    monkeypatch.setattr(playback, 'wait', lambda op, delay: clock.__setitem__(0, clock[0] + max(delay, 3.0)) or playback.current(op))
    schedule = {
        'name': 'Morning', 'days': ['monday'], 'on_time': '07:00', 'off_time': '07:10',
        'preset': 1, 'source': None, 'volume': 10, 'fade_in_duration': 10.0, 'fade_out_duration': 5.0, 'paused': False,
    }
    jobs.queue_on('Room', schedule)
    run_all()
    fade_writes = [v for kind, v in calls if kind == 'volume'][1:]
    assert len(fade_writes) < 10
    assert fade_writes == sorted(fade_writes)
    assert fade_writes[-1] == 10


def test_already_standby_at_scheduled_off_completes_without_power_toggle(lifecycle, monkeypatch):
    clock, state, volume, calls, run_all = lifecycle
    identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'folder:1'}
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(identity))
    monkeypatch.setattr(playback.control, 'play_preset', lambda ip, n=1, **kw: state.update(
        status='Playing', source_type='STORED_MUSIC', content_identity=dict(identity)) or True)
    schedule = {
        'name': 'Morning', 'days': ['monday'], 'on_time': '07:00', 'off_time': '07:10',
        'preset': 1, 'source': None, 'volume': 3, 'fade_in_duration': 0.0, 'fade_out_duration': 5.0, 'paused': False,
    }
    outcome = jobs.queue_on('Room', schedule)
    assert outcome is not None
    jobs._capture_end('Room', schedule, outcome, 1000.0)
    run_all()
    state.update(status='Standby', source_type='STANDBY', content_identity=None)
    before = list(calls)
    end_time = jobs._scheduled_ends[outcome['operation_id']]['end']
    clock[0] = end_time
    jobs._reconcile_ends(end_time)
    run_all()
    assert calls == before
    final = playback.last('Room')
    assert final['state'] == 'completed'
    assert final['reason'] == 'already_standby'
    assert final['fade_state'] == 'skipped'
    assert final['shutdown_state'] == 'completed'


def test_next_loop_wait_wakes_promptly_for_pending_end(monkeypatch):
    with jobs._end_lock:
        jobs._scheduled_ends.clear()
        jobs._scheduled_ends['a'] = {'end': 103.5, 'state': 'pending'}
        jobs._scheduled_ends['b'] = {'end': 101.0, 'state': 'dispatching'}
    assert jobs._next_loop_wait(100.0) == pytest.approx(3.5)
    assert jobs._next_loop_wait(90.0) == float(jobs.SCHEDULER_LOOP_INTERVAL_SECONDS)
    assert jobs._next_loop_wait(103.49) == pytest.approx(0.1)


def test_folder_preset_schedule_allows_track_advancement_before_shutdown(lifecycle, monkeypatch):
    from app.core import library
    clock, state, volume, calls, run_all = lifecycle
    folder_identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'folder:1', 'type': 'dir'}
    child_identity = {'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:42', 'type': 'track'}
    monkeypatch.setattr(playback.status, 'get_preset_identity', lambda *a, **k: dict(folder_identity))
    monkeypatch.setattr(playback.control, 'play_preset', lambda ip, n=1, **kw: state.update(
        status='Playing', source_type='STORED_MUSIC', content_identity=dict(folder_identity)) or True)
    monkeypatch.setattr(library, 'navigate', lambda ip, src, container, start: {
        'items': [{'source': 'STORED_MUSIC', 'sourceAccount': 'nas/0', 'location': 'track:42'}],
        'next_start': None,
    })

    schedule = {
        'name': 'Morning', 'days': ['monday'], 'on_time': '07:00', 'off_time': '07:30',
        'preset': 1, 'source': None, 'volume': 4, 'fade_in_duration': 0.0, 'fade_out_duration': 0.0, 'paused': False,
    }
    outcome = jobs.queue_on('Room', schedule)
    assert outcome is not None
    jobs._capture_end('Room', schedule, outcome, 1000.0)
    run_all()
    assert playback.last('Room')['state'] == 'playing'

    # Speaker advances to a child track inside the scheduled folder before off_time.
    state['content_identity'] = dict(child_identity)
    end_time = jobs._scheduled_ends[outcome['operation_id']]['end']
    clock[0] = end_time
    jobs._reconcile_ends(end_time)
    run_all()
    final = playback.last('Room')
    assert final['state'] == 'completed'
    assert final['shutdown_state'] == 'completed'
    assert ('power', 1) in calls
