from pathlib import Path

import pytest
from flask import Flask

from app.api.routes import api_bp
from app.scheduler import jobs

APP_DIR = Path(__file__).resolve().parents[1] / "app"
SCHEDULES = {"Kitchen": [{"name": "Morning", "days": ["monday"], "on_time": "07:00"}]}


def make_client(static_folder=str(APP_DIR / "static")):
    app = Flask(
        __name__,
        template_folder=str(APP_DIR / "templates"),
        static_folder=static_folder,
        static_url_path="/app-static",
    )
    app.register_blueprint(api_bp)
    return app.test_client()


@pytest.fixture
def saved_schedules(monkeypatch):
    monkeypatch.setattr(jobs, "current_config", SCHEDULES)


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}])
def test_cross_site_write_is_refused_and_cross_site_read_is_served(saved_schedules, headers):
    client = make_client()

    write = client.post("/api/Kitchen/cancel", headers=headers)
    read = client.get("/api/schedules", headers=headers)

    assert write.status_code == 403
    assert write.json == {"error": "Cross-site requests are not allowed. Open Wisp directly."}
    assert read.status_code == 200
    assert read.json == SCHEDULES


def test_app_shell_is_served_and_never_cached():
    response = make_client().get("/")

    assert response.status_code == 200
    assert "<title>" in response.get_data(as_text=True)
    assert response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"
    assert response.headers["Pragma"] == "no-cache"
    assert response.headers["Expires"] == "0"


def test_service_worker_is_served_from_the_root_scope():
    response = make_client().get("/sw.js")

    assert response.status_code == 200
    assert response.data == (APP_DIR / "static" / "sw.js").read_bytes()


def test_service_worker_without_static_assets_is_not_found():
    response = make_client(static_folder=None).get("/sw.js")

    assert response.status_code == 404
    assert response.json == {"error": "Static assets not configured."}


def test_service_info_and_schedule_list_report_the_saved_routines(saved_schedules):
    client = make_client()

    assert client.get("/api/info").json == {"service": "SoundTouch-Service", "config": SCHEDULES}
    assert client.get("/api/schedules").json == SCHEDULES


def test_version_reports_the_deployed_release(monkeypatch):
    monkeypatch.setenv("WISP_VERSION", "v9.9.9")
    monkeypatch.setenv("WISP_COMMIT", "f00dfee")

    response = make_client().get("/api/version")

    assert response.status_code == 200
    assert response.json == {"version": "v9.9.9", "commit": "f00dfee"}
