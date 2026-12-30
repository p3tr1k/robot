import importlib
import io
import json
import sys
import threading
import time
import types
from unittest.mock import MagicMock

import numpy as np
import pytest


class _FakePWMDevice:
    def __init__(self, pin, frequency=500):
        self.pin = pin
        self.frequency = frequency
        self.value = 0.0
        self.closed = False

    def on(self):
        self.value = 1.0

    def off(self):
        self.value = 0.0

    def close(self):
        self.closed = True


class _FakeInputDevice:
    def __init__(self, pin, pull_up=False):
        self.pin = pin
        self.pull_up = pull_up
        self.value = 0
        self.closed = False

    def close(self):
        self.closed = True


class _FakeOutputDevice:
    def __init__(self, pin, initial_value=False):
        self.pin = pin
        self.value = 1 if initial_value else 0
        self.closed = False

    def on(self):
        self.value = 1

    def off(self):
        self.value = 0

    def close(self):
        self.closed = True


class _FakeServo:
    def __init__(self):
        self.angle = None
        self.pulse_range = None

    def set_pulse_width_range(self, min_pulse, max_pulse):
        self.pulse_range = (min_pulse, max_pulse)


class _FakeServoKit:
    def __init__(self, channels=16):
        self.servo = [_FakeServo() for _ in range(channels)]


class _FakeSpiDev:
    def __init__(self):
        self.max_speed_hz = 0
        self.mode = 0
        self.opened = False
        self.closed = False

    def open(self, bus, device):
        self.opened = True

    def writebytes(self, data):
        pass

    def writebytes2(self, data):
        pass

    def close(self):
        self.closed = True


class _FakePicamera2:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.closed = False
        self._frame = np.full((480, 640, 3), 128, dtype=np.uint8)

    def create_video_configuration(self, main=None):
        return {"main": main}

    def configure(self, cfg):
        self.cfg = cfg

    def start(self):
        self.started = True

    def capture_array(self):
        return self._frame.copy()

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


def _wire_fake_hardware(mock_rpi_hardware):
    gpiozero = mock_rpi_hardware["gpiozero"]
    motors_pwm = {}

    def make_pwm(pin, frequency=500):
        dev = _FakePWMDevice(pin, frequency=frequency)
        motors_pwm[pin] = dev
        return dev

    gpiozero.PWMOutputDevice.side_effect = make_pwm
    gpiozero.OutputDevice.side_effect = lambda pin, initial_value=False: _FakeOutputDevice(pin, initial_value)
    gpiozero.InputDevice.side_effect = lambda pin, pull_up=False: _FakeInputDevice(pin, pull_up)

    kits = []

    def make_kit(channels=16):
        kit = _FakeServoKit(channels=channels)
        kits.append(kit)
        return kit

    mock_rpi_hardware["adafruit_servokit"].ServoKit.side_effect = make_kit
    mock_rpi_hardware["spidev"].SpiDev.side_effect = _FakeSpiDev
    mock_rpi_hardware["picamera2"].Picamera2.side_effect = _FakePicamera2
    return motors_pwm, kits


def _wait_until(predicate, timeout=2.0, step=0.01):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


