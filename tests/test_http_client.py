import pytest
from requests.exceptions import Timeout

from app.core import http_client


class Response:
    status_code = 200

    def __init__(self, clock, ticks):
        self.clock = clock
        self.ticks = ticks
        self.read = 0

    def iter_content(self, chunk_size):
        for tick in self.ticks:
            self.clock[0] += tick
            self.read += 1
            yield b'x'


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(http_client.time, 'monotonic', lambda: now[0])
    return now


def test_body_without_a_deadline_is_read_completely(clock):
    assert http_client.read_response_body(Response(clock, [50, 50])) == b'xx'


def test_expired_deadline_refuses_before_reading(clock):
    response = Response(clock, [0])
    with pytest.raises(Timeout):
        http_client.read_response_body(response, deadline=100)
    assert response.read == 0


def test_slow_trickle_cannot_defer_the_deadline_past_the_next_byte(clock):
    response = Response(clock, [0, 5, 0])
    with pytest.raises(Timeout):
        http_client.read_response_body(response, deadline=105)
    assert response.read == 2


def test_body_that_ends_after_the_deadline_is_refused(clock):
    class SlowEnd(Response):
        def iter_content(self, chunk_size):
            yield b'x'
            self.clock[0] += 5

    with pytest.raises(Timeout):
        http_client.read_response_body(SlowEnd(clock, []), deadline=105)


@pytest.mark.parametrize('body', ['<!DOCTYPE status><status/>', '<status><!-- <!ENTITY --></status>'])
def test_either_xml_declaration_is_rejected(body):
    with pytest.raises(ValueError, match='XML declaration'):
        http_client.parse_speaker_xml(body, 'status')
