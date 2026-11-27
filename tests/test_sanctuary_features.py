"""Offline unit tests for reliability, discovery, and Sanctuary features."""
from concurrent.futures import ThreadPoolExecutor
import os
import threading
import xml.etree.ElementTree as ET

from flask import Flask
import pytest

from app.api.routes import api_bp
from app.core import control, discovery, favorites, playback, status
from app.scheduler import jobs


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    fav = tmp_path / "favorites.json"
    monkeypatch.setattr(jobs, "CONFIG_FILE_PATH", cfg)
    monkeypatch.setenv("CONFIG_FILE", str(cfg))
    monkeypatch.setenv("FAVORITES_FILE", str(fav))
    monkeypatch.setenv("WISP_BASE_URL", "http://127.0.0.1:5000")
    with jobs._config_lock:
        jobs.current_config = {}
    favorites._save({"version": 1, "favorites": {}, "station_seed_version": 1})
    playback.reset()
    discovery._cached_devices.clear()
    discovery._device_cache.clear()
    discovery._devices_by_name.clear()
    discovery._devices_by_id.clear()
    discovery._ambiguous_names.clear()
    discovery._ambiguous_ids.clear()
    yield tmp_path
    with jobs._sleep_lock:
        for entry in jobs._sleep_timers.values():
            entry["timer"].cancel()
        jobs._sleep_timers.clear()
    playback.reset()


def _test_client():
    app = Flask(__name__)
    app.register_blueprint(api_bp)
    return app.test_client()


def test_control_worker_pool_isolates_stop_from_saturated_bg_pool(monkeypatch):
    blocker = threading.Event()
    started = threading.Event()
    ran_ctrl = threading.Event()

    bg = ThreadPoolExecutor(max_workers=1)
    ctrl = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(jobs, "BACKGROUND_WORKER_POOL", bg)
    monkeypatch.setattr(jobs, "CONTROL_WORKER_POOL", ctrl)
    try:
        def block_bg():
            started.set()
            blocker.wait(timeout=2.0)

        assert jobs.submit_background_task(block_bg)
        assert started.wait(timeout=1.0)
        assert jobs.submit_control_task(ran_ctrl.set)
        assert ran_ctrl.wait(timeout=1.0)
    finally:
        blocker.set()
        bg.shutdown(wait=True)
        ctrl.shutdown(wait=True)


def test_stale_dhcp_ip_recovery_reresolves_once_and_succeeds(isolated_env, monkeypatch):
    with discovery._cache_lock:
        rec = {"name": "Living Room", "ip": "192.168.1.10", "device_id": "DEV1"}
        discovery._cached_devices[:] = [rec]
        discovery._device_cache["Living Room"] = "192.168.1.10"
        discovery._devices_by_name["Living Room"] = rec
        discovery._devices_by_id["DEV1"] = rec

    op = playback.begin("Living Room", "Morning", "DEV1")

    def fake_get_device_id(ip, timeout=5.0):
        return "OTHER" if ip == "192.168.1.10" else ("DEV1" if ip == "192.168.1.42" else None)

    def fake_refresh():
        with discovery._cache_lock:
            new_rec = {"name": "Living Room", "ip": "192.168.1.42", "device_id": "DEV1"}
            discovery._cached_devices[:] = [new_rec]
            discovery._device_cache["Living Room"] = "192.168.1.42"
            discovery._devices_by_name["Living Room"] = new_rec
            discovery._devices_by_id["DEV1"] = new_rec
            discovery._cache_generation += 1
        return True

    monkeypatch.setattr(status, "get_device_id", fake_get_device_id)
    monkeypatch.setattr(discovery, "safe_refresh_cache", fake_refresh)

    ip = playback._address(op, verify=True)
    assert ip == "192.168.1.42"


