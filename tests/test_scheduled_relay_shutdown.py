"""Scheduled relay shutdown uses a single guarded power command."""
import pytest

from app.core import playback, radio_relay as relay, relay_playback
from tests.test_direct_radio import device as device  # noqa: F401
from tests.test_radio_relay import radio as radio, scheduled_off, start  # noqa: F401


def test_scheduled_relay_shutdown_verifies_standby(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    op = scheduled_off(original)
    calls = []
    monkeypatch.setattr(playback.control, 'power_action',
                        lambda ip, **kw: calls.append(ip) or True)
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda ip, **kw: {
        'device_id': ip, 'status': 'Standby', 'source_type': 'STANDBY', 'observed_at': 100.0})
    relay_playback.run_off(op, session, 0, power_off=True)
    assert calls == ['A']
    assert op['outcome']['state'] == 'completed'
    assert op['outcome']['reason'] == 'speaker_reported_standby'


def test_scheduled_relay_keeps_exact_lease_so_replacement_before_power_prevents_toggle(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    op = scheduled_off(original)
    calls = []
    monkeypatch.setattr(playback.control, 'power_action',
                        lambda ip, **kw: calls.append(ip) or True)
    original = relay_playback.direct_radio._snapshot
    count = [0]

    def snapshot(operation):
        value = original(operation)
        if value['source'] == 'INVALID_SOURCE':
            count[0] += 1
            if count[0] == 2:
                value['source'] = 'STORED_MUSIC'
        return value

    monkeypatch.setattr(relay_playback.direct_radio, '_snapshot', snapshot)
    relay_playback.run_off(op, session, 0, power_off=True)
    assert calls == []
    assert op['outcome']['state'] == 'unknown'


def test_scheduled_relay_unknown_standby_never_retries_power(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    op = scheduled_off(original)
    calls = []
    monkeypatch.setattr(playback.control, 'power_action',
                        lambda ip, **kw: calls.append(ip) or True)
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda ip, **kw: {
        'device_id': ip, 'status': 'Unknown', 'source_type': 'UNKNOWN', 'observed_at': 100.0})
    relay_playback.run_off(op, session, 0, power_off=True)
    assert calls == ['A']
    assert op['outcome']['state'] == 'unknown'
    assert op['outcome']['reason'] == 'standby_not_verified'


def test_scheduled_marker_routes_generic_off_to_power_phase(device, radio, monkeypatch):
    original = start()
    op = scheduled_off(original)
    calls = []
    monkeypatch.setattr(playback.control, 'power_action',
                        lambda ip, **kw: calls.append(ip) or True)
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda ip, **kw: {
        'device_id': ip, 'status': 'Standby', 'source_type': 'STANDBY', 'observed_at': 100.0})
    playback.run_off(op, 0)
    assert calls == ['A']
    assert op['outcome']['reason'] == 'speaker_reported_standby'


def test_scheduled_relay_shutdown_survives_immediate_stream_disconnect_on_stop(device, radio, monkeypatch):
    op = start()
    op['outcome']['automatic_schedule'] = True
    playback.confirm_schedule_owner(op)
    original_soap = relay_playback.direct_radio._soap

    def soap(ip, action, timeout, **kwargs):
        result = original_soap(ip, action, timeout, **kwargs)
        if action == 'Stop':
            radio[1][-1][1]('radio_client_disconnected')
            assert relay.for_device('A') is None
        return result

    monkeypatch.setattr(relay_playback.direct_radio, '_soap', soap)
    calls = []

    def power(ip, **kw):
        calls.append(ip)
        device[0](ip).update(source='STANDBY', bose='', state='STOPPED')
        return True

    monkeypatch.setattr(playback.control, 'power_action', power)
    off = playback.begin_schedule_off('A', op['outcome']['operation_id'], {'name': 'Morning', 'speaker_id': 'A'})
    assert off is not None
    playback.run_off(off, 0)
    assert calls == ['A']
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['reason'] == 'speaker_reported_standby'
    assert off['outcome']['shutdown_state'] == 'completed'
    assert radio[0][0].closed


