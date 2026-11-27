from app.main import create_app


def test_version_endpoint_defaults(monkeypatch):
    monkeypatch.delenv("WISP_VERSION", raising=False)
    monkeypatch.delenv("WISP_COMMIT", raising=False)
    monkeypatch.setattr("app.main.jobs.start_daemon", lambda: None)
    monkeypatch.setattr("app.main.discovery.start_device_cache", lambda **_kwargs: None)
    monkeypatch.setattr("app.main.jobs.submit_background_task", lambda *_args, **_kwargs: True)

    app = create_app()
    client = app.test_client()
    response = client.get("/api/version")
    assert response.status_code == 200
    assert response.get_json() == {"version": "dev", "commit": "unknown"}


def test_version_endpoint_reflects_env(monkeypatch):
    monkeypatch.setenv("WISP_VERSION", "v2.0.5")
    monkeypatch.setenv("WISP_COMMIT", "abc1234")
    monkeypatch.setattr("app.main.jobs.start_daemon", lambda: None)
    monkeypatch.setattr("app.main.discovery.start_device_cache", lambda **_kwargs: None)
    monkeypatch.setattr("app.main.jobs.submit_background_task", lambda *_args, **_kwargs: True)

    app = create_app()
    client = app.test_client()
    response = client.get("/api/version")
    assert response.status_code == 200
    assert response.get_json() == {"version": "v2.0.5", "commit": "abc1234"}
