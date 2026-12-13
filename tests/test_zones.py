import xml.etree.ElementTree as ET

import pytest
from requests import Response

from app.core import control, status, zones


KITCHEN = {"ip": "192.0.2.11", "device_id": "ID2"}


def response(body):
    result = Response()
    result.status_code = 200
    result._content = body.encode()
    result._content_consumed = True
    return result


class FakeSpeaker:
    def __init__(self, body):
        self.body = body
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return response(self.body)

    post = get


@pytest.fixture
def speaker(monkeypatch):
    def install(body):
        fake = FakeSpeaker(body)
        monkeypatch.setattr(status, "session", fake)
        monkeypatch.setattr(control, "session", fake)
        return fake
    return install


def sent_zone(fake):
    url, kwargs = fake.calls[-1]
    root = ET.fromstring(kwargs["data"])
    members = [(member.get("ipaddress"), member.text) for member in root]
    return url, root.tag, root.get("master"), members


def test_get_zone_reports_master_and_members(speaker):
    fake = speaker(
        '<zone master=" ID1 "><member ipaddress="192.0.2.10" role="LEFT"> ID1 </member>'
        '<member>ID2</member><member ipaddress="192.0.2.12"> </member><member/></zone>'
    )
    assert zones.get_zone("192.0.2.10") == {
        "master": "ID1",
        "members": [
            {"ip": "192.0.2.10", "device_id": "ID1", "role": "LEFT"},
            {"ip": None, "device_id": "ID2", "role": None},
        ],
    }
    assert fake.calls[0][0] == "http://192.0.2.10:8090/getZone"
    assert fake.calls[0][1]["timeout"] == zones.HTTP_GET_TIMEOUT_SECONDS


def test_get_zone_without_a_group_has_no_master(speaker):
    speaker("<zone/>")
    assert zones.get_zone("192.0.2.10") == {"master": None, "members": []}


def test_get_zone_from_an_unusable_reply_is_unknown(speaker):
    fake = speaker("<info/>")
    assert zones.get_zone("192.0.2.10", timeout=0.5) is None
    assert fake.calls[0][1]["timeout"] == 0.5


def test_set_zone_sends_only_members_with_identity_and_address(speaker):
    fake = speaker("<status>/setZone</status>")
    members = [
        {"ip": " 192.0.2.10 ", "device_id": " ID1 "},
        KITCHEN,
        {"ip": "192.0.2.12", "device_id": ""},
        {"ip": "", "device_id": "ID4"},
        {"device_id": "ID5"},
        {"ip": "192.0.2.16"},
    ]
    assert zones.set_zone("192.0.2.10", "ID1", members) is True
    assert sent_zone(fake) == (
        "http://192.0.2.10:8090/setZone", "zone", "ID1",
        [("192.0.2.10", "ID1"), ("192.0.2.11", "ID2")],
    )
    assert fake.calls[0][1]["data"].startswith('<?xml version="1.0" ?><zone ')
    assert fake.calls[0][1]["timeout"] == zones.HTTP_POST_TIMEOUT_SECONDS


def test_set_zone_reports_a_rejected_command(speaker):
    speaker("<errors><error>busy</error></errors>")
    assert zones.set_zone("192.0.2.10", "ID1", [KITCHEN]) is False


@pytest.mark.parametrize(("master_ip", "master_id"), [("", "ID1"), ("192.0.2.10", "")])
def test_zone_commands_without_a_master_send_nothing(speaker, master_ip, master_id):
    fake = speaker("<status>/setZone</status>")
    assert zones.set_zone(master_ip, master_id, [KITCHEN]) is False
    assert zones.disband_zone(master_ip, master_id) is False
    assert fake.calls == []


def test_disband_zone_sends_an_empty_group_within_the_caller_budget(speaker):
    fake = speaker("<status>/setZone</status>")
    assert zones.disband_zone("192.0.2.10", "ID1", timeout=0.5) is True
    assert sent_zone(fake) == ("http://192.0.2.10:8090/setZone", "zone", "ID1", [])
    assert fake.calls[0][1]["timeout"] == 0.5
