import importlib
import socket
import threading
import time
from unittest.mock import MagicMock

import pytest


class FakePin:
    def __init__(self, pin, **kwargs):
        self.pin = pin
        self.kwargs = kwargs
        self.value = 0.0
        self.closed = False

    def on(self):
        self.value = 1.0

    def off(self):
        self.value = 0.0

    def close(self):
        self.closed = True


class FakeSpiNoWriteBytes2:
    def __init__(self):
        self.max_speed_hz = 0
        self.mode = 0
        self.closed = False
        self.writebytes_calls = []

    def open(self, bus, device):
        pass

    def writebytes(self, data):
        self.writebytes_calls.append(len(data))

    def close(self):
        self.closed = True


# ------------------------------------------------------------------ config parsing


@pytest.mark.parametrize("raw", ["0", "0.0", "off", "OFF", "false", "No", "none", "disabled", "-5"])
def test_config_obstacle_stop_cm_disabled_values(tmp_path, raw):
    config = importlib.import_module("config")
    s = config.load_settings(environ={"OBSTACLE_STOP_CM": raw}, env_file=tmp_path / "missing.env")
    assert s["obstacle_stop_cm"] == 0.0


def test_config_obstacle_stop_cm_from_env_file_and_invalid(tmp_path):
    config = importlib.import_module("config")
    env_file = tmp_path / ".env"
    env_file.write_text("OBSTACLE_STOP_CM=off\n", encoding="utf-8")
    assert config.load_settings(environ={}, env_file=env_file)["obstacle_stop_cm"] == 0.0

    env_file.write_text("OBSTACLE_STOP_CM=22.5\n", encoding="utf-8")
    assert config.load_settings(environ={}, env_file=env_file)["obstacle_stop_cm"] == 22.5

    with pytest.raises(ValueError, match="OBSTACLE_STOP_CM"):
        config.load_settings(environ={"OBSTACLE_STOP_CM": "bl bl"}, env_file=tmp_path / "missing.env")


# ------------------------------------------------------------------ ultrasonic cache & polling