def test_e2e_full_lifecycle_arm_drive_obstacle_and_clean_shutdown(mock_rpi_hardware, monkeypatch):
    motors_pwm, kits = _wire_fake_hardware(mock_rpi_hardware)

    app = importlib.import_module("app")
    config = app.config
    monkeypatch.setattr(app.speech, "start_bt_autoconnect", lambda: None)
    monkeypatch.setattr(app.speech, "stop_bt_autoconnect", lambda: None)
    monkeypatch.setattr(app.face_greet, "initialize", lambda: False)
    monkeypatch.setattr(app.display, "initialize_display", lambda: False)
    monkeypatch.setattr(app.display, "show_face", lambda *a, **kw: None)
    monkeypatch.setattr(app.ultrasonic, "initialize_sensor", lambda: True)
    monkeypatch.setattr(config, "PARK_STEP_DELAY", 0.0)
    monkeypatch.setattr(config, "PARK_FINAL_DELAY", 0.0)
    monkeypatch.setattr(config, "MANUAL_STEP_DELAY", 0.005)
    monkeypatch.setattr(config, "WRIST_GUARD_STEP_DELAY", 0.0)

    # Simulovaný ultrazvuk: najprv voľná cesta, neskôr prekážka < 18 cm.
    sim_distance = {"value": 60.0}
    monkeypatch.setattr(app.ultrasonic, "get_distance_cm", lambda: sim_distance["value"])
    monkeypatch.setattr(
        app.ultrasonic,
        "is_forward_blocked",
        lambda threshold_cm=None: (
            sim_distance["value"] is not None
            and sim_distance["value"] < (config.OBSTACLE_STOP_CM if threshold_cm is None else threshold_cm)
        ),
    )

    flask_app = app.create_app()
    client = flask_app.test_client()
    threads_before = set(threading.enumerate())

    app.start_hardware()
    try:
        kit = kits[0]

        # 1. Vychýlenie ramena cez manuálny jog (arm_down + arm_stop).
        assert client.post("/command/arm_down").status_code == 200
        assert _wait_until(lambda: app.arm.current_angles[config.SHOULDER_A] > config.PARKED_SHOULDER_MAX)
        assert client.post("/command/arm_stop").status_code == 200
        assert not app.arm.is_parked()
        shoulder_angle_before_drive = kit.servo[config.SHOULDER_A].angle
        assert shoulder_angle_before_drive is not None

        # 2. Jazda pri nezaparkovanom ramene musí zlyhať (409 arm_not_parked), PWM ostáva aktívne.
        resp = client.post("/command/forward")
        assert resp.status_code == 409
        assert resp.get_json()["status"] == "arm_not_parked"
        assert kit.servo[config.SHOULDER_A].angle is not None

        # 3. Zaparkovanie ramena.
        resp = client.post("/command/park_arm")
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "success"
        assert app.arm.is_parked()

        # 4. Jazda vpred pri voľnej ceste prejde a spustí motory.
        resp = client.post("/command/forward")
        assert resp.status_code == 200
        assert app.motors._current_dir == "forward"
        assert motors_pwm[config.MOTOR_PINS["l_in1"]].value > 0
        assert motors_pwm[config.MOTOR_PINS["r_in3"]].value > 0

        # 5. Blízka prekážka (< 18 cm) okamžite zastaví pohyb vpred a zablokuje ďalší forward,
        #    ale cúvanie (backward) ostane povolené.
        sim_distance["value"] = 12.0
        assert app.motors.stop_if_forward() is True
        assert app.motors._current_dir is None
        assert all(dev.value == 0.0 for dev in motors_pwm.values())

        resp = client.post("/command/forward")
        assert resp.status_code == 409
        assert resp.get_json()["status"] == "obstacle_ahead"

        resp = client.post("/command/backward")
        assert resp.status_code == 200
        assert motors_pwm[config.MOTOR_PINS["l_in2"]].value > 0
        assert motors_pwm[config.MOTOR_PINS["r_in4"]].value > 0

        # 6. Zastavenie motorov.
        assert client.post("/command/stop").status_code == 200
        assert all(dev.value == 0.0 for dev in motors_pwm.values())
    finally:
        app.stop_hardware()

    # 7. Čisté ukončenie všetkých vlákien a uvoľnenie hardvéru.
    assert app._hardware_started is False
    leftover = [t for t in threading.enumerate() if t not in threads_before and t.is_alive()]
    assert leftover == [], f"Neukončené vlákna: {[t.name for t in leftover]}"
    assert all(dev.closed for dev in motors_pwm.values())


