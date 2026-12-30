import importlib
import signal
import threading
import time
from unittest.mock import MagicMock

import pytest

EXPECTED_ROUTES = {
    "/",
    "/video_feed",
    "/command/<action>",
    "/distance",
    "/toggle_light",
    "/shutdown",
    "/speak",
    "/faces/status",
    "/faces/capture",
    "/voice/ask",
    "/release_servos",
}


def _import_app(mock_rpi_hardware):
    return importlib.import_module("app")


# ------------------------------------------------------------------ create_app


def test_create_app_registers_routes_without_touching_hardware(mock_rpi_hardware):
    app = _import_app(mock_rpi_hardware)
    threads_before = threading.active_count()

    flask_app = app.create_app()

    rules = {rule.rule for rule in flask_app.url_map.iter_rules()}
    assert EXPECTED_ROUTES <= rules
    mock_rpi_hardware["picamera2"].Picamera2.assert_not_called()
    mock_rpi_hardware["adafruit_servokit"].ServoKit.assert_not_called()
    mock_rpi_hardware["gpiozero"].PWMOutputDevice.assert_not_called()
    assert threading.active_count() == threads_before
    assert app._hardware_started is False


def test_create_app_can_be_called_repeatedly(mock_rpi_hardware):
    app = _import_app(mock_rpi_hardware)
    first, second = app.create_app(), app.create_app()
    assert first is not second


def test_routes_work_with_mocked_hardware_before_start(mock_rpi_hardware):
    app = _import_app(mock_rpi_hardware)
    client = app.create_app().test_client()

    assert client.get("/").status_code == 200

    response = client.get("/distance")
    assert response.status_code == 200
    assert response.get_json() == {"distance_cm": None}

    assert client.post("/command/stop").status_code == 200
    assert client.post("/command/neexistuje").status_code == 400
    assert client.post("/speak", json={}).status_code == 400

    counts = client.get("/faces/status").get_json()["counts"]
    assert set(counts) == {"Sofinka", "Adamko"}


def test_motor_and_arm_commands_dispatch_to_modules(mock_rpi_hardware, monkeypatch):
    app = _import_app(mock_rpi_hardware)
    forward, arm_up = MagicMock(), MagicMock()
    monkeypatch.setattr(app.motors, "forward", forward)
    monkeypatch.setattr(app.arm, "arm_up", arm_up)
    client = app.create_app().test_client()

    assert client.post("/command/forward", json={"speed": 60}).status_code == 200
    forward.assert_called_once_with(60)
    assert client.post("/command/arm_up").status_code == 200
    arm_up.assert_called_once_with()


# ------------------------------------------------------------------ lifecycle


@pytest.fixture
def lifecycle(mock_rpi_hardware, monkeypatch):
    """Nahradí všetky hardvérové inicializácie/cleanup záznamníkom volaní."""
    app = _import_app(mock_rpi_hardware)
    calls = []

    def record(name):
        return lambda *args, **kwargs: calls.append(name)

    monkeypatch.setattr(app, "_init_camera", record("camera.init"))
    monkeypatch.setattr(app, "_release_camera", record("camera.release"))
    monkeypatch.setattr(app.motors, "initialize_motors", record("motors.init"))
    monkeypatch.setattr(app.arm, "initialize_arm", record("arm.init"))
    monkeypatch.setattr(app.ultrasonic, "initialize_sensor", record("ultrasonic.init"))
    monkeypatch.setattr(app.display, "initialize_display", record("display.init"))
    monkeypatch.setattr(app.speech, "start_bt_autoconnect", record("speech.start"))
    monkeypatch.setattr(app.face_greet, "initialize", record("faces.init"))
    monkeypatch.setattr(app.speech, "stop_bt_autoconnect", record("speech.stop"))
    monkeypatch.setattr(app.motors, "cleanup", record("motors.cleanup"))
    monkeypatch.setattr(app.arm, "cleanup", record("arm.cleanup"))
    monkeypatch.setattr(app.ultrasonic, "cleanup", record("ultrasonic.cleanup"))
    monkeypatch.setattr(app.display, "cleanup", record("display.cleanup"))

    def waiting_loop():
        app._stop_event.wait()

    monkeypatch.setattr(app, "capture_frames", waiting_loop)
    monkeypatch.setattr(app, "_display_loop", waiting_loop)
    monkeypatch.setattr(app, "_face_loop", waiting_loop)

    yield app, calls
    app.stop_hardware()


def test_start_hardware_initializes_in_order_and_starts_three_threads(lifecycle):
    app, calls = lifecycle

    app.start_hardware()

    assert calls == [
        "camera.init",
        "motors.init",
        "arm.init",
        "ultrasonic.init",
        "display.init",
        "speech.start",
        "faces.init",
    ]
    assert sorted(t.name for t in app._threads) == ["capture-frames", "display-loop", "face-loop"]
    assert all(t.is_alive() for t in app._threads)


