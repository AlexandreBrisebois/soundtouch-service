import pytest

from app.main import create_app


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr("app.main.jobs.CONFIG_FILE_PATH", tmp_path / "config.json")
    monkeypatch.setattr("app.main.jobs.start_daemon", lambda: None)
    monkeypatch.setattr("app.main.discovery.start_device_cache", lambda **_kwargs: None)
    monkeypatch.setattr("app.main.jobs.submit_background_task", lambda *_args, **_kwargs: True)
    app = create_app()
    return app.test_client()


@pytest.mark.parametrize(
    "path",
    [
        "/api/Room/power",
        "/api/Room/volume",
        "/api/Room/schedules",
        "/api/Room/cancel",
    ],
)
def test_api_bp_rejects_cross_site_origin_and_sec_fetch_site(client, path):
    res_origin = client.post(path, headers={"Origin": "https://evil.example"}, json={})
    assert res_origin.status_code == 403

    res_fetch = client.post(path, headers={"Sec-Fetch-Site": "cross-site"}, json={})
    assert res_fetch.status_code == 403


def test_api_bp_allows_same_origin_and_headerless_lan_requests(client, monkeypatch):
    monkeypatch.setattr("app.api.routes.discovery.get_device_ip", lambda _name: "192.0.2.10")
    monkeypatch.setattr("app.api.routes.jobs.manual_control", lambda _name, _cb: True)

    res_same_origin = client.post(
        "/api/Room/power",
        headers={"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
    )
    assert res_same_origin.status_code == 200

    res_lan = client.post("/api/Room/power")
    assert res_lan.status_code == 200

    res_get = client.get("/api/schedules", headers={"Sec-Fetch-Site": "cross-site"})
    assert res_get.status_code == 200
