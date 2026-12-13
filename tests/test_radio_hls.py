import dataclasses
import selectors
import signal
import sys
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from app.core import radio_hls as hls
from app.core.radio_upstream import UpstreamError


def playlist(sequence=100, count=5, discontinuity=1):
    return ('#EXTM3U\n#EXT-X-VERSION:4\n#EXT-X-TARGETDURATION:7\n'
            f'#EXT-X-MEDIA-SEQUENCE:{sequence}\n'
            f'#EXT-X-DISCONTINUITY-SEQUENCE:{discontinuity}\n' + ''.join(
                f'#EXTINF:6.0,\nabc/00001/media_ao_{i}.aac\n'
                for i in range(sequence, sequence + count))).encode()


def test_playlist_live_tail():
    p = hls.parse_playlist(playlist(100, 600))
    assert p.sequence == 100 and len(p.urls) == 600
    assert p.urls[-3].endswith('697.aac')


@pytest.mark.parametrize('tag', ['#EXT-X-KEY:METHOD=AES-128,URI="http://localhost"',
    '#EXT-X-MAP:URI="a"', '#EXT-X-BYTERANGE:50', '#EXT-X-DISCONTINUITY',
    '#EXT-X-ENDLIST', '#EXT-X-STREAM-INF:BANDWIDTH=128000'])
def test_unsupported_tags(tag):
    with pytest.raises(UpstreamError):
        hls.parse_playlist(playlist() + tag.encode() + b'\n')


@pytest.mark.parametrize('url', ['http://rcavliveaudio.akamaized.net' + hls.ROOT + 'x',
    'https://localhost/x', 'https://rcavliveaudio.akamaized.net@127.0.0.1/a',
    hls.PLAYLIST + '?x=1', hls.PLAYLIST + '#x',
    hls.ORIGIN + hls.ROOT + 'adaptive_128/../../secret',
    hls.ORIGIN + hls.ROOT + 'adaptive_128/%2e%2e/1/media_ao_1.aac',
    'https://rcavliveaudio.akamaized.net:443' + hls.ROOT + 'adaptive_128/chunklist_ao.m3u8'])
def test_url_closed_allowlist(url):
    with pytest.raises(UpstreamError):
        hls.validate_url(url)


def test_duplicate_and_truncated_playlist():
    data = playlist()
    for bad in [data + b'#EXTINF:6,\n', data.replace(b'media_ao_101', b'media_ao_100'),
                b'x' * (hls.MAX_PLAYLIST + 1), data.replace(b'6.0', b'nan')]:
        with pytest.raises(UpstreamError):
            hls.parse_playlist(bad)


def test_disabled_and_wrong_station(monkeypatch):
    monkeypatch.setenv('WISP_ENABLE_HLS_RADIO', '0')
    with pytest.raises(UpstreamError):
        hls.open_ici_stream(hls.SAVED_URL)
    monkeypatch.setenv('WISP_ENABLE_HLS_RADIO', '1')
    with pytest.raises(UpstreamError):
        hls.open_ici_stream('https://example.com/custom.m3u8')


@pytest.fixture
def net(monkeypatch):
    replies, calls = [], []
    class Reply:
        status = 200
        headers = {}
        def __init__(self, data=b'abc', status=200, headers=None):
            self.data, self.status, self.headers = data, status, headers or {}
        def getheader(self, name):
            return self.headers.get(name)
        def read1(self, size):
            data, self.data = self.data[:size], self.data[size:]
            return data
        def close(self):
            pass
    class Connection:
        def __init__(self, *args):
            calls.append(args)
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return replies.pop(0)
        def finish(self):
            pass
    monkeypatch.setattr(hls, '_destination', lambda url, timeout:
        ('1.1.1.1', 'rcavliveaudio.akamaized.net', 'rcavliveaudio.akamaized.net',
         443, '/allowed', True))
    monkeypatch.setattr(hls, '_Connection', Connection)
    return replies, calls, Reply


def test_fetch_caps_redirects_and_cancel(net):
    replies, calls, Reply = net
    f = hls.Fetcher()
    replies.append(Reply(b'abcdef'))
    with pytest.raises(UpstreamError):
        f.fetch(hls.PLAYLIST, 4)
    replies.append(Reply(status=302, headers={'Location': 'https://127.0.0.1/private'}))
    with pytest.raises(UpstreamError):
        f.fetch(hls.PLAYLIST, 20)
    assert len(calls) == 2
    f.close()
    with pytest.raises(UpstreamError):
        f.fetch(hls.PLAYLIST, 20)
    assert len(calls) == 2


class DummyPipe:
    def close(self):
        pass


class DummyProcess:
    stdin = DummyPipe()


@pytest.mark.parametrize('second', [playlist(99), playlist(101, discontinuity=2),
    playlist(200), playlist().replace(b'media_ao_104', b'media_ao_999')])
