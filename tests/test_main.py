import importlib.util
import io
import logging
import os

import pytest

import app.main as main


@pytest.fixture
def startup(monkeypatch):
    calls = []
    exit_handlers = []
    monkeypatch.setattr(main, "_shutdown_registered", False)
    monkeypatch.setattr(main.atexit, "register", exit_handlers.append)
    monkeypatch.setattr(main.jobs, "start_daemon", lambda: calls.append("scheduler"))
    monkeypatch.setattr(main.discovery, "start_device_cache",
                        lambda on_refresh: calls.append(("discovery", on_refresh)))
    monkeypatch.setattr(main.jobs, "submit_background_task", lambda task: calls.append(("background", task)))
    monkeypatch.setattr(main.speaker_cache, "stop_ws_listeners", lambda: calls.append("listeners stopped"))
    monkeypatch.setattr(main.discovery, "stop_device_cache", lambda: calls.append("discovery stopped"))
    monkeypatch.setattr(main.jobs, "shutdown_daemon", lambda: calls.append("scheduler stopped"))
    return calls, exit_handlers


@pytest.fixture
def bare_root_logger(monkeypatch):
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.WARNING)

    def clear(*handlers):
        monkeypatch.setattr(root, "handlers", list(handlers))
        return root

    yield clear
    root.setLevel(level)


def test_startup_attaches_listeners_on_discovery_and_only_reads_registrations(startup):
    main.create_app()
    assert startup[0] == [
        "scheduler",
        ("discovery", main.speaker_cache.start_ws_listeners),
        ("background", main.music_libraries.check_all),
    ]


def test_background_services_stop_once_at_exit(startup):
    calls, exit_handlers = startup
    main.create_app()
    main.create_app()
    assert len(exit_handlers) == 1
    calls.clear()
    exit_handlers[0]()
    assert calls == ["listeners stopped", "discovery stopped", "scheduler stopped"]


def test_a_fresh_process_registers_the_shutdown_hook(startup):
    spec = importlib.util.find_spec("app.main")
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    fresh.create_app()
    assert len(startup[1]) == 1


def test_log_lines_carry_event_fields_only_when_there_are_some(bare_root_logger):
    root = bare_root_logger()
    main.configure_logging()
    output = io.StringIO()
    root.handlers[0].setStream(output)
    logger = logging.getLogger("wisp.test")
    logger.info("woke", extra={"event_fields": {"speaker": "Office", "volume": 5}})
    logger.info("quiet", extra={"event_fields": {}})
    logger.info("odd", extra={"event_fields": "not-a-mapping"})
    lines = output.getvalue().splitlines()
    assert lines[0].endswith("INFO [wisp.test] woke | speaker=Office volume=5")
    assert lines[1].endswith("INFO [wisp.test] quiet")
    assert lines[2].endswith("INFO [wisp.test] odd")


def test_logging_already_configured_by_the_host_is_left_alone(bare_root_logger):
    existing = logging.NullHandler()
    root = bare_root_logger(existing)
    main.configure_logging()
    assert root.handlers == [existing]
    assert root.level == logging.WARNING


@pytest.mark.parametrize("configured,port", [(None, 9001), ("8123", 8123)])
def test_server_listens_on_the_lan_without_debug_mode(startup, monkeypatch, configured, port):
    if configured is None:
        monkeypatch.delitem(os.environ, "PORT", raising=False)
    else:
        monkeypatch.setenv("PORT", configured)
    served = []
    monkeypatch.setattr(main.Flask, "run", lambda self, **kwargs: served.append(kwargs))
    main.serve()
    assert served == [{"host": "0.0.0.0", "port": port, "debug": False}]
