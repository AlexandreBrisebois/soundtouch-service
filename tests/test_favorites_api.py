import pytest
from flask import Flask

from app.api import favorites as api
from app.core import favorites, radio_relay, radio_upstream
from tests import test_favorites as library_rig

rig = library_rig.rig


@pytest.fixture
def client(rig):
    app = Flask(__name__)
    app.register_blueprint(api.favorites_bp)
    return app.test_client()


def confirmed_favorite(client):
    plan = library_rig.make_plan()
    response = client.post('/api/Bedroom/preset-plans/' + plan['plan_id'] + '/confirm',
                           json={'confirmed': True})
    assert response.status_code == 200
    assert response.json['state'] == 'readback_matched'
    return response.json['favorite']


def test_overview_lists_the_speaker_buttons(client, rig):
    rig[0][2] = dict(library_rig.ITEM)
    result = client.get('/api/Bedroom/favorites')
    assert result.status_code == 200
    assert 'Calm' in result.get_data(as_text=True)


def test_browse_returns_the_folder_listing(client, monkeypatch):
    monkeypatch.setattr(favorites, 'browse', lambda speaker, data: {'speaker': speaker, 'asked': data})
    result = client.post('/api/Bedroom/library/browse', json={'source_id': 'abc'})
    assert result.json == {'speaker': 'Bedroom', 'asked': {'source_id': 'abc'}}


def test_quiet_favorite_test_queues_low_volume_playback(client, monkeypatch):
    favorite = confirmed_favorite(client)
    queued = []
    monkeypatch.setattr(api.jobs, 'queue_on',
                        lambda speaker, schedule, force: queued.append((speaker, schedule, force)) or {'id': 'op'})
    result = client.post('/api/Bedroom/favorites/' + favorite['id'] + '/test', json={'confirmed': True})
    assert result.status_code == 202
    assert result.json['operation'] == {'id': 'op'}
    speaker, schedule, force = queued[0]
    assert (speaker, schedule['favorite_id'], schedule['volume'], force) == ('Bedroom', favorite['id'], 5, True)


def test_radio_descriptor_is_served_uncached_without_any_fetch(client, monkeypatch):
    monkeypatch.setattr(favorites, 'descriptor', lambda key: {'name': key})
    result = client.get('/api/radio/abc')
    assert result.json == {'name': 'abc'}
    assert result.headers['Cache-Control'] == 'no-store'


def test_confirmed_station_removal_reports_it_removed(client):
    station = favorites.add_station('Radio', 'https://radio.example/live.mp3')
    result = client.delete('/api/stations/' + station['id'], json={'confirmed': True})
    assert result.json == {'removed': True, 'message': favorites.REMOVAL_NOTICE}
    assert favorites.stations() == []


@pytest.mark.parametrize('speaker_id', ['  ', 5, None])
def test_play_without_a_selected_speaker_identity_asks_to_refresh(client, speaker_id):
    result = client.post('/api/Bedroom/stations/any/play',
                         json={'confirmed': True, 'volume': 10, 'speaker_id': speaker_id})
    assert result.status_code == 400
    assert 'Refresh listening options' in result.json['error']


def test_stream_is_refused_when_the_server_offers_no_socket_that_cancellation_can_interrupt(client, monkeypatch):
    class Upstream:
        def close(self):
            pass

    radio_relay.reset()
    monkeypatch.setattr(radio_upstream, 'open_station_stream', lambda url: Upstream())
    session = radio_relay.prepare('ABC', '127.0.0.1', 'owner', 'station', None,
                                  'https://radio.example/live.mp3', 'http://192.0.2.10:9001')
    try:
        result = client.get('/api/radio-sessions/' + session['token'] + '/stream.mp3')
        assert result.status_code == 410
        assert not session['consumed']
    finally:
        radio_relay.reset()