def test_sequence_failures(second):
    calls = []
    class Fetch:
        def fetch(self, url, limit):
            if url == hls.PLAYLIST:
                calls.append('playlist')
                return playlist() if calls.count('playlist') == 1 else second
            return b'ID3test'
    stream = hls.ICIStream.__new__(hls.ICIStream)
    stream.fetcher, stream.process = Fetch(), DummyProcess()
    stream.closed = threading.Event()
    stream.error = None
    stream.worker_done = threading.Event()
    stream._write = lambda data: None
    stream.closed.wait = lambda timeout: len(calls) >= 2
    stream._feed()
    assert stream.error is not None


def test_no_segment_replay_and_tail_start():
    calls = []
    class Fetch:
        def fetch(self, url, limit):
            calls.append(url)
            if url == hls.PLAYLIST:
                return playlist()
            return b'ID3test'
    stream = hls.ICIStream.__new__(hls.ICIStream)
    stream.fetcher, stream.process = Fetch(), DummyProcess()
    stream.closed = threading.Event()
    stream.error = None
    stream.worker_done = threading.Event()
    stream._write = lambda data: None
    def wait(timeout):
        if calls.count(hls.PLAYLIST) == 2:
            return True
        return False
    stream.closed.wait = wait
    stream._feed()
    assert [u.rsplit('_', 1)[-1] for u in calls if u != hls.PLAYLIST] == [
        '102.aac', '103.aac', '104.aac']


MACOS_CHILD = ("import resource; limit = resource.setrlimit; "
    "resource.setrlimit = lambda kind, value: None if kind == resource.RLIMIT_AS "
    "else limit(kind, value); "
    "from app.core.radio_transcoder import main; main()")


def test_real_pipe_transcoder_two_synthetic_tone_sessions_cancel_isolation(monkeypatch):
    result = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
        'sine=frequency=440:duration=6', '-c:a', 'aac', '-f', 'adts', 'pipe:1'],
        capture_output=True, check=True, timeout=10)
    class Fetch:
        def __init__(self):
            self.closed = False
        def fetch(self, url, limit):
            if self.closed:
                raise UpstreamError('canceled')
            return playlist() if url == hls.PLAYLIST else result.stdout
        def close(self):
            self.closed = True
    monkeypatch.setenv('WISP_ENABLE_HLS_RADIO', '1')
    monkeypatch.setattr(hls, 'Fetcher', Fetch)
    if sys.platform == 'darwin':
        spawn = subprocess.Popen
        monkeypatch.setattr(hls.sys, 'platform', 'linux')
        monkeypatch.setattr(hls.subprocess, 'Popen', lambda args, **options: spawn(
            [args[0], '-c', MACOS_CHILD], **options))
    a = hls.open_ici_stream(hls.SAVED_URL)
    b = hls.open_ici_stream(hls.SAVED_URL)
    try:
        with pytest.raises(UpstreamError):
            hls.open_ici_stream(hls.SAVED_URL)
        assert a.read_chunk(4096).startswith(b'\xff')
        start = time.monotonic()
        a.close()
        a.close()
        assert time.monotonic() - start < 4
        assert a.process.poll() is not None
        assert b.read_chunk(4096)
        assert a.read_chunk() == b''
    finally:
        a.close()
        b.close()
    assert b.process.poll() is not None
    assert not a.worker.is_alive() and not b.worker.is_alive()


def test_close_interrupts_reader_waiting_for_audio(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr(hls, '_SLOTS', slots)
    def feed(stream):
        stream.closed.wait()
        stream.worker_done.set()
        stream._release_slot()
    monkeypatch.setattr(hls.ICIStream, '_feed', feed)
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True, bufsize=0)
    stream = hls.ICIStream(hls.Fetcher(), process)
    result = []
    reader = threading.Thread(target=lambda: result.append(stream.read_chunk()))
    reader.start()
    try:
        time.sleep(.05)
        stream.close()
        reader.join(timeout=2)
        assert not reader.is_alive() and result == [b'']
        assert process.poll() is not None
        assert slots.acquire(blocking=False)
    finally:
        stream.close()


def test_fetch_close_interrupts_active_connection(monkeypatch):
    entered, canceled = threading.Event(), threading.Event()
    class Connection:
        def __init__(self, *args):
            pass
        def request(self, *args, **kwargs):
            entered.set()
            assert canceled.wait(2)
            raise OSError('interrupted')
        def finish(self):
            canceled.set()
    monkeypatch.setattr(hls, '_Connection', Connection)
    monkeypatch.setattr(hls, '_destination', lambda *args:
        ('1.1.1.1', 'rcavliveaudio.akamaized.net', 'rcavliveaudio.akamaized.net',
         443, '/allowed', True))
    f = hls.Fetcher()
    errors = []
    def run():
        try:
            f.fetch(hls.PLAYLIST, 100)
        except UpstreamError as exc:
            errors.append(exc)
    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(1)
    f.close()
    worker.join(timeout=1)
    assert not worker.is_alive() and len(errors) == 1