def test_e2e_camera_stream_face_capture_and_authenticated_voice_qa(
    mock_rpi_hardware, monkeypatch, tmp_path
):
    _wire_fake_hardware(mock_rpi_hardware)

    # Ak na ThinkPade nie je nainštalované cv2, doplníme minimálny funkčný stub.
    if "cv2" not in sys.modules:
        try:
            import cv2  # noqa: F401
        except ImportError:
            fake_cv2 = types.ModuleType("cv2")
            fake_cv2.COLOR_BGR2RGB = 4
            fake_cv2.IMWRITE_JPEG_QUALITY = 1
            fake_cv2.IMREAD_COLOR = 1
            fake_cv2.FaceRecognizerSF_FR_COSINE = 0
            fake_cv2.FONT_HERSHEY_SIMPLEX = 0
            fake_cv2.LINE_AA = 16
            fake_cv2.cvtColor = lambda img, code: img[:, :, ::-1].copy()
            fake_cv2.imencode = lambda ext, img, params=None: (True, np.frombuffer(b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9", dtype=np.uint8))
            fake_cv2.imdecode = lambda arr, flags: np.full((480, 640, 3), 128, dtype=np.uint8)
            fake_cv2.imwrite = lambda path, img: (open(path, "wb").write(b"\xff\xd8FAKE\xff\xd9") > 0)
            fake_cv2.imread = lambda path: np.full((480, 640, 3), 128, dtype=np.uint8)
            fake_cv2.putText = lambda *a, **kw: None
            fake_cv2.getTextSize = lambda *a, **kw: ((100, 20), 5)
            monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    app = importlib.import_module("app")
    config = app.config
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", "tajny-token-123")
    monkeypatch.setattr(app.face_greet, "FACES_DIR", tmp_path / "faces")
    monkeypatch.setattr(app.face_greet, "_initialized", True)
    monkeypatch.setattr(app.face_greet, "_extract_feature", lambda img: np.ones((1, 128), dtype=np.float32))
    monkeypatch.setattr(app.face_greet, "initialize", lambda: True)
    monkeypatch.setattr(app.face_greet, "identify_name", lambda frame: ("Sofinka", 0.92))
    monkeypatch.setattr(app.face_greet, "mark_greeted", lambda name: None)
    monkeypatch.setattr(app.speech, "start_bt_autoconnect", lambda: None)
    monkeypatch.setattr(app.speech, "stop_bt_autoconnect", lambda: None)
    monkeypatch.setattr(app.display, "initialize_display", lambda: False)
    monkeypatch.setattr(app.display, "show_face", lambda *a, **kw: None)
    monkeypatch.setattr(app.ultrasonic, "initialize_sensor", lambda: False)

    spoken = []
    monkeypatch.setattr(app.speech, "speak_async", lambda text, volume=None: spoken.append(text))
    monkeypatch.setattr(app.voice_qa, "_load_api_key", lambda: "test-gemini-key")
    monkeypatch.setattr(app.voice_qa, "record_audio_16k_wav", lambda duration=5: b"RIFF0000WAVEfmt ")

    captured_requests = []

    class _FakeResponse:
        def __init__(self, body):
            self._data = json.dumps(body).encode("utf-8")

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=25):
        captured_requests.append(req)
        return _FakeResponse(
            {"candidates": [{"content": {"parts": [{"text": "Ahoj Sofinka, dnes je pekne!"}]}}]}
        )

    monkeypatch.setattr(app.voice_qa.urllib.request, "urlopen", fake_urlopen)

    flask_app = app.create_app()
    client = flask_app.test_client()

    app.start_hardware()
    try:
        assert _wait_until(lambda: app.latest_frame is not None and app.latest_raw_frame is not None)

        # 1. GET /video_feed vráti platný MJPEG chunk.
        stream_resp = client.get("/video_feed", buffered=False)
        assert stream_resp.status_code == 200
        assert "multipart/x-mixed-replace" in stream_resp.content_type
        chunk = next(stream_resp.response)
        assert b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" in chunk
        assert b"\xff\xd8" in chunk
        stream_resp.close()

        # 2. Bez tokenu musia chránené endpointy vrátiť 401.
        assert client.post("/faces/capture", json={"name": "Sofinka"}).status_code == 401
        assert client.post("/voice/ask", json={"duration": 3}).status_code == 401

        headers = {"X-Robot-Token": "tajny-token-123"}

        # 3. S platným tokenom sa uloží fotka priamo z raw BGR snímky.
        cap_resp = client.post("/faces/capture", json={"name": "Sofinka"}, headers=headers)
        assert cap_resp.status_code == 200
        cap_data = cap_resp.get_json()
        assert cap_data["status"] == "success"
        assert cap_data["counts"]["Sofinka"] == 1
        saved_files = list((tmp_path / "faces" / "Sofinka").glob("*.jpg"))
        assert len(saved_files) == 1

        # 4. /voice/ask rozpozná dieťa, zavolá Gemini s x-goog-api-key (bez ?key= v URL) a spustí odpoveď.
        qa_resp = client.post("/voice/ask", json={"duration": 3}, headers=headers)
        assert qa_resp.status_code == 200
        qa_data = qa_resp.get_json()
        assert qa_data["status"] == "success"
        assert qa_data["person"] == "Sofinka"
        assert "Sofinka" in qa_data["answer"]
        assert len(captured_requests) == 1
        req = captured_requests[0]
        assert "?key=" not in req.full_url
        assert req.get_header("X-goog-api-key") == "test-gemini-key"
        assert spoken == ["Ahoj Sofinka, dnes je pekne!"]
    finally:
        app.stop_hardware()