def test_ssdp_fallback_filters_private_ips_and_discovers_soundtouch(monkeypatch):
    assert discovery._is_private_ipv4("192.168.1.25") is True
    assert discovery._is_private_ipv4("10.0.0.12") is True
    assert discovery._is_private_ipv4("172.16.4.2") is True
    assert discovery._is_private_ipv4("127.0.0.1") is False
    assert discovery._is_private_ipv4("8.8.8.8") is False
    assert discovery._is_private_ipv4("not-an-ip") is False

    class DummyZC:
        def close(self):
            pass

    monkeypatch.setenv("WISP_SPEAKER_IPS", "")
    monkeypatch.setattr(discovery, "Zeroconf", DummyZC)
    monkeypatch.setattr(discovery, "ServiceBrowser", lambda *a, **kw: None)
    monkeypatch.setattr(discovery, "discover_ssdp_ips", lambda timeout=2.0: {"192.168.1.88"})
    monkeypatch.setattr(
        status,
        "get_device_info",
        lambda ip: {"name": "Study", "ip": ip, "device_id": "ST1"} if ip == "192.168.1.88" else None,
    )

    devices = discovery.discover_systems(timeout=0.01)
    assert devices == [{"name": "Study", "ip": "192.168.1.88", "device_id": "ST1"}]


def test_transport_audio_mode_and_rich_now_playing(isolated_env, monkeypatch):
    xml = (
        '<nowPlaying deviceID="D1" source="INTERNET_RADIO">'
        '<ContentItem source="LOCAL_INTERNET_RADIO" location="http://example" isPresetable="true">'
        '<itemName>Jazz</itemName></ContentItem>'
        '<track>Blue in Green</track><artist>Miles Davis</artist>'
        '<stationName>Jazz FM</stationName><art>http://img/art.jpg</art>'
        '<playStatus>PLAY_STATE</playStatus></nowPlaying>'
    )
    parsed = status.parse_now_playing_element(ET.fromstring(xml))
    assert parsed["station_name"] == "Jazz FM"
    assert parsed["art"] == "http://img/art.jpg"

    client = _test_client()
    sent_keys = []
    monkeypatch.setattr(discovery, "get_device_ip", lambda name: "192.168.1.20" if name == "Kitchen" else None)
    monkeypatch.setattr(jobs, "manual_control", lambda name, fn: bool(fn("192.168.1.20")))
    monkeypatch.setattr(control, "send_key", lambda ip, key, timeout=3.0: sent_keys.append((ip, key)) or True)
    monkeypatch.setattr(control, "_post_command", lambda ip, ep, payload, timeout=3.0: sent_keys.append((ep, payload)) or True)
    monkeypatch.setattr(
        status,
        "_get_xml",
        lambda ip, ep, root, timeout=3.0: ET.fromstring(
            '<audiodspcontrols audiomode="AUDIO_MODE_NORMAL" supportedaudiomodes="AUDIO_MODE_NORMAL|AUDIO_MODE_DIALOG|AUDIO_MODE_NIGHT"/>'
        ) if ep == "audiodspcontrols" else None,
    )

    res = client.post("/api/Kitchen/transport", json={"action": "next"})
    assert res.status_code == 200
    assert sent_keys[-1] == ("192.168.1.20", "NEXT_TRACK")

    bad = client.post("/api/Kitchen/transport", json={"action": "explode"})
    assert bad.status_code == 400

    dsp = client.get("/api/Kitchen/audio-mode")
    assert dsp.status_code == 200
    assert dsp.get_json()["audiomode"] == "AUDIO_MODE_NORMAL"
    assert "AUDIO_MODE_NIGHT" in dsp.get_json()["supported_modes"]

    set_dsp = client.post("/api/Kitchen/audio-mode", json={"mode": "AUDIO_MODE_NIGHT"})
    assert set_dsp.status_code == 200
    assert any(item[0] == "audiodspcontrols" and "AUDIO_MODE_NIGHT" in item[1] for item in sent_keys)