def test_scheduled_relay_post_stop_waits_for_delayed_inactive_transition(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    original_soap = relay_playback.direct_radio._soap
    stopped_written = [False]

    def soap(ip, action, timeout, **kwargs):
        if action == 'Stop':
            device[1].append((ip, action))
            stopped_written[0] = True
            return relay_playback.direct_radio.ET.Element('StopResponse')
        return original_soap(ip, action, timeout, **kwargs)

    monkeypatch.setattr(relay_playback.direct_radio, '_soap', soap)
    original_snapshot = relay_playback.direct_radio._snapshot
    post_stop_reads = [0]

    def snapshot(operation, **kwargs):
        if stopped_written[0]:
            post_stop_reads[0] += 1
            if post_stop_reads[0] >= 2:
                device[0]('A').update(
                    source='INVALID_SOURCE', bose='', state='PAUSED_PLAYBACK',
                    uri='http://different-dummy.example/no-audio.mp3',
                )
        return original_snapshot(operation, **kwargs)

    monkeypatch.setattr(relay_playback.direct_radio, '_snapshot', snapshot)
    calls = []

    def power(ip, **kw):
        calls.append(ip)
        device[0](ip).update(source='STANDBY', bose='', state='STOPPED')
        return True

    monkeypatch.setattr(playback.control, 'power_action', power)
    off = scheduled_off(original)
    assert off is not None
    relay_playback.run_off(off, session, 0, power_off=True)
    assert calls == ['A']
    assert post_stop_reads[0] >= 2
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['reason'] == 'speaker_reported_standby'


def test_scheduled_relay_post_stop_already_standby_skips_power_toggle(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    original_soap = relay_playback.direct_radio._soap

    def soap(ip, action, timeout, **kwargs):
        result = original_soap(ip, action, timeout, **kwargs)
        if action == 'Stop':
            device[0](ip).update(source='STANDBY', bose='', state='STOPPED')
        return result

    monkeypatch.setattr(relay_playback.direct_radio, '_soap', soap)
    monkeypatch.setattr(playback.control, 'power_action', lambda *a, **kw: pytest.fail('must not toggle standby'))
    off = scheduled_off(original)
    assert off is not None
    relay_playback.run_off(off, session, 0, power_off=True)
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['reason'] == 'speaker_reported_standby'
    assert off['outcome']['shutdown_state'] == 'completed'


def test_relay_fade_in_volume_timeout_retains_lease_and_allows_scheduled_shutdown(device, radio, monkeypatch):
    op = playback.begin('A', 'Morning', 'A', allow_radio_idle=True)
    op['outcome']['automatic_schedule'] = True
    monkeypatch.setattr(op['changed'], 'wait', lambda delay: device[2].__setitem__(0, device[2][0] + delay))
    original_set_volume = relay_playback.control.set_volume

    def set_volume(ip, value, **kwargs):
        if value == 1:
            device[1].append((ip, 'volume', value))
            return True
        return original_set_volume(ip, value, **kwargs)

    monkeypatch.setattr(relay_playback.control, 'set_volume', set_volume)
    playback.run_on(op, None, 3, fade_in_duration=3, station_id='station')
    assert op['outcome']['state'] == 'unknown'
    assert op['outcome']['reason'] == 'volume_not_confirmed'
    assert op['pending_volume'] == 1
    assert relay.for_device('A') is not None
    assert not radio[0][0].closed

    device[0]('A').update(volume=1, target=1)
    monkeypatch.setattr(relay_playback.control, 'set_volume', original_set_volume)
    calls = []

    def power(ip, **kw):
        calls.append(ip)
        device[0](ip).update(source='STANDBY', bose='', state='STOPPED')
        return True

    monkeypatch.setattr(playback.control, 'power_action', power)
    off = playback.begin_schedule_off('A', op['outcome']['operation_id'], {'name': 'Morning', 'speaker_id': 'A'})
    assert off is not None
    playback.run_off(off, fade_out_duration=2)
    assert calls == ['A']
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['fade_state'] == 'completed'
    assert off['outcome']['shutdown_state'] == 'completed'


def test_scheduled_off_cancels_active_relay_recovery(device, radio, monkeypatch):
    from app.scheduler import jobs
    op = start()
    op['outcome']['automatic_schedule'] = True
    playback.confirm_schedule_owner(op)
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', object())
    monkeypatch.setattr(jobs, 'submit_background_task', lambda *a: True)
    relay.close(relay.for_device('A'), 'radio_client_disconnected')
    assert playback.last('A')['state'] == 'recovery_pending'
    before = list(device[1])
    off = playback.begin_schedule_off('A', op['outcome']['operation_id'], {'name': 'Morning', 'speaker_id': 'A'})
    assert off is not None and off['mode'] == 'recovery_cancel'
    playback.run_off(off, 10)
    assert device[1] == before
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['reason'] == 'radio_recovery_canceled_no_speaker_command'


def test_positive_relay_fade_out_coalesces_under_lag_and_powers_off(device, radio, monkeypatch):
    original = start(volume=10)
    session = relay.for_device('A')
    monkeypatch.setattr(playback, 'wait', lambda operation, delay: device[2].__setitem__(0, device[2][0] + 15.0) or playback.current(operation))
    calls = []

    def power(ip, **kw):
        calls.append(ip)
        device[0](ip).update(source='STANDBY', bose='', state='STOPPED')
        return True

    monkeypatch.setattr(playback.control, 'power_action', power)
    off = scheduled_off(original)
    assert off is not None
    before_writes = len(device[1])
    relay_playback.run_off(off, session, 60, power_off=True)
    fade_writes = [c for c in device[1][before_writes:] if c[1] == 'volume']
    assert len(fade_writes) < 10
    assert [c[2] for c in fade_writes] == sorted([c[2] for c in fade_writes], reverse=True)
    assert fade_writes[-1] == ('A', 'volume', 0)
    assert device[1][-1] == ('A', 'Stop')
    assert calls == ['A']
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['fade_state'] == 'completed'
    assert off['outcome']['shutdown_state'] == 'completed'


def test_scheduled_relay_post_stop_unknown_inactive_variant_powers_off(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    original_soap = relay_playback.direct_radio._soap
    calls = []

    def soap(ip, action, timeout, **kwargs):
        result = original_soap(ip, action, timeout, **kwargs)
        if action == 'Stop':
            device[0](ip).update(source='INVALID_SOURCE', bose='UNKNOWN', state='STOPPED', uri='')
        return result

    def power(ip, **kw):
        calls.append(ip)
        device[0](ip).update(source='STANDBY', bose='', state='STOPPED')
        return True

    monkeypatch.setattr(relay_playback.direct_radio, '_soap', soap)
    monkeypatch.setattr(playback.control, 'power_action', power)
    off = scheduled_off(original)
    assert off is not None
    relay_playback.run_off(off, session, 0, power_off=True)
    assert calls == ['A']
    assert off['outcome']['state'] == 'completed'
    assert off['outcome']['shutdown_state'] == 'completed'


def test_relay_recovery_tolerates_delayed_volume_convergence(device, radio, monkeypatch):
    from app.scheduler import jobs
    op = start(volume=2)
    op['outcome']['automatic_schedule'] = True
    playback.confirm_schedule_owner(op)
    monkeypatch.setattr(jobs, 'BACKGROUND_WORKER_POOL', object())
    monkeypatch.setattr(jobs, 'submit_background_task', lambda *a: True)
    relay.close(relay.for_device('A'), 'radio_client_disconnected')
    generation = op['recovery']['generation']

    reads = {'count': 0}
    original_set_volume = relay_playback.control.set_volume

    def lagged_set_volume(ip, value, **kwargs):
        if value == 2:
            device[1].append((ip, 'volume', value))
            device[0](ip).update(volume=1, target=2)
            return True
        return original_set_volume(ip, value, **kwargs)

    original_snapshot = relay_playback.direct_radio._snapshot

    def lagged_snapshot(operation, *, allow_unstable_volume=False):
        snap = original_snapshot(operation, allow_unstable_volume=allow_unstable_volume)
        if allow_unstable_volume and snap['volume'] == 1 and snap['target_volume'] == 2:
            reads['count'] += 1
            if reads['count'] >= 2:
                device[0]('A').update(volume=2, target=2)
                snap['volume'] = 2
        return snap

    monkeypatch.setattr(relay_playback.control, 'set_volume', lagged_set_volume)
    monkeypatch.setattr(relay_playback.direct_radio, '_snapshot', lagged_snapshot)
    monkeypatch.setattr(op['changed'], 'wait', lambda delay: device[2].__setitem__(0, device[2][0] + delay))

    relay_playback.run_recovery(op, generation)
    assert op['outcome']['state'] == 'playing'
    assert op['outcome']['recovery_state'] == 'recovered'
    assert reads['count'] >= 2


def test_start_whose_lease_was_taken_over_never_selects_its_stream(device, radio, monkeypatch):
    original = relay.prepare

    def taken_over(*args):
        session = original(*args)
        relay.transfer(session, 'another-operation')
        return session

    monkeypatch.setattr(relay, 'prepare', taken_over)
    op = start()
    assert op['outcome']['reason'] == 'radio_session_no_longer_owned'
    assert device[1] == []


def test_new_lease_on_the_speaker_after_stop_prevents_power_toggle(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    op = scheduled_off(original)
    original_soap = relay_playback.direct_radio._soap

    def soap(ip, action, timeout, **kwargs):
        result = original_soap(ip, action, timeout, **kwargs)
        if action == 'Stop':
            relay.close(session)
            relay.prepare('A', 'A', 'newcomer', 'station', None, session['saved_url'],
                          'http://192.0.2.10:9001')
        return result

    monkeypatch.setattr(relay_playback.direct_radio, '_soap', soap)
    relay_playback.run_off(op, session, 0, power_off=True)
    assert op['outcome']['reason'] == 'radio_session_no_longer_owned'
    assert ('A', 'power') not in device[1]
    assert relay.for_device('A')['owner'] == 'newcomer'


def standby(ip, observed_at=100.0):
    return {'device_id': ip, 'status': 'Standby', 'source_type': 'STANDBY', 'observed_at': observed_at}


def test_standby_reported_on_a_later_read_after_power_completes_shutdown(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    op = scheduled_off(original)
    reads = []

    def now_playing(ip, **kwargs):
        reads.append(ip)
        return standby(ip) if len(reads) > 2 else {'device_id': ip, 'status': 'Unknown'}

    monkeypatch.setattr(playback.control, 'power_action', lambda ip, **kw: True)
    monkeypatch.setattr(playback.status, 'get_now_playing', now_playing)
    relay_playback.run_off(op, session, 0, power_off=True)
    assert op['outcome']['reason'] == 'speaker_reported_standby'
    assert len(reads) == 3


def test_standby_polling_after_power_never_waits_past_its_deadline(device, radio, monkeypatch):
    original = start()
    session = relay.for_device('A')
    op = scheduled_off(original)
    overshoot = []
    wait = playback.wait

    def now_playing(ip, **kwargs):
        device[2][0] += 0.1
        return {'device_id': ip, 'status': 'Unknown'}

    def bounded_wait(operation, delay):
        overshoot.append(delay - (operation['deadline'] - device[2][0]))
        return wait(operation, delay)

    monkeypatch.setattr(playback.control, 'power_action', lambda ip, **kw: True)
    monkeypatch.setattr(playback.status, 'get_now_playing', now_playing)
    monkeypatch.setattr(playback, 'wait', bounded_wait)
    relay_playback.run_off(op, session, 0, power_off=True)
    assert op['outcome']['reason'] == 'standby_not_verified'
    assert overshoot and max(overshoot) <= 1e-9