def test_transcoder_has_only_pipe_protocol_and_child_resource_limits(monkeypatch):
    from app.core import radio_transcoder as transcoder
    limits, calls = [], []
    monkeypatch.setattr(transcoder.resource, 'setrlimit', lambda *args: limits.append(args))
    monkeypatch.setattr(transcoder.shutil, 'which', lambda name: '/usr/bin/ffmpeg')
    monkeypatch.setattr(transcoder.os, 'execv', lambda *args: calls.append(args))
    transcoder.main()
    command = calls[0][1]
    assert command[command.index('-protocol_whitelist') + 1] == 'pipe'
    assert command[command.index('-i') + 1] == 'pipe:0'
    assert command[-1] == 'pipe:1'
    assert not any('http' in arg for arg in command)
    assert (transcoder.resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2) in limits


def test_cleanup_exceptions_do_not_skip_reap_and_slots_need_both_barriers(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr(hls, '_SLOTS', slots)
    class BadClose:
        def close(self):
            raise OSError('close failed')
    class Worker:
        def join(self, timeout):
            pass
    class Process:
        pid = 42
        stdin = stdout = BadClose()
        count = 0
        def poll(self):
            return None
        def wait(self, timeout):
            self.count += 1
            if self.count == 1:
                raise subprocess.TimeoutExpired('ffmpeg', timeout)
            return 0
    signals = []
    monkeypatch.setattr(hls.os, 'killpg', lambda pid, sig: signals.append(sig))
    stream = hls.ICIStream.__new__(hls.ICIStream)
    stream.closed = threading.Event()
    stream.worker_done = threading.Event()
    stream.lock = threading.Lock()
    stream.cleanup_lock = threading.Lock()
    stream.process_reaped = stream.slot_released = False
    stream.fetcher, stream.process, stream.worker = BadClose(), Process(), Worker()
    stream.close()
    assert len(signals) == 2
    assert stream.process_reaped
    assert not slots.acquire(blocking=False)
    stream.worker_done.set()
    stream._release_slot()
    assert slots.acquire(blocking=False)
    stream.close()
    assert not slots.acquire(blocking=False)


def test_capacity_held_when_reap_unconfirmed(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr(hls, '_SLOTS', slots)
    monkeypatch.setattr(hls.os, 'killpg', lambda *args: None)
    class Worker:
        def join(self, timeout):
            pass
    class Process:
        pid = 42
        stdin = stdout = DummyPipe()
        def poll(self):
            return None
        def wait(self, timeout):
            raise subprocess.TimeoutExpired('ffmpeg', timeout)
    stream = hls.ICIStream.__new__(hls.ICIStream)
    stream.closed = threading.Event()
    stream.worker_done = threading.Event()
    stream.worker_done.set()
    stream.lock = threading.Lock()
    stream.cleanup_lock = threading.Lock()
    stream.process_reaped = stream.slot_released = False
    stream.fetcher, stream.process, stream.worker = hls.Fetcher(), Process(), Worker()
    stream.close()
    assert not slots.acquire(blocking=False)
    stream.process.wait = lambda timeout: 0
    stream.close()
    assert slots.acquire(blocking=False)


def test_spawn_failure_releases_capacity_even_fetch_close_throws(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(hls, '_SLOTS', slots)
    monkeypatch.setattr(hls, 'available', lambda: True)
    class Fetch:
        def close(self):
            raise OSError('cleanup failed')
    monkeypatch.setattr(hls, 'Fetcher', Fetch)
    def spawn(*args, **kwargs):
        raise OSError('spawn failed')
    monkeypatch.setattr(hls.subprocess, 'Popen', spawn)
    with pytest.raises(UpstreamError):
        hls.open_ici_stream(hls.SAVED_URL)
    assert slots.acquire(blocking=False)


@pytest.mark.parametrize('failure', ['setblocking', 'constructor'])
def test_pre_stream_failure_reaps_and_releases(monkeypatch, failure):
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(hls, '_SLOTS', slots)
    monkeypatch.setattr(hls, 'available', lambda: True)
    class Pipe:
        closed = False
        def fileno(self):
            return 99
        def close(self):
            self.closed = True
    class Process:
        stdin, stdout = Pipe(), Pipe()
        killed = waited = False
        def kill(self):
            self.killed = True
        def wait(self, timeout):
            self.waited = True
    process = Process()
    monkeypatch.setattr(hls.subprocess, 'Popen', lambda *args, **kwargs: process)
    def fail(*args, **kwargs):
        raise OSError('setup failure')
    monkeypatch.setattr(hls.os, 'set_blocking', fail if failure == 'setblocking'
                        else lambda *args: None)
    if failure == 'constructor':
        monkeypatch.setattr(hls, 'ICIStream', fail)
    with pytest.raises(UpstreamError):
        hls.open_ici_stream(hls.SAVED_URL)
    assert process.killed and process.waited and process.stdin.closed and process.stdout.closed
    assert slots.acquire(blocking=False)


@pytest.mark.parametrize('flag', [None, '1'])
def test_ici_available_automatically_with_requirements(monkeypatch, flag):
    if flag is None:
        monkeypatch.delenv('WISP_ENABLE_HLS_RADIO', raising=False)
    else:
        monkeypatch.setenv('WISP_ENABLE_HLS_RADIO', flag)
    monkeypatch.setattr(hls.sys, 'platform', 'linux')
    monkeypatch.setattr(hls.shutil, 'which', lambda _: '/usr/bin/ffmpeg')
    assert hls.available()
    assert hls.unavailable_reason() is None


@pytest.mark.parametrize(('platform', 'executable', 'flag', 'reason'), [
    ('darwin', '/usr/bin/ffmpeg', None, 'Linux container'),
    ('linux', None, None, 'requires FFmpeg'),
    ('linux', '/usr/bin/ffmpeg', '0', 'disabled by WISP_ENABLE_HLS_RADIO=0'),
])
def test_ici_missing_requirements_explain_remedy(monkeypatch, platform, executable, flag, reason):
    monkeypatch.delenv('WISP_ENABLE_HLS_RADIO', raising=False)
    if flag is not None:
        monkeypatch.setenv('WISP_ENABLE_HLS_RADIO', flag)
    monkeypatch.setattr(hls.sys, 'platform', platform)
    monkeypatch.setattr(hls.shutil, 'which', lambda _: executable)
    assert not hls.available()
    assert reason in hls.unavailable_reason()
    with pytest.raises(UpstreamError, match='converter unavailable'):
        hls.open_ici_stream(hls.SAVED_URL)


SEGMENT_URL = hls.ORIGIN + hls.ROOT + 'adaptive_128/abc/00001/media_ao_1.aac'


def raised(reason):
    return pytest.raises(UpstreamError, match=reason.replace('_', ' '))


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(hls, 'time', fake)
    return fake


def fake_selectors(monkeypatch, select):
    calls = []
    class Selector:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def register(self, stream, events):
            pass
        def select(self, timeout):
            calls.append(timeout)
            assert len(calls) < 100, 'selector loop did not end'
            return select()
    monkeypatch.setattr(hls, 'selectors', SimpleNamespace(DefaultSelector=Selector,
        EVENT_READ=selectors.EVENT_READ, EVENT_WRITE=selectors.EVENT_WRITE))
    return calls


class FakePipe:
    def __init__(self, number=0):
        self.number = number
        self.closed = False

    def fileno(self):
        return self.number

    def close(self):
        self.closed = True


class FakeProcess:
    pid = 42

    def __init__(self, returncode=None):
        self.stdin, self.stdout = FakePipe(11), FakePipe(12)
        self.returncode = returncode
        self.killed = False
        self.waits = []

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        self.waits.append(timeout)
        self.returncode = 0
        return 0

    def kill(self):
        self.killed = True


class FakeFetcher:
    closed = False

    def close(self):
        self.closed = True


def idle_stream(monkeypatch, process=None, fetcher=None):
    with monkeypatch.context() as patch:
        patch.setattr(hls.ICIStream, '_feed', lambda stream: None)
        stream = hls.ICIStream(fetcher or FakeFetcher(), process or FakeProcess())
        stream.worker.join(2)
    return stream


class NonBlockingSlots(threading.BoundedSemaphore):
    def acquire(self, blocking=True, timeout=None):
        assert not blocking, 'a request for capacity must not wait'
        return super().acquire(blocking=False)


def one_slot_taken(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    assert slots.acquire(blocking=False)
    monkeypatch.setattr(hls, '_SLOTS', slots)
    return slots


@pytest.mark.parametrize('data', [
    playlist().replace(b'#EXTM3U', b'#EXTM3'),
    b'',
    b'#EXTM3U\n\xff',
    playlist().replace(b'VERSION:4', b'VERSION:3'),
    playlist().replace(b'TARGETDURATION:7', b'TARGETDURATION:0'),
    playlist().replace(b'TARGETDURATION:7', b'TARGETDURATION:11'),
    playlist().replace(b'#EXT-X-TARGETDURATION:7\n', b''),
    playlist().replace(b'#EXT-X-MEDIA-SEQUENCE:100\n', b''),
    playlist().replace(b'SEQUENCE:100', b'SEQUENCE:-1'),
    playlist().replace(b'SEQUENCE:100', b'SEQUENCE:1000000000000'),
    playlist().replace(b'#EXT-X-VERSION:4\n', b'#EXT-X-VERSION:4\n' * 2),
    playlist().replace(b'6.0', b'0', 1),
    playlist().replace(b'6.0', b'10.5', 1),
    playlist().replace(b'#EXTINF:6.0,\n', b'#EXTINF:6.0,\n' * 2, 1),
    playlist().replace(b'#EXTINF:6.0,\n', b'', 1),
    playlist(count=2),
    playlist(count=2049),
], ids=lambda data: f'{len(data)}-bytes')
def test_playlist_outside_limits_is_refused(data):
    with raised('hls_unsupported_playlist'):
        hls.parse_playlist(data)


@pytest.mark.parametrize(('data', 'count'), [
    (playlist(count=3), 3),
    (playlist(count=2048), 2048),
    (playlist() + b'\n' * (hls.MAX_PLAYLIST - len(playlist())), 5),
    (playlist().replace(b'TARGETDURATION:7', b'TARGETDURATION:1'), 5),
    (playlist().replace(b'TARGETDURATION:7', b'TARGETDURATION:10'), 5),
    (playlist().replace(b'6.0', b'10'), 5),
    (playlist().replace(b'SEQUENCE:100', b'SEQUENCE:000000000100'), 5),
], ids=lambda value: f'{len(value)}-bytes' if isinstance(value, bytes) else str(value))
def test_playlist_at_limits_is_accepted(data, count):
    assert len(hls.parse_playlist(data).urls) == count


def test_playlist_header_values_are_read():
    p = hls.parse_playlist(playlist(321, discontinuity=9))
    assert (p.sequence, p.discontinuity, p.duration) == (321, 9, 7)
    with pytest.raises(dataclasses.FrozenInstanceError):
        p.sequence = 0


def test_allowlisted_segment_is_accepted():
    assert hls.validate_url(SEGMENT_URL) is None


def test_fetch_returns_body_up_to_the_limit_and_releases_the_connection(net, monkeypatch):
    replies, calls, Reply = net
    sent, finished, closed = [], [], []
    monkeypatch.setattr(hls._Connection, 'request',
                        lambda self, *args, **kwargs: sent.append((args, kwargs)))
    monkeypatch.setattr(hls._Connection, 'finish', lambda self: finished.append(True))
    reply = Reply(b'abcdef', headers={'Content-Encoding': 'identity'})
    reply.close = lambda: closed.append(True)
    replies.append(reply)
    fetcher = hls.Fetcher()
    assert fetcher.fetch(hls.PLAYLIST, 6) == b'abcdef'
    assert sent == [(('GET', '/allowed'), {'headers': {'Host': 'rcavliveaudio.akamaized.net',
        'User-Agent': 'Wisp-radio/1', 'Accept-Encoding': 'identity'}})]
    assert finished == [True] and closed == [True]
    fetcher.close()
    assert finished == [True]


def test_fetch_never_reads_more_than_one_byte_past_the_limit(net):
    replies, calls, Reply = net
    reply, asked, chunks = Reply(), [], iter([b'abcd', b'ef', b''])
    reply.read1 = lambda size: asked.append(size) or next(chunks)
    replies.append(reply)
    assert hls.Fetcher().fetch(hls.PLAYLIST, 6) == b'abcdef'
    assert asked == [7, 3, 1]


def test_fetch_follows_two_allowlisted_redirects(net):
    replies, calls, Reply = net
    longest = SEGMENT_URL.replace('abc', 'a' * (4096 - len(SEGMENT_URL) + 3))
    assert len(longest) == 4096
    replies.extend([Reply(status=301, headers={'Location': SEGMENT_URL}),
        Reply(status=308, headers={'Location': longest}), Reply(b'audio')])
    assert hls.Fetcher().fetch(hls.PLAYLIST, 20) == b'audio'
    assert len(calls) == 3


@pytest.mark.parametrize(('status', 'headers', 'reason'), [
    (302, {}, 'hls_invalid_redirect'),
    (303, {'Location': SEGMENT_URL.replace('abc', 'a' * (4097 - len(SEGMENT_URL) + 3))},
     'hls_invalid_redirect'),
    (307, {'Location': hls.PLAYLIST}, 'hls_fetch_timeout'),
    (500, {}, 'hls_upstream_unavailable'),
    (200, {'Content-Encoding': 'gzip'}, 'hls_encoded_response'),
])
def test_fetch_refuses_bad_responses(net, status, headers, reason):
    replies, calls, Reply = net
    replies.extend([Reply(status=status, headers=headers), Reply()])
    with raised(reason):
        hls.Fetcher().fetch(hls.PLAYLIST, 20)
    assert len(calls) == 1


def test_fetch_stops_after_three_redirects(net):
    replies, calls, Reply = net
    replies.extend(Reply(status=302, headers={'Location': SEGMENT_URL.replace('abc', name)})
                   for name in ('a', 'b', 'c'))
    with raised('hls_redirect_limit'):
        hls.Fetcher().fetch(hls.PLAYLIST, 20)
    assert len(calls) == 3


def test_fetch_redirect_does_not_extend_the_deadline(net, clock):
    replies, calls, Reply = net
    reply = Reply(status=302)
    def late(name):
        clock.now = 10
        return SEGMENT_URL
    reply.getheader = late
    replies.extend([reply, Reply()])
    with raised('hls_fetch_timeout'):
        hls.Fetcher().fetch(hls.PLAYLIST, 20)
    assert len(calls) == 1


@pytest.mark.parametrize(('interrupt', 'reason'), [('deadline', 'hls_fetch_timeout'),
    ('close', 'hls_canceled'), ('socket', 'hls_fetch_failed')])
def test_fetch_stops_during_the_body(net, clock, interrupt, reason):
    replies, calls, Reply = net
    fetcher = hls.Fetcher()
    reply = Reply()
    def read1(size):
        if interrupt == 'deadline':
            clock.now = 10
        elif interrupt == 'close':
            fetcher.close()
        else:
            raise OSError('reset')
        return b'a'
    reply.read1 = read1
    replies.append(reply)
    with raised(reason):
        fetcher.fetch(hls.PLAYLIST, 3)


def test_fetch_sends_nothing_when_closed_while_connecting(net, monkeypatch):
    fetcher = hls.Fetcher()
    sent = []
    class Connection:
        def __init__(self, *args):
            fetcher.close()
        def request(self, *args, **kwargs):
            sent.append(args)
    monkeypatch.setattr(hls, '_Connection', Connection)
    with raised('hls_canceled'):
        fetcher.fetch(hls.PLAYLIST, 3)
    assert sent == []


def run_feed(monkeypatch, clock, playlists, gaps=(), segment=b'ID3test', stream=None):
    stream = stream or idle_stream(monkeypatch)
    pending, pauses, segments, written, limits = list(playlists), [], [], [], set()
    class Fetch(FakeFetcher):
        def fetch(self, url, limit):
            limits.add((url == hls.PLAYLIST, limit))
            if url == hls.PLAYLIST:
                return pending.pop(0)
            segments.append(url.rsplit('_', 1)[-1].removesuffix('.aac'))
            return segment
    class Pace(threading.Event):
        def wait(self, timeout=None):
            pauses.append(timeout)
            if not pending:
                return True
            clock.now += gaps[len(pauses) - 1] if gaps else 0
            return False
    stream.fetcher, stream.closed, stream._write = Fetch(), Pace(), written.append
    stream._feed()
    assert stream.worker_done.is_set()
    return SimpleNamespace(stream=stream, segments=[int(n) for n in segments],
                           written=written, pauses=pauses, unread=len(pending),
                           limits=limits)


@pytest.mark.parametrize(('second', 'last'), [(playlist(101), 105), (playlist(105), 109)])
def test_feed_continues_from_the_next_segment(monkeypatch, clock, second, last):
    fed = run_feed(monkeypatch, clock, [playlist(100), second])
    assert fed.stream.error is None
    assert fed.segments == list(range(102, last + 1))
    assert fed.written == [b'ID3test'] * len(fed.segments)
    assert fed.pauses == [3.5, 3.5]
    assert fed.limits == {(True, 128 * 1024), (False, 256 * 1024)}


@pytest.mark.parametrize('second', [playlist(99, count=7), playlist(101, count=3), playlist(106)])
def test_feed_refuses_a_window_that_moves_back_or_skips(monkeypatch, clock, second):
    fed = run_feed(monkeypatch, clock, [playlist(100), second])
    assert fed.stream.error.reason == 'hls_stream_failed'
    assert fed.segments == [102, 103, 104]


def test_feed_fails_after_three_durations_without_a_new_segment(monkeypatch, clock):
    fed = run_feed(monkeypatch, clock, [playlist()] * 4, gaps=(21, .5, 0))
    assert fed.stream.error.reason == 'hls_stream_failed'
    assert fed.unread == 1


def test_feed_keeps_an_advancing_playlist_alive(monkeypatch, clock):
    fed = run_feed(monkeypatch, clock, [playlist(100), playlist(101), playlist(102)], gaps=(15, 15))
    assert fed.stream.error is None
    assert fed.segments == list(range(102, 107))


@pytest.mark.parametrize('segment', [b'', b'OggS'])
def test_feed_writes_nothing_that_is_not_audio_and_closes_the_converter(monkeypatch, clock, segment):
    fed = run_feed(monkeypatch, clock, [playlist()], segment=segment)
    assert fed.written == []
    assert fed.stream.error.reason == 'hls_stream_failed'
    assert fed.stream.process.stdin.closed


def test_feed_accepts_raw_aac_frames(monkeypatch, clock):
    fed = run_feed(monkeypatch, clock, [playlist()], segment=b'\xff\xf1')
    assert fed.written == [b'\xff\xf1'] * 3


@pytest.mark.parametrize('stdin', ['missing', 'broken'])
def test_feed_failure_survives_an_unusable_converter_input(monkeypatch, clock, stdin):
    stream = idle_stream(monkeypatch)
    def broken():
        raise OSError('broken pipe')
    if stdin == 'missing':
        stream.process.stdin = None
    else:
        stream.process.stdin.close = broken
    fed = run_feed(monkeypatch, clock, [b'bad'], stream=stream)
    assert fed.stream.error.reason == 'hls_stream_failed'


def test_feed_stops_after_the_segment_during_which_it_was_closed(monkeypatch, clock):
    stream = idle_stream(monkeypatch)
    segments = []
    class Fetch:
        def fetch(self, url, limit):
            if url == hls.PLAYLIST:
                return playlist()
            segments.append(url)
            stream.closed.set()
            return b'ID3test'
    stream.fetcher, stream._write = Fetch(), lambda data: None
    stream._feed()
    assert len(segments) == 1 and stream.error is None


def test_feed_canceled_by_close_reports_no_error_and_frees_the_slot(monkeypatch):
    slots = one_slot_taken(monkeypatch)
    stream = idle_stream(monkeypatch)
    stream.process_reaped = True
    class Fetch:
        def fetch(self, url, limit):
            stream.closed.set()
            raise UpstreamError('hls_canceled')
    stream.fetcher = Fetch()
    stream._feed()
    assert stream.error is None
    assert slots.acquire(blocking=False)


def fake_writer(monkeypatch, write, select=lambda: [True]):
    monkeypatch.setattr(hls, 'os', SimpleNamespace(write=write))
    fake_selectors(monkeypatch, select)
    return idle_stream(monkeypatch)


def test_write_delivers_everything_through_partial_and_blocked_writes(monkeypatch, clock):
    received, offers = [], []
    ready = iter([[], [True], [True], [True], [True], [True]])
    def write(fd, data):
        offers.append((fd, len(data)))
        if len(offers) == 1:
            raise BlockingIOError
        received.append(bytes(data[:10000]))
        return len(received[-1])
    stream = fake_writer(monkeypatch, write, lambda: next(ready))
    data = bytes(range(256)) * 137
    stream._write(data)
    assert b''.join(received) == data
    assert offers[0] == (11, 16384) and max(size for _, size in offers) == 16384


def test_write_gives_up_after_twenty_seconds_of_a_full_pipe(monkeypatch, clock):
    def full():
        clock.now += 10
        return []
    stream = fake_writer(monkeypatch, None, full)
    with raised('hls_transcoder_stalled'):
        stream._write(b'audio')
    assert clock.now == 20


def test_write_stops_when_closed(monkeypatch, clock):
    received = []
    def write(fd, data):
        received.append(bytes(data[:2]))
        stream.closed.set()
        return 2
    stream = fake_writer(monkeypatch, write)
    assert stream._write(b'audio') is None
    assert received == [b'au']


@pytest.mark.parametrize('size', [0, hls.MAX_CHUNK + 1, 1.5])
def test_read_chunk_refuses_invalid_sizes(monkeypatch, size):
    with pytest.raises(ValueError, match='Invalid chunk size'):
        idle_stream(monkeypatch).read_chunk(size)


@pytest.mark.parametrize('size', [1, hls.MAX_CHUNK])
def test_read_chunk_returns_converter_output_at_the_size_limits(monkeypatch, clock, size):
    asked = []
    monkeypatch.setattr(hls, 'os', SimpleNamespace(read=lambda fd, n: asked.append((fd, n)) or b'x'))
    fake_selectors(monkeypatch, lambda: [True])
    assert idle_stream(monkeypatch).read_chunk(size) == b'x'
    assert asked == [(12, size)]


def test_read_chunk_serves_buffered_output_in_pieces(monkeypatch):
    stream = idle_stream(monkeypatch)
    stream.prefix = b'abcde'
    assert [stream.read_chunk(3), stream.read_chunk(3)] == [b'abc', b'de']


def stalled_stream(monkeypatch, clock, on_select=lambda: None):
    def select():
        clock.now += 5
        on_select()
        return []
    fake_selectors(monkeypatch, select)
    return idle_stream(monkeypatch, FakeProcess(returncode=0))


@pytest.mark.parametrize(('started', 'waited'), [(False, 15), (True, 20)])
def test_read_chunk_times_out_and_closes(monkeypatch, clock, started, waited):
    stream = stalled_stream(monkeypatch, clock)
    if started:
        stream.startup_deadline, stream.read_timeout = None, 20
    with raised('hls_stream_failed'):
        stream.read_chunk()
    assert clock.now == waited
    assert stream.fetcher.closed and stream.process.stdout.closed


def test_read_chunk_returns_nothing_when_closed_while_waiting(monkeypatch, clock):
    stream = stalled_stream(monkeypatch, clock, lambda: stream.closed.set())
    assert stream.read_chunk() == b''


@pytest.mark.parametrize('cause', ['ended', 'feed'])
def test_read_chunk_reports_a_dead_stream(monkeypatch, clock, cause):
    output = b'' if cause == 'ended' else b'x'
    monkeypatch.setattr(hls, 'os', SimpleNamespace(read=lambda fd, n: output))
    fake_selectors(monkeypatch, lambda: [True])
    stream = idle_stream(monkeypatch, FakeProcess(returncode=0))
    if cause == 'feed':
        stream.error = UpstreamError('hls_stream_failed')
    with raised('hls_stream_failed'):
        stream.read_chunk()
    assert stream.closed.is_set()


@pytest.mark.parametrize(('returncode', 'expected'), [(None, [(42, signal.SIGTERM)]), (0, [])])
def test_close_terminates_only_a_running_converter(monkeypatch, returncode, expected):
    signals = []
    monkeypatch.setattr(hls, 'os', SimpleNamespace(killpg=lambda *args: signals.append(args)))
    stream = idle_stream(monkeypatch, FakeProcess(returncode))
    stream.close()
    assert signals == expected
    assert stream.process.stdin.closed and stream.process.stdout.closed


@pytest.fixture
def converter(monkeypatch, clock):
    fake = SimpleNamespace(output=[], spawned=[], processes=[], blocking=[], signals=[],
                           slots=NonBlockingSlots(2), streams=[], clock=clock)
    def popen(*args, **kwargs):
        fake.spawned.append((args, kwargs))
        fake.processes.append(FakeProcess())
        return fake.processes[-1]
    def select():
        if fake.output:
            return [True]
        clock.now += 5
        return []
    def feed(stream):
        stream.closed.wait(5)
        stream.worker_done.set()
        stream._release_slot()
    def opened():
        fake.streams.append(hls.open_ici_stream(hls.SAVED_URL))
        return fake.streams[-1]
    fake.open = opened
    fake_selectors(monkeypatch, select)
    monkeypatch.setattr(hls, 'os', SimpleNamespace(
        read=lambda fd, n: fake.output.pop(0),
        set_blocking=lambda fd, flag: fake.blocking.append((fd, flag)),
        killpg=lambda *args: fake.signals.append(args)))
    monkeypatch.setattr(hls.subprocess, 'Popen', popen)
    monkeypatch.setattr(hls, 'available', lambda: True)
    monkeypatch.setattr(hls, '_SLOTS', fake.slots)
    monkeypatch.setattr(hls.ICIStream, '_feed', feed)
    yield fake
    for stream in fake.streams:
        stream.close()


def test_open_starts_an_isolated_converter_and_keeps_the_checked_output(converter):
    converter.output = [b'\xff', b'\xfb\x90', b'\x00rest']
    stream = converter.open()
    assert converter.spawned == [(([sys.executable, '-m', 'app.core.radio_transcoder'],), {
        'stdin': subprocess.PIPE, 'stdout': subprocess.PIPE, 'stderr': subprocess.DEVNULL,
        'start_new_session': True, 'bufsize': 0})]
    assert converter.blocking == [(11, False), (12, False)]
    assert stream.content_type == 'audio/mpeg'
    assert stream.worker.daemon
    assert stream.read_chunk() == b'\xff\xfb\x90\x00rest'
    converter.clock.now = 100
    converter.output = [b'more']
    assert stream.read_chunk() == b'more'
    with raised('hls_stream_failed'):
        stream.read_chunk()
    assert converter.clock.now == 120


@pytest.mark.parametrize('header', [b'\xff\xfb\x90\x00', b'\xff\xf3\x90\x00', b'\xff\xe3\x18\xc0'])
def test_open_accepts_mpeg_layer_three(converter, header):
    converter.output = [header]
    assert converter.open().read_chunk() == header


@pytest.mark.parametrize('output', [[b'\xfe\xfb\x90\x00'], [b'\xff\x1b\x90\x00'],
    [b'\xff\xfd\x90\x00'], [b'\xff\xeb\x90\x00'], [b'\xff\xfb\x9c\x00'], [b'\xff\xfb\x00\x00'],
    [b'\xff\xfb\xf0\x00'], [b'\xff\xfb\x90', b''], []])
def test_open_rejects_output_that_is_not_mp3_and_cleans_up(converter, output):
    converter.output = list(output)
    with raised('hls_transcoder_unavailable'):
        converter.open()
    process = converter.processes[0]
    assert converter.signals == [(42, signal.SIGTERM)] and set(process.waits) == {1}
    assert process.stdin.closed and process.stdout.closed
    assert [converter.slots.acquire(blocking=False) for _ in range(2)] == [True, True]


def test_open_allows_two_sessions_until_one_closes(converter):
    converter.output = [b'\xff\xfb\x90\x00'] * 3
    first = converter.open()
    converter.open()
    with raised('hls_capacity_exhausted'):
        converter.open()
    assert len(converter.spawned) == 2
    first.close()
    assert converter.open().read_chunk() == b'\xff\xfb\x90\x00'


@pytest.mark.parametrize('missing', ['stdin', 'stdout'])
def test_open_rejects_a_converter_without_both_pipes(converter, monkeypatch, missing):
    process = FakeProcess()
    setattr(process, missing, None)
    monkeypatch.setattr(hls.subprocess, 'Popen', lambda *args, **kwargs: process)
    with raised('hls_transcoder_unavailable'):
        converter.open()
    assert converter.blocking == []
    assert process.killed and process.waits == [1]
    assert [converter.slots.acquire(blocking=False) for _ in range(2)] == [True, True]


def test_open_holds_capacity_when_a_failed_converter_cannot_be_reaped(converter, monkeypatch):
    process = FakeProcess()
    def stuck(timeout):
        raise subprocess.TimeoutExpired('ffmpeg', timeout)
    process.wait = stuck
    process.stdin = None
    monkeypatch.setattr(hls.subprocess, 'Popen', lambda *args, **kwargs: process)
    with raised('hls_transcoder_unavailable'):
        converter.open()
    assert [converter.slots.acquire(blocking=False) for _ in range(2)] == [True, False]