def test_sleep_timer_lifecycle_and_api(isolated_env, monkeypatch):
    client = _test_client()
    monkeypatch.setattr(discovery, "get_device_ip", lambda name: "192.168.1.20" if name == "Bedroom" else None)

    res = client.post("/api/Bedroom/sleep-timer", json={"minutes": 15, "fade_out_seconds": 60})
    assert res.status_code == 200
    body = res.get_json()
    assert body["active"] is True
    assert body["minutes"] == 15

    got = client.get("/api/Bedroom/sleep-timer")
    assert got.status_code == 200
    assert got.get_json()["active"] is True

    bad = client.post("/api/Bedroom/sleep-timer", json={"minutes": 999})
    assert bad.status_code == 400

    deleted = client.delete("/api/Bedroom/sleep-timer")
    assert deleted.status_code == 200
    assert deleted.get_json()["canceled"] is True
    assert client.get("/api/Bedroom/sleep-timer").get_json()["active"] is False


def test_vacation_pause_and_resume_preserves_review_locks(isolated_env):
    jobs.replace_all_schedules({
        "Kitchen": [
            {
                "name": "Morning",
                "days": ["monday"],
                "on_time": "07:00",
                "off_time": "08:00",
                "preset": 1,
                "source": None,
                "volume": 12,
                "fade_in_duration": 60.0,
                "fade_out_duration": 60.0,
                "paused": False,
            },
            {
                "name": "Locked",
                "days": ["tuesday"],
                "on_time": "09:00",
                "off_time": "10:00",
                "preset": 2,
                "source": None,
                "volume": 10,
                "fade_in_duration": 0.0,
                "fade_out_duration": 0.0,
                "paused": True,
                "review_reason": "button_replaced",
                "review_token": "tok123",
            },
        ]
    })
    client = _test_client()

    paused = client.post("/api/schedules/pause-all")
    assert paused.status_code == 200
    assert paused.get_json()["paused_count"] == 1
    assert paused.get_json()["total_paused"] == 2

    resumed = client.post("/api/schedules/resume-all")
    assert resumed.status_code == 200
    assert resumed.get_json() == {"resumed_count": 1, "skipped_review": 1}

    cfg = jobs.get_current_config()["Kitchen"]
    morning = next(s for s in cfg if s["name"] == "Morning")
    locked = next(s for s in cfg if s["name"] == "Locked")
    assert morning["paused"] is False
    assert "vacation_paused" not in morning
    assert locked["paused"] is True
    assert locked["review_reason"] == "button_replaced"


def test_multiroom_zone_xml_and_api(isolated_env, monkeypatch):
    with discovery._cache_lock:
        d1 = {"name": "Living Room", "ip": "192.168.1.10", "device_id": "ID1"}
        d2 = {"name": "Kitchen", "ip": "192.168.1.11", "device_id": "ID2"}
        discovery._cached_devices[:] = [d1, d2]
        discovery._device_cache.update({"Living Room": d1["ip"], "Kitchen": d2["ip"]})
        discovery._devices_by_name.update({"Living Room": d1, "Kitchen": d2})
        discovery._devices_by_id.update({"ID1": d1, "ID2": d2})

    posted = []
    monkeypatch.setattr(jobs, "manual_control", lambda name, fn: bool(fn("192.168.1.10")))
    monkeypatch.setattr(control, "_post_command", lambda ip, ep, xml, timeout=3.0: posted.append((ip, ep, xml)) or True)
    monkeypatch.setattr(
        status,
        "_get_xml",
        lambda ip, ep, root, timeout=3.0: ET.fromstring(
            '<zone master="ID1"><member ipaddress="192.168.1.10">ID1</member><member ipaddress="192.168.1.11">ID2</member></zone>'
        ) if ep == "getZone" else None,
    )

    client = _test_client()

    got = client.get("/api/Living%20Room/zone")
    assert got.status_code == 200
    names = [m["name"] for m in got.get_json()["members"]]
    assert names == ["Living Room", "Kitchen"]

    created = client.post("/api/Living%20Room/zone", json={"members": ["Kitchen"]})
    assert created.status_code == 200
    assert posted[-1][1] == "setZone"
    assert '<zone master="ID1">' in posted[-1][2]
    assert 'ID2' in posted[-1][2]

    disbanded = client.delete("/api/Living%20Room/zone")
    assert disbanded.status_code == 200
    assert posted[-1][1] == "setZone"
    assert "<member" not in posted[-1][2]


