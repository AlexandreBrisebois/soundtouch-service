"""Delayed volume and Standby readback, with fake transport and clock."""
import pytest

from app.core import direct_radio, playback, radio_relay, relay_playback
from tests.test_radio_relay import device as device, radio as radio, start  # noqa: F401


def test_relay_accepts_old_target_then_converges(device, radio, monkeypatch):
    op = start()
    session = radio_relay.for_device('A')
    room = device[0]('A')
    original = relay_playback.direct_radio._snapshot
    snapshots = iter([(5, 5), (5, 0), (2, 0), (0, 0)])
    writing = [False]
    def set_volume(ip, target, **kwargs):
        device[1].append((ip, 'volume', target))
        writing[0] = True
        return True
    def snapshot(op, **kwargs):
        if writing[0]:
            room['volume'], room['target'] = next(snapshots, (0, 0))
        return original(op, **kwargs)
    monkeypatch.setattr(relay_playback.control, 'set_volume', set_volume)
    monkeypatch.setattr(relay_playback.direct_radio, '_snapshot', snapshot)
    monkeypatch.setattr(op['changed'], 'wait', lambda delay: device[2].__setitem__(0, device[2][0] + delay))
    relay_playback._volume(op, session, 5, 0)
    assert device[1].count(('A', 'volume', 0)) == 2  # initial quiet and this write
    assert room['volume'] == room['target'] == 0


def test_relay_rejects_target_regression_after_new_target_observed(device, radio, monkeypatch):
    start()
    op = playback.begin_radio_off('A', 'Morning', 'A', 'station')
    assert op is not None
    session = radio_relay.for_device('A')
    room = device[0]('A')
    original = relay_playback.direct_radio._snapshot
    snapshots = iter([(5, 5), (5, 0), (5, 5)])
    writing = [False]

    def set_volume(ip, target, **kwargs):
        device[1].append((ip, 'volume', target))
        writing[0] = True
        return True

    def snapshot(op, **kwargs):
        if writing[0]:
            room['volume'], room['target'] = next(snapshots, (5, 5))
        return original(op, **kwargs)

    monkeypatch.setattr(relay_playback.control, 'set_volume', set_volume)
    monkeypatch.setattr(relay_playback.direct_radio, '_snapshot', snapshot)
    monkeypatch.setattr(op['changed'], 'wait', lambda delay: device[2].__setitem__(0, device[2][0] + delay))
    with pytest.raises(direct_radio.TestError, match='direct_source_or_volume_changed'):
        relay_playback._volume(op, session, 5, 0)
    assert op['outcome']['state'] == 'unknown'
    assert op['pending_volume'] is None


def test_native_delayed_standby_readback_completes_with_single_power(monkeypatch):
    playback.reset()
    clock = [100.0]
    monkeypatch.setattr(playback.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: {
        'name': 'Room', 'ip': 'fake', 'device_id': 'ABC'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda *a, **k: 'ABC')
    monkeypatch.setattr(playback.status, 'get_volume', lambda *a, **k: 0)
    reads = iter([
        {'device_id': 'ABC', 'status': 'Playing', 'source_type': 'AUX', 'observed_at': 10.0},
        {'device_id': 'ABC', 'status': 'Playing', 'source_type': 'AUX', 'observed_at': 10.1},
        {'device_id': 'ABC', 'status': 'Stopped', 'source_type': 'AUX', 'observed_at': 10.2},
        {'device_id': 'ABC', 'status': 'Standby', 'source_type': 'STANDBY', 'observed_at': 10.3},
    ])
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda *a, **k: next(reads))
    power_calls = []
    monkeypatch.setattr(playback.control, 'power_action', lambda ip, **kw: power_calls.append(ip) or True)
    op = playback.begin('Room', 'Evening', 'ABC')
    op['outcome']['scheduled_shutdown'] = True
    monkeypatch.setattr(op['changed'], 'wait', lambda delay: clock.__setitem__(0, clock[0] + delay))
    playback.run_off(op, fade_out_duration=0)
    assert power_calls == ['fake']
    assert op['outcome']['state'] == 'completed'
    assert op['outcome']['reason'] == 'speaker_reported_standby'
    assert op['outcome']['shutdown_state'] == 'completed'


def test_native_standby_timeout_never_retries_power(monkeypatch):
    playback.reset()
    clock = [100.0]
    monkeypatch.setattr(playback.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(playback.discovery, 'resolve_device', lambda *a, **k: {
        'name': 'Room', 'ip': 'fake', 'device_id': 'ABC'})
    monkeypatch.setattr(playback.status, 'get_device_id', lambda *a, **k: 'ABC')
    monkeypatch.setattr(playback.status, 'get_volume', lambda *a, **k: 0)
    monkeypatch.setattr(playback.status, 'get_now_playing', lambda *a, **k: {
        'device_id': 'ABC', 'status': 'Playing', 'source_type': 'AUX', 'observed_at': 10.0})
    power_calls = []
    monkeypatch.setattr(playback.control, 'power_action', lambda ip, **kw: power_calls.append(ip) or True)
    op = playback.begin('Room', 'Evening', 'ABC')
    op['outcome']['scheduled_shutdown'] = True
    monkeypatch.setattr(op['changed'], 'wait', lambda delay: clock.__setitem__(0, clock[0] + delay))
    playback.run_off(op, fade_out_duration=0)
    assert power_calls == ['fake']
    assert op['outcome']['state'] == 'unknown'
    assert op['outcome']['reason'] == 'standby_not_verified'
    assert op['outcome']['shutdown_state'] == 'unknown'