def test_stop_hardware_stops_threads_and_releases_everything_once(lifecycle):
    app, calls = lifecycle
    app.start_hardware()
    threads = list(app._threads)
    calls.clear()

    app.stop_hardware()

    assert calls == [
        "speech.stop",
        "motors.cleanup",
        "arm.cleanup",
        "ultrasonic.cleanup",
        "display.cleanup",
        "camera.release",
    ]
    assert not any(t.is_alive() for t in threads)
    assert app._threads == []
    assert app._hardware_started is False

    app.stop_hardware()  # idempotentné: druhé volanie nič neurobí
    assert len(calls) == 6


def test_start_hardware_is_idempotent(lifecycle):
    app, calls = lifecycle
    app.start_hardware()
    app.start_hardware()
    assert calls.count("motors.init") == 1
    assert len(app._threads) == 3


def test_stop_hardware_without_start_is_noop(lifecycle):
    app, calls = lifecycle
    app.stop_hardware()
    assert calls == []


def test_failed_start_releases_already_started_resources(lifecycle, monkeypatch):
    app, calls = lifecycle

    def boom():
        raise RuntimeError("displej nefunguje")

    monkeypatch.setattr(app.display, "initialize_display", boom)

    with pytest.raises(RuntimeError):
        app.start_hardware()

    assert "motors.cleanup" in calls and "arm.cleanup" in calls and "camera.release" in calls
    assert app._hardware_started is False
    assert app._threads == []


def test_stop_hardware_continues_when_one_cleanup_fails(lifecycle, monkeypatch):
    app, calls = lifecycle
    app.start_hardware()

    def broken_cleanup():
        raise RuntimeError("SPI zlyhalo")

    monkeypatch.setattr(app.motors, "cleanup", broken_cleanup)
    calls.clear()

    app.stop_hardware()

    assert calls == ["speech.stop", "arm.cleanup", "ultrasonic.cleanup", "display.cleanup", "camera.release"]
    assert app._hardware_started is False


def test_real_display_loop_exits_promptly_when_stop_event_set(mock_rpi_hardware, monkeypatch):
    app = _import_app(mock_rpi_hardware)
    monkeypatch.setattr(app.display, "is_light_on", lambda: False)
    monkeypatch.setattr(app.display, "show_face", MagicMock())
    monkeypatch.setattr(app.ultrasonic, "get_distance_cm", lambda: 50.0)
    app._stop_event.clear()

    thread = threading.Thread(target=app._display_loop, daemon=True)
    thread.start()
    time.sleep(0.2)
    assert thread.is_alive()

    app._stop_event.set()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert app.display.show_face.called


def test_release_camera_stops_and_closes_picamera(mock_rpi_hardware):
    app = _import_app(mock_rpi_hardware)
    app._init_camera()
    camera = mock_rpi_hardware["picamera2"].Picamera2.return_value
    camera.start.assert_called_once()
    assert app.picam2 is camera

    app._release_camera()

    camera.stop.assert_called_once()
    camera.close.assert_called_once()
    assert app.picam2 is None and app.cap is None and app.use_opencv_cam is False


# ------------------------------------------------------------------ signals / shutdown


def test_sigterm_handler_exits_cleanly_and_ignores_repeated_signal(mock_rpi_hardware):
    app = _import_app(mock_rpi_hardware)
    app._stop_event.clear()

    with pytest.raises(SystemExit) as excinfo:
        app._handle_sigterm(signal.SIGTERM, None)
    assert excinfo.value.code == 0

    app._stop_event.set()  # ukončenie už prebieha
    assert app._handle_sigterm(signal.SIGTERM, None) is None


def test_install_signal_handlers_registers_sigterm(mock_rpi_hardware):
    app = _import_app(mock_rpi_hardware)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        app.install_signal_handlers()
        assert signal.getsignal(signal.SIGTERM) == app._handle_sigterm
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_main_always_stops_hardware_on_exit(mock_rpi_hardware, monkeypatch):
    app = _import_app(mock_rpi_hardware)
    order = []
    fake_flask = MagicMock()
    fake_flask.run.side_effect = SystemExit(0)  # ako po SIGTERM
    monkeypatch.setattr(app, "create_app", lambda: fake_flask)
    monkeypatch.setattr(app, "install_signal_handlers", lambda: order.append("signals"))
    monkeypatch.setattr(app.atexit, "register", lambda func: order.append("atexit"))
    monkeypatch.setattr(app, "start_hardware", lambda: order.append("start"))
    monkeypatch.setattr(app, "stop_hardware", lambda: order.append("stop"))

    with pytest.raises(SystemExit):
        app.main()

    assert order == ["signals", "atexit", "start", "stop"]
    fake_flask.run.assert_called_once_with(
        host=app.config.HTTP_HOST, port=app.config.HTTP_PORT, debug=False, threaded=True
    )


def test_perform_shutdown_stops_hardware_before_powering_off(mock_rpi_hardware, monkeypatch):
    app = _import_app(mock_rpi_hardware)
    order = []
    monkeypatch.setattr(app, "stop_hardware", lambda: order.append("stop_hardware"))
    monkeypatch.setattr(app.subprocess, "run", lambda cmd, **kwargs: order.append(tuple(cmd)))

    app._perform_shutdown()  # subprocess je nahradený: nič sa reálne nevypne

    assert order == ["stop_hardware", ("sudo", "/usr/sbin/shutdown", "-h", "now")]