def test_gentle_fade_curve_and_shuffle_option(isolated_env):
    linear_mid, _ = playback._next_fade_target(0, 20, 0, 50.0, 100.0, curve="linear")
    gentle_mid, _ = playback._next_fade_target(0, 20, 0, 50.0, 100.0, curve="gentle")
    assert linear_mid == 10
    assert gentle_mid < linear_mid

    sanitized = jobs.sanitize_config({
        "Studio": [{
            "name": "Sunrise",
            "days": ["monday"],
            "on_time": "06:15",
            "off_time": "07:00",
            "preset": 1,
            "volume": 15,
            "fade_in_duration": 300,
            "fade_out_duration": 60,
            "fade_curve": "gentle",
            "shuffle": True,
            "paused": False,
        }]
    })
    assert sanitized is not None
    item = sanitized["Studio"][0]
    assert item["fade_curve"] == "gentle"
    assert item["shuffle"] is True


def test_eol_cloud_preset_warning_in_favorites_overview(isolated_env, monkeypatch):
    with discovery._cache_lock:
        rec = {"name": "Den", "ip": "192.168.1.30", "device_id": "DEN1"}
        discovery._cached_devices[:] = [rec]
        discovery._device_cache["Den"] = rec["ip"]
        discovery._devices_by_name["Den"] = rec
        discovery._devices_by_id["DEN1"] = rec

    monkeypatch.setattr(status, "get_device_id", lambda ip, timeout=3.0: "DEN1")
    monkeypatch.setattr(favorites.library, "read_sources", lambda ip: [])
    monkeypatch.setattr(favorites, "capabilities", lambda ip: set())
    monkeypatch.setattr(
        favorites.library,
        "read_presets",
        lambda ip: {
            1: {"source": "TUNEIN", "name": "Old TuneIn", "location": "/v1/1"},
            2: {"source": "STORED_MUSIC", "name": "NAS Jazz", "location": "1", "sourceAccount": "nas/0"},
            3: None,
            4: None,
            5: None,
            6: None,
        },
    )

    result = favorites.overview("Den")
    by_slot = {p["slot"]: p for p in result["presets"]}
    assert by_slot[1].get("eol_cloud_warning") is True
    assert "May 2026" in by_slot[1]["eol_cloud_reason"]
    assert "eol_cloud_warning" not in by_slot[2]
    assert "eol_cloud_warning" not in by_slot[3]


def test_backup_export_and_restore_roundtrip(isolated_env, monkeypatch):
    monkeypatch.setenv("WISP_RADIO_ALLOWED_HOSTS", "radio.example")
    jobs.replace_all_schedules({
        "Hall": [{
            "name": "Evening",
            "days": ["friday"],
            "on_time": "18:00",
            "off_time": "19:00",
            "preset": 1,
            "source": None,
            "volume": 12,
            "fade_in_duration": 60.0,
            "fade_out_duration": 60.0,
            "paused": False,
        }]
    })
    favorites.add_station("Jazz Test", "https://radio.example/jazz.mp3")

    client = _test_client()

    exported = client.get("/api/backup")
    assert exported.status_code == 200
    bundle = exported.get_json()
    assert bundle["version"] == 1
    assert "Hall" in bundle["schedules"]
    assert any(s["name"] == "Jazz Test" for s in bundle["stations"])

    jobs.replace_all_schedules({})
    assert jobs.get_current_config() == {}

    restored = client.post("/api/backup/restore", json=bundle)
    assert restored.status_code == 200
    body = restored.get_json()
    assert body["schedules_restored"] == 1
    assert jobs.get_current_config()["Hall"][0]["name"] == "Evening"

    bad = client.post("/api/backup/restore", json={"schedules": "invalid"})
    assert bad.status_code == 400
    assert os.path.exists(jobs.CONFIG_FILE_PATH)