def test_ultrasonic_min_interval_and_shared_cache_across_threads(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    ultrasonic = importlib.import_module("ultrasonic")

    monkeypatch.setattr(config, "ULTRASONIC_MIN_INTERVAL", 0.06)
    monkeypatch.setattr(config, "ULTRASONIC_MAX_AGE", 0.5)

    trig, echo = FakePin(5), FakePin(6)
    ultrasonic._trig = trig
    ultrasonic._echo = echo
    ultrasonic._stop_event.clear()

    calls = []
    calls_lock = threading.Lock()

    def fake_single_read():
        with calls_lock:
            calls.append(time.monotonic())
        return 25.4

    monkeypatch.setattr(ultrasonic, "_single_read_cm", fake_single_read)
    try:
        results = []
        threads = [threading.Thread(target=lambda: results.append(ultrasonic.measure_once())) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=1.0)

        assert len(calls) == 1
        assert results == [25.4] * 5
        assert ultrasonic.get_distance_cm() == 25.4

        # Po uplynutí intervalu sa meria znova
        time.sleep(0.07)
        assert ultrasonic.measure_once() == 25.4
        assert len(calls) == 2
    finally:
        ultrasonic.cleanup()


def test_ultrasonic_background_thread_start_and_cleanup(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    ultrasonic = importlib.import_module("ultrasonic")
    gpiozero = mock_rpi_hardware["gpiozero"]

    trig, echo = FakePin(5), FakePin(6)
    gpiozero.OutputDevice.side_effect = lambda pin, **kwargs: trig
    gpiozero.InputDevice.side_effect = lambda pin, **kwargs: echo

    monkeypatch.setattr(config, "ULTRASONIC_MIN_INTERVAL", 0.02)
    monkeypatch.setattr(config, "ULTRASONIC_POLL_INTERVAL", 0.02)
    measured = threading.Event()

    def fake_single_read():
        measured.set()
        return 31.2

    monkeypatch.setattr(ultrasonic, "_single_read_cm", fake_single_read)
    try:
        ultrasonic.initialize_sensor()
        assert ultrasonic._poll_thread is not None
        assert ultrasonic._poll_thread.daemon is True
        assert measured.wait(timeout=1.0)
        assert ultrasonic.get_distance_cm() == 31.2
    finally:
        ultrasonic.cleanup()

    assert ultrasonic._poll_thread is None
    assert trig.closed and echo.closed
    assert ultrasonic.get_distance_cm() is None


def test_ultrasonic_stale_and_none_do_not_block(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    ultrasonic = importlib.import_module("ultrasonic")
    monkeypatch.setattr(config, "OBSTACLE_STOP_CM", 18.0)
    monkeypatch.setattr(config, "ULTRASONIC_MAX_AGE", 0.1)

    try:
        ultrasonic._cached_distance = None
        ultrasonic._cached_at = None
        assert ultrasonic.is_forward_blocked() is False

        ultrasonic._cached_distance = 10.0
        ultrasonic._cached_at = time.monotonic() - 0.2  # zastarané
        assert ultrasonic.get_distance_cm() is None
        assert ultrasonic.is_forward_blocked() is False

        ultrasonic._cached_distance = 10.0
        ultrasonic._cached_at = time.monotonic()
        assert ultrasonic.is_forward_blocked() is True

        monkeypatch.setattr(config, "OBSTACLE_STOP_CM", 0.0)
        assert ultrasonic.is_forward_blocked() is False
    finally:
        ultrasonic.cleanup()


# ------------------------------------------------------------------ brzda vpred (app + motors + ultrasonic)


def test_obstacle_brake_blocks_forward_only_and_allows_other_dirs(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    arm = importlib.import_module("arm")
    motors = importlib.import_module("motors")
    ultrasonic = importlib.import_module("ultrasonic")
    app = importlib.import_module("app")

    pins = []
    mock_rpi_hardware["gpiozero"].PWMOutputDevice.side_effect = lambda pin, frequency: (
        pins.append(FakePin(pin, frequency=frequency)) or pins[-1]
    )
    monkeypatch.setattr(motors.time, "sleep", lambda s: None)
    monkeypatch.setattr(arm, "is_parking", lambda: False)
    monkeypatch.setattr(arm, "is_parked", lambda: True)
    monkeypatch.setattr(config, "OBSTACLE_STOP_CM", 18.0)

    motors.initialize_motors()
    client = app.create_app().test_client()
    try:
        # Čerstvých 12 cm -> blokuje forward (409), povolí backward/left/right (200)
        ultrasonic._cached_distance = 12.0
        ultrasonic._cached_at = time.monotonic()

        resp = client.post("/command/forward")
        assert resp.status_code == 409
        body = resp.get_json()
        assert body["status"] == "obstacle_ahead"
        assert body["distance_cm"] == 12.0
        assert motors.is_moving() is False

        for allowed in ("backward", "left", "right"):
            r = client.post(f"/command/{allowed}")
            assert r.status_code == 200
            assert motors.get_direction() == allowed
            motors.stop()

        # Vypnutie cez OBSTACLE_STOP_CM = 0 povolí aj forward
        monkeypatch.setattr(config, "OBSTACLE_STOP_CM", 0.0)
        assert client.post("/command/forward").status_code == 200
        assert motors.get_direction() == "forward"
    finally:
        motors.cleanup()
        ultrasonic.cleanup()


def test_proactive_obstacle_callback_stops_only_forward(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    motors = importlib.import_module("motors")
    ultrasonic = importlib.import_module("ultrasonic")

    pins = []
    mock_rpi_hardware["gpiozero"].PWMOutputDevice.side_effect = lambda pin, frequency: (
        pins.append(FakePin(pin, frequency=frequency)) or pins[-1]
    )
    monkeypatch.setattr(motors.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "OBSTACLE_STOP_CM", 18.0)
    monkeypatch.setattr(config, "ULTRASONIC_MIN_INTERVAL", 0.0)

    motors.initialize_motors()
    ultrasonic._trig = FakePin(5)
    ultrasonic._echo = FakePin(6)
    ultrasonic.set_obstacle_callback(motors.stop_if_forward)
    monkeypatch.setattr(ultrasonic, "_single_read_cm", lambda: 10.0)

    try:
        # Jazda vpred -> callback ju zastaví
        motors.forward(1.0)
        assert motors.get_direction() == "forward"
        ultrasonic.measure_once()
        assert motors.is_moving() is False
        assert motors.get_direction() is None
        assert all(p.value == 0.0 for p in pins)

        # Iné smery nesmie zastaviť
        for direction_fn, name in ((motors.backward, "backward"), (motors.left, "left"), (motors.right, "right")):
            direction_fn(1.0)
            assert motors.get_direction() == name
            ultrasonic.measure_once()
            assert motors.get_direction() == name
            motors.stop()
    finally:
        motors.cleanup()
        ultrasonic.cleanup()


# ------------------------------------------------------------------ display IP detection & cache


def test_display_detect_lan_ip_filters_vpn_and_prefers_wlan0_then_eth0(mock_rpi_hardware, monkeypatch):
    display = importlib.import_module("display")

    monkeypatch.setattr(
        display,
        "_list_interface_ipv4s",
        lambda: [
            ("lo", "127.0.0.1"),
            ("nordlynx", "10.5.0.2"),
            ("tun0", "10.8.0.6"),
            ("docker0", "172.17.0.1"),
            ("eth0", "192.168.1.20"),
            ("wlan0", "192.168.1.30"),
        ],
    )
    assert display._detect_lan_ip() == "192.168.1.30"

    monkeypatch.setattr(
        display,
        "_list_interface_ipv4s",
        lambda: [
            ("lo", "127.0.0.1"),
            ("tailscale0", "100.64.0.1"),
            ("wlan0", "169.254.1.2"),
            ("eth0", "192.168.1.20"),
        ],
    )
    assert display._detect_lan_ip() == "192.168.1.20"

    monkeypatch.setattr(
        display,
        "_list_interface_ipv4s",
        lambda: [("lo", "127.0.0.1"), ("nordlynx", "10.5.0.2"), ("wg0", "10.0.0.2")],
    )
    assert display._detect_lan_ip() == "offline"


def test_display_get_ip_caches_for_30s_and_never_connects_to_8_8_8_8(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    display = importlib.import_module("display")
    display._reset_ip_cache()

    calls = {"count": 0}

    def fake_detect():
        calls["count"] += 1
        return f"192.168.1.{calls['count']}"

    def forbid_connect(self, addr):
        raise AssertionError(f"socket.connect({addr!r}) nesmie byť volaný")

    now = [100.0]
    monkeypatch.setattr(socket.socket, "connect", forbid_connect)
    monkeypatch.setattr(display, "_detect_lan_ip", fake_detect)
    monkeypatch.setattr(display.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(config, "DISPLAY_IP_CACHE_TTL", 30.0)

    try:
        assert display._get_ip() == "192.168.1.1"
        now[0] = 129.0
        assert display._get_ip() == "192.168.1.1"
        assert calls["count"] == 1

        now[0] = 131.0
        assert display._get_ip() == "192.168.1.2"
        assert calls["count"] == 2
    finally:
        display._reset_ip_cache()


# ------------------------------------------------------------------ display writebytes2 & races


def test_display_push_uses_writebytes2_and_falls_back_to_chunked_writebytes(mock_rpi_hardware, monkeypatch):
    display = importlib.import_module("display")
    dc = FakePin(24)
    display._dc = dc
    display._initialized = True
    raw = bytes(range(256)) * 40  # 10240 B (> 4096 B)

    # 1) writebytes2 k dispozícii
    spi_fast = MagicMock(name="spi_fast")
    display._spi = spi_fast
    with display._lock:
        display._push_raw_locked(raw)
    spi_fast.writebytes2.assert_called_once_with(raw)

    # 2) bez writebytes2 -> chunkovaný writebytes po max 4096 B
    spi_slow = FakeSpiNoWriteBytes2()
    display._spi = spi_slow
    with display._lock:
        display._push_raw_locked(raw)
    assert spi_slow.writebytes_calls[-3:] == [4096, 4096, 2048]

    display._spi = None
    display._dc = None
    display._initialized = False


def test_display_show_face_does_not_overwrite_light_on_race(mock_rpi_hardware, monkeypatch):
    display = importlib.import_module("display")
    dc = FakePin(24)
    spi = MagicMock(name="spi")
    display._dc = dc
    display._spi = spi
    display._initialized = True
    display._light_on = False

    def flip_light_during_get_ip():
        display.toggle_light()
        return "192.168.1.10"

    monkeypatch.setattr(display, "_get_ip", flip_light_during_get_ip)
    try:
        display.show_face(distance_cm=50.0)
        assert display.is_light_on() is True
        # Jediný zápis frame buffera cez writebytes2 je biele svietidlo z toggle_light()
        assert spi.writebytes2.call_count == 1
        sent_raw = spi.writebytes2.call_args.args[0]
        assert set(sent_raw) == {255}
    finally:
        display.cleanup()


def test_display_show_face_vs_cleanup_race_writes_nothing_after_close(mock_rpi_hardware, monkeypatch):
    display = importlib.import_module("display")
    dc = FakePin(24)
    rst = FakePin(25)
    closed = {"flag": False}
    writes_after_close = []

    class TrackingSpi:
        def writebytes(self, data):
            if closed["flag"]:
                writes_after_close.append("writebytes")

        def writebytes2(self, data):
            if closed["flag"]:
                writes_after_close.append("writebytes2")

        def close(self):
            closed["flag"] = True

    display._dc = dc
    display._rst = rst
    display._spi = TrackingSpi()
    display._initialized = True
    display._light_on = False

    def cleanup_during_get_ip():
        display.cleanup()
        return "192.168.1.10"

    monkeypatch.setattr(display, "_get_ip", cleanup_during_get_ip)

    # Nesmú vzniknúť výnimky ani zápis po spi.close()
    display.show_face(distance_cm=50.0)
    assert closed["flag"] is True
    assert writes_after_close == []
    assert display._initialized is False
    assert display._spi is None


def test_display_show_face_uses_high_contrast_pure_black_background(mock_rpi_hardware, monkeypatch):
    display = importlib.import_module("display")
    dc = FakePin(24)
    spi = MagicMock(name="spi")
    display._dc = dc
    display._spi = spi
    display._initialized = True
    display._light_on = False
    monkeypatch.setattr(display, "_get_ip", lambda: "192.168.1.10")

    try:
        # Normálny režim: čisté čierne pozadie (0, 0, 0) + plná sýta cyan (0, 255, 255)
        display.show_face(distance_cm=50.0)
        normal_raw = spi.writebytes2.call_args.args[0]
        assert normal_raw[:3] == bytes((0, 0, 0))
        assert bytes((0, 255, 255)) in normal_raw
        assert bytes((255, 255, 255)) in normal_raw

        # Alert režim (< 20 cm): čisté čierne pozadie + sýta červená (255, 30, 30) a žltá (255, 255, 0)
        display.show_face(distance_cm=10.0)
        alert_raw = spi.writebytes2.call_args.args[0]
        assert alert_raw[:3] == bytes((0, 0, 0))
        assert bytes((255, 30, 30)) in alert_raw
        assert bytes((255, 255, 0)) in alert_raw
    finally:
        display.cleanup()
