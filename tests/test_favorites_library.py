import json
import xml.etree.ElementTree as ET

import pytest
from requests import Response

from app.core import favorites, library, playback, status
from app.scheduler import jobs

ACCOUNT = "server-uuid/0"
SPEAKER = {"device_id": "ABC", "ip": "192.0.2.1", "name": "Bedroom"}


def reply(body):
    response = Response()
    response.status_code = 200
    response._content = body.encode()
    response._content_consumed = True
    return response


def content_item(location):
    return (f'<ContentItem source="STORED_MUSIC" sourceAccount="{ACCOUNT}" location="{location}" '
            f'type="dir" isPresetable="true"><itemName>{location}</itemName></ContentItem>')


class FakeSpeaker:
    def __init__(self):
        self.supported = ["/storePreset", "/navigate"]
        self.source_status = "READY"
        self.folders = ["calm", "bright"]
        self.presets = {}
        self.sent = []

    def get(self, url, **_kwargs):
        endpoint = url.rsplit("/", 1)[1]
        if endpoint == "info":
            return reply('<info deviceID="ABC"/>')
        if endpoint == "sources":
            return reply(f'<sources><sourceItem source="STORED_MUSIC" sourceAccount="{ACCOUNT}" '
                         f'status="{self.source_status}">Music</sourceItem></sources>')
        if endpoint == "supportedURLs":
            urls = "".join(f'<URL location="{path}"/>' for path in self.supported)
            return reply(f"<supportedURLs>{urls}</supportedURLs>")
        if endpoint == "presets":
            entries = "".join(f'<preset id="{slot}">{item}</preset>' for slot, item in self.presets.items())
            return reply(f"<presets>{entries}</presets>")
        raise AssertionError(url)

    def post(self, url, data, **_kwargs):
        endpoint = url.rsplit("/", 1)[1]
        root = ET.fromstring(data)
        self.sent.append((endpoint, root))
        if endpoint == "storePreset":
            self.presets[int(root.get("id"))] = ET.tostring(root.find("ContentItem"), encoding="unicode")
            return reply("")
        items = "".join(f'<item Playable="1"><name>{name}</name><type>dir</type>{content_item(name)}</item>'
                        for name in self.folders)
        return reply(f'<navigateResponse source="STORED_MUSIC" sourceAccount="{ACCOUNT}">'
                     f"<totalItems>{len(self.folders)}</totalItems><items>{items}</items></navigateResponse>")


@pytest.fixture
def speaker(monkeypatch, tmp_path):
    fake = FakeSpeaker()
    monkeypatch.setattr(jobs, "CONFIG_FILE_PATH", tmp_path / "config.json")
    monkeypatch.setattr(jobs, "current_config", {})
    monkeypatch.setenv("FAVORITES_FILE", str(tmp_path / "favorites.json"))
    monkeypatch.setattr(favorites.discovery, "resolve_device", lambda *_a: dict(SPEAKER))
    monkeypatch.setattr(favorites.discovery, "get_device_ip", lambda *_a: SPEAKER["ip"])
    monkeypatch.setattr(status, "session", fake)
    monkeypatch.setattr(library, "command_session", fake)
    playback.reset()
    return fake


def browse(data):
    return favorites.browse("Bedroom", {"source_id": library.source_id("STORED_MUSIC:" + ACCOUNT), **data})


def assign(item_id, slot):
    plan = favorites.plan("Bedroom", {"item_id": item_id, "name": f"Button {slot}", "slot": slot})
    return favorites.confirm("Bedroom", plan["plan_id"])


@pytest.mark.parametrize("document", [
    {"version": 2, "favorites": {}},
    {"version": 1, "favorites": []},
])
def test_unrecognized_saved_document_blocks_writes_and_is_left_intact(speaker, document):
    favorites.path().write_text(json.dumps(document))

    with pytest.raises(favorites.FavoriteError, match="could not be read"):
        favorites.add_station("Radio", "https://radio.example/live")

    assert json.loads(favorites.path().read_text()) == document


def test_browsing_returns_folders_that_can_be_opened_without_exposing_their_address(speaker):
    page = browse({})
    browse({"container_id": page["items"][0]["id"]})

    assert [(item["name"], item["is_dir"], item["playable"]) for item in page["items"]] == [
        ("calm", True, True), ("bright", True, True)]
    assert page["total"] == 2
    assert not {"location", "sourceAccount"} & set(page["items"][0])
    opened = speaker.sent[-1][1]
    assert opened.find("item/ContentItem").get("location") == "calm"


def test_browsing_a_source_that_is_not_ready_is_refused_without_asking_it(speaker):
    speaker.source_status = "UNAVAILABLE"

    with pytest.raises(favorites.FavoriteError, match="not ready"):
        browse({})

    assert speaker.sent == []


@pytest.mark.parametrize("supported,available", [(["/select"], True), (["/navigate"], False)])
def test_station_playback_is_offered_only_when_the_speaker_advertises_it(
        speaker, monkeypatch, supported, available):
    monkeypatch.setenv("WISP_BASE_URL", "http://wisp.local:9001")
    speaker.supported = supported
    monkeypatch.setattr(library, "read_sources",
                        lambda _ip: [{"id": "radio", "source": "LOCAL_INTERNET_RADIO",
                                      "name": "Radio", "account": "", "ready": True}])

    overview = favorites.overview("Bedroom")

    assert overview["radio"]["station_playback"]["available"] is available


def test_assignment_is_refused_when_the_speaker_cannot_program_buttons(speaker):
    item = browse({})["items"][0]["id"]
    speaker.supported = ["/navigate"]

    with pytest.raises(favorites.FavoriteError, match="does not advertise"):
        favorites.plan("Bedroom", {"item_id": item, "name": "Morning", "slot": 1})

    assert speaker.presets == {}


def test_assigning_a_second_button_keeps_the_first_favorite_confirmed(speaker):
    first, second = browse({})["items"]

    assert assign(first["id"], 1)["state"] == "readback_matched"
    assert assign(second["id"], 2)["state"] == "readback_matched"

    saved = favorites.overview("Bedroom")["favorites"]
    assert sorted((item["slot"], item["state"]) for item in saved) == [
        (1, "readback_matched"), (2, "readback_matched")]


def test_station_content_is_a_presetable_stream_served_by_wisp(speaker, monkeypatch):
    monkeypatch.setenv("WISP_BASE_URL", "http://wisp.local:9001")
    station = favorites.add_station("Radio", "https://radio.example/live")

    assert favorites.station_content(station["id"]) == {
        "source": "LOCAL_INTERNET_RADIO", "type": "stationurl", "presetable": True, "name": "Radio",
        "location": f"http://wisp.local:9001/api/stations/{station['id']}/stream",
    }
