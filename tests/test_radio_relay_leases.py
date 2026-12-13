import threading

import pytest

from app.core import radio_relay as relay, radio_upstream

BASE = 'http://192.0.2.10:9001'
URL = 'https://radio.example/live.mp3'


class Upstream:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class Downstream:
    def settimeout(self, value):
        pass

    def shutdown(self, how):
        pass

    def close(self):
        pass


@pytest.fixture
def session(monkeypatch):
    relay.reset()
    monkeypatch.setattr(radio_upstream, 'open_station_stream', lambda url: Upstream())
    yield relay.prepare('ABC', '192.0.2.1', 'first', 'station', None, URL, BASE)
    relay.reset()


def test_transfer_reports_success_and_moves_the_lease(session):
    assert relay.transfer(session, 'second') is True
    assert relay.active(session, 'second')
    relay.close(session)
    assert relay.transfer(session, 'third') is False


def test_failed_upstream_cleanup_still_revokes_the_speaker_connection(session):
    downstream = Downstream()
    closed = []
    downstream.close = lambda: closed.append(True)
    stream, _ = relay.consumer(session['token'], '192.0.2.1', downstream)
    assert next(stream) == b''

    def fail():
        raise RuntimeError('transport cleanup failed')

    session['upstream'].close = fail
    relay.close(session)
    assert closed == [True]


def test_audio_gate_stays_shut_until_the_speaker_connects(session):
    assert relay.release(session, 'first') is False
    assert not session['gate'].is_set()
    stream, cleanup = relay.consumer(session['token'], '192.0.2.1', Downstream())
    assert next(stream) == b''
    assert relay.release(session, 'second') is False
    assert relay.release(session, 'first') is True
    cleanup()


def test_consumer_is_refused_without_waiting_when_every_slot_is_taken(session, monkeypatch):
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(relay, '_consumers', slots)
    errors = []

    def attempt():
        try:
            relay.consumer(session['token'], '192.0.2.1', Downstream())
        except relay.RelayError as error:
            errors.append(str(error))

    thread = threading.Thread(target=attempt, daemon=True)
    thread.start()
    thread.join(2)
    waited = thread.is_alive()
    if waited:
        slots.release()
        thread.join()
    assert not waited
    assert errors == ['Radio stream is unavailable.']
