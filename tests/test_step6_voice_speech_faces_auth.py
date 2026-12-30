import io
import json
import logging
import subprocess
import tempfile
import threading
import time
import urllib.error
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import app as app_module
import config
import face_greet
import speech
import voice_qa


def _make_fake_48k_stereo_wav(path: Path, frames: int = 24000) -> None:
    samples = np.full((frames, 2), 100000, dtype=np.int32)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(4)
        wf.setframerate(48000)
        wf.writeframes(samples.tobytes())


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeDetector:
    def __init__(self, faces):
        self.faces = faces
        self.last_input_size = None

    def setInputSize(self, size):
        self.last_input_size = size

    def detect(self, _img):
        return 1, self.faces


class _FakeRecognizer:
    def __init__(self, score_by_face_x):
        self.score_by_face_x = score_by_face_x
        self.aligned_x = []

    def alignCrop(self, _img, face):
        self.aligned_x.append(float(face[0]))
        return np.array([float(face[0])], dtype=np.float32)

    def feature(self, aligned):
        return aligned.copy()

    def match(self, feat, ref, _metric):
        if float(ref[0]) == 1.0:
            return float(self.score_by_face_x.get(float(feat[0]), 0.0))
        return 0.0


def _make_fake_cv2(*, imdecode_raises=False):
    def _imdecode(_arr, _flags):
        if imdecode_raises:
            raise AssertionError("cv2.imdecode nesmie byť volané pre raw BGR ndarray")
        return np.zeros((48, 64, 3), dtype=np.uint8)

    def _imencode(_ext, _img, _params=None):
        return True, np.frombuffer(b"\xff\xd8FAKEJPEG\xff\xd9", dtype=np.uint8)

    def _imwrite(_path, _img):
        return True

    return SimpleNamespace(
        IMREAD_COLOR=1,
        IMWRITE_JPEG_QUALITY=1,
        FaceRecognizerSF_FR_COSINE=0,
        imdecode=_imdecode,
        imencode=_imencode,
        imwrite=_imwrite,
    )


def _client():
    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    return flask_app.test_client()


# --------------------------------------------------------------------------- #
# voice_qa.py
# --------------------------------------------------------------------------- #


def test_ask_gemini_sends_key_in_header_not_url(monkeypatch):
    captured = {}
    secret = "SUPER_SECRET_GEMINI_KEY_123"
    monkeypatch.setattr(voice_qa, "_load_api_key", lambda: secret)

    def fake_urlopen(req, timeout=25):
        captured["url"] = req.full_url
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        captured["timeout"] = timeout
        return _FakeHTTPResponse(
            {"candidates": [{"content": {"parts": [{"text": "Ahoj *kamarát*!"}]}}]}
        )

    monkeypatch.setattr(voice_qa.urllib.request, "urlopen", fake_urlopen)

    answer, err = voice_qa.ask_gemini(b"WAVDATA", jpeg_bytes=b"JPGDATA", person_name="Sofinka")
    assert err is None
    assert answer == "Ahoj kamarát!"
    assert "?key=" not in captured["url"]
    assert secret not in captured["url"]
    assert captured["headers"].get("x-goog-api-key") == secret


def test_ask_gemini_redacts_api_key_on_exceptions(monkeypatch, caplog):
    secret = "LEAK_TEST_KEY_98765"
    monkeypatch.setattr(voice_qa, "_load_api_key", lambda: secret)

    def fake_urlopen_exc(_req, timeout=25):
        raise RuntimeError(f"boom with {secret} in message")

    monkeypatch.setattr(voice_qa.urllib.request, "urlopen", fake_urlopen_exc)
    with caplog.at_level(logging.ERROR):
        answer, err = voice_qa.ask_gemini(b"WAVDATA")
    assert answer is None
    assert secret not in err
    assert "***" in err
    assert secret not in caplog.text

    caplog.clear()

    def fake_urlopen_http(_req, timeout=25):
        raise urllib.error.HTTPError(
            url="https://example.invalid",
            code=403,
            msg="Forbidden",
            hdrs=None,
            fp=io.BytesIO(f"invalid key {secret}".encode("utf-8")),
        )

    monkeypatch.setattr(voice_qa.urllib.request, "urlopen", fake_urlopen_http)
    with caplog.at_level(logging.ERROR):
        answer, err = voice_qa.ask_gemini(b"WAVDATA")
    assert answer is None
    assert err == "Chyba Gemini API (403)."
    assert secret not in caplog.text
    assert "***" in caplog.text


@pytest.mark.parametrize("raw,expected", [(2, 2), (5, 5), (10, 10), ("5", 5), (5.0, 5)])
def test_validate_duration_valid(raw, expected):
    assert voice_qa.validate_duration(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["abc", "", 0, 1, 11, -2, True, False, None, float("nan"), float("inf"), 5.5, []],
)
def test_validate_duration_invalid(raw):
    with pytest.raises(ValueError):
        voice_qa.validate_duration(raw)


def test_record_audio_uses_config_temp_dir_and_cleans_up(tmp_path, monkeypatch):
    temp_dir = tmp_path / "ram_tmp"
    temp_dir.mkdir()
    monkeypatch.setattr(config, "get_temp_dir", lambda: str(temp_dir))

    created = []
    real_ntf = tempfile.NamedTemporaryFile

    def spy_ntf(*args, **kwargs):
        f = real_ntf(*args, **kwargs)
        created.append((Path(f.name), kwargs.get("dir")))
        return f

    monkeypatch.setattr(voice_qa.tempfile, "NamedTemporaryFile", spy_ntf)

    def fake_run_ok(cmd, **_kwargs):
        out_path = Path(cmd[-1])
        _make_fake_48k_stereo_wav(out_path)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(voice_qa.subprocess, "run", fake_run_ok)
    wav_bytes = voice_qa.record_audio_16k_wav(duration=3)
    assert wav_bytes.startswith(b"RIFF")
    assert len(created) == 2
    assert all(d == str(temp_dir) for _, d in created)
    assert all(not p.exists() for p, _ in created)

    # Cleanup aj pri chybe arecord
    created.clear()

    def fake_run_fail(_cmd, **_kwargs):
        return SimpleNamespace(returncode=1, stderr="mic failed")

    monkeypatch.setattr(voice_qa.subprocess, "run", fake_run_fail)
    with pytest.raises(RuntimeError, match="arecord zlyhal"):
        voice_qa.record_audio_16k_wav(duration=3)
    assert len(created) == 2
    assert all(not p.exists() for p, _ in created)


def test_listen_and_answer_prefers_frame_bgr_and_encodes_jpeg_when_missing(monkeypatch):
    monkeypatch.setattr(voice_qa, "_load_api_key", lambda: "k")
    monkeypatch.setattr(voice_qa, "HAS_CV2", True)
    monkeypatch.setattr(voice_qa, "cv2", _make_fake_cv2())
    monkeypatch.setattr(voice_qa, "record_audio_16k_wav", lambda duration: b"WAV")
    monkeypatch.setattr(speech, "speak_async", lambda _text: None)
    monkeypatch.setattr(face_greet, "mark_greeted", lambda _name: None)

    seen = {}

    def fake_identify(inp):
        seen["face_input"] = inp
        return "Adamko", 0.9

    def fake_ask(_wav, jpeg_bytes=None, person_name=None):
        seen["jpeg_bytes"] = jpeg_bytes
        seen["person_name"] = person_name
        return "Ahoj Adamko!", None

    monkeypatch.setattr(face_greet, "identify_name", fake_identify)
    monkeypatch.setattr(voice_qa, "ask_gemini", fake_ask)

    raw_bgr = np.zeros((24, 32, 3), dtype=np.uint8)
    ok, person, answer, msg = voice_qa.listen_and_answer(duration=2, jpeg_bytes=None, frame_bgr=raw_bgr)
    assert ok is True
    assert person == "Adamko"
    assert answer == "Ahoj Adamko!"
    assert msg == "OK"
    assert seen["face_input"] is raw_bgr
    assert seen["jpeg_bytes"] == b"\xff\xd8FAKEJPEG\xff\xd9"


# --------------------------------------------------------------------------- #
# speech.py
# --------------------------------------------------------------------------- #


def test_speech_synthesize_passes_double_dash_separator(monkeypatch):
    monkeypatch.setattr(speech, "_get_voice", lambda: None)
    captured = {}

    def fake_run(cmd, **_kwargs):
        captured["cmd"] = cmd
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(speech.subprocess, "run", fake_run)
    speech._synthesize("-v en --help", "/tmp/out.wav")
    assert captured["cmd"] == ["espeak-ng", "-v", "sk", "-s", "145", "-w", "/tmp/out.wav", "--", "-v en --help"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"text": "   "},
        {"text": 123},
        {"text": "a" * (config.SPEECH_MAX_TEXT_LENGTH + 1)},
        {"text": "Ahoj", "volume": -0.1},
        {"text": "Ahoj", "volume": 1.1},
        {"text": "Ahoj", "volume": True},
        {"text": "Ahoj", "volume": None},
        {"text": "Ahoj", "volume": "hlasno"},
        ["not", "a", "dict"],
    ],
)
def test_speak_endpoint_rejects_invalid_requests(monkeypatch, payload):
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", "")
    called = []
    monkeypatch.setattr(speech, "speak_async", lambda *a, **kw: called.append((a, kw)))

    resp = _client().post("/speak", json=payload)
    assert resp.status_code == 400
    assert called == []


def test_speak_endpoint_accepts_valid_request(monkeypatch):
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", "")
    called = []
    monkeypatch.setattr(speech, "speak_async", lambda text, volume=None: called.append((text, volume)))

    resp = _client().post("/speak", json={"text": "  Ahoj svet  ", "volume": 0.75})
    assert resp.status_code == 200
    assert called == [("Ahoj svet", 0.75)]


def test_bt_backoff_progression_and_reset():
    delay = 10.0
    seq = []
    for _ in range(5):
        delay = speech._next_bt_backoff(delay, 10.0, succeeded=False, max_backoff=120.0, factor=2.0)
        seq.append(delay)
    assert seq == [20.0, 40.0, 80.0, 120.0, 120.0]

    reset = speech._next_bt_backoff(delay, 10.0, succeeded=True, max_backoff=120.0, factor=2.0)
    assert reset == 10.0


def test_ensure_bt_connected_nonblocking_when_lock_held(monkeypatch):
    monkeypatch.setattr(speech, "is_bt_connected", lambda: False)
    monkeypatch.setattr(speech, "_bt_connected", False)

    speech._bt_lock.acquire()
    try:
        start = time.monotonic()
        result = speech.ensure_bt_connected()
        elapsed = time.monotonic() - start
    finally:
        speech._bt_lock.release()

    assert result is False
    assert elapsed < 0.05


def test_speech_temp_files_use_config_temp_dir_and_cleanup(tmp_path, monkeypatch):
    temp_dir = tmp_path / "speech_ram"
    temp_dir.mkdir()
    monkeypatch.setattr(config, "get_temp_dir", lambda: str(temp_dir))
    monkeypatch.setattr(speech, "ensure_bt_connected", lambda: True)

    created = []
    real_ntf = tempfile.NamedTemporaryFile

    def spy_ntf(*args, **kwargs):
        f = real_ntf(*args, **kwargs)
        created.append((Path(f.name), kwargs.get("dir")))
        return f

    monkeypatch.setattr(speech.tempfile, "NamedTemporaryFile", spy_ntf)
    monkeypatch.setattr(speech, "_synthesize", lambda _text, out_wav: Path(out_wav).write_bytes(b"RAW"))
    monkeypatch.setattr(speech, "_prepare_bt_wav", lambda _src, dst, _vol: Path(dst).write_bytes(b"BT"))
    monkeypatch.setattr(speech.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0))

    assert speech.speak("Ahoj", volume=0.5) is True
    assert len(created) == 2
    assert all(d == str(temp_dir) for _, d in created)
    assert all(not p.exists() for p, _ in created)


# --------------------------------------------------------------------------- #
# face_greet.py + app.py raw frame sharing
# --------------------------------------------------------------------------- #


def _setup_fake_face_greet(monkeypatch, tmp_path, *, faces, score_by_face_x, imdecode_raises=True):
    monkeypatch.setattr(face_greet, "HAS_CV2", True)
    monkeypatch.setattr(face_greet, "cv2", _make_fake_cv2(imdecode_raises=imdecode_raises))
    monkeypatch.setattr(face_greet, "np", np)
    monkeypatch.setattr(face_greet, "_initialized", True)
    monkeypatch.setattr(face_greet, "_detector", _FakeDetector(faces))
    monkeypatch.setattr(face_greet, "_recognizer", _FakeRecognizer(score_by_face_x))
    monkeypatch.setattr(face_greet, "_known_embeddings", {"Sofinka": [np.array([1.0], dtype=np.float32)]})
    monkeypatch.setattr(face_greet, "_last_greeted", {})
    monkeypatch.setattr(face_greet, "FACES_DIR", tmp_path / "faces")


def test_face_greet_raw_bgr_skips_imdecode_selects_largest_and_respects_cooldown(monkeypatch, tmp_path):
    # Menšia tvár x=10 (plocha 100), väčšia tvár x=20 (plocha 400)
    faces = [
        np.array([10, 0, 10, 10], dtype=np.float32),
        np.array([20, 0, 20, 20], dtype=np.float32),
    ]
    _setup_fake_face_greet(
        monkeypatch,
        tmp_path,
        faces=faces,
        score_by_face_x={10.0: 0.1, 20.0: 0.9},
        imdecode_raises=True,
    )
    greeted = []
    monkeypatch.setattr(speech, "speak_async", lambda phrase: greeted.append(phrase))

    raw = np.zeros((48, 64, 3), dtype=np.uint8)
    name, score = face_greet.identify_name(raw)
    assert name == "Sofinka"
    assert score == pytest.approx(0.9)

    assert face_greet.process_frame(raw) == "Sofinka"
    assert face_greet.process_frame(raw) is None  # GREET_COOLDOWN
    assert len(greeted) == 1

    ok, msg, counts = face_greet.save_face_photo("Sofinka", raw)
    assert ok is True
    assert "Sofinka" in msg
    assert isinstance(counts, dict)


def test_face_greet_jpeg_backward_compatibility_and_alias(monkeypatch, tmp_path):
    faces = [np.array([20, 0, 20, 20], dtype=np.float32)]
    _setup_fake_face_greet(
        monkeypatch,
        tmp_path,
        faces=faces,
        score_by_face_x={20.0: 0.85},
        imdecode_raises=False,
    )
    assert face_greet.process_jpeg is face_greet.process_frame
    name, score = face_greet.identify_name(b"\xff\xd8JPEG\xff\xd9")
    assert name == "Sofinka"
    assert score == pytest.approx(0.85)


def test_app_routes_pass_latest_raw_frame(monkeypatch):
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", "")
    raw = np.zeros((10, 10, 3), dtype=np.uint8)
    jpeg = b"\xff\xd8JPEG\xff\xd9"

    with app_module.frame_lock:
        old_raw = app_module.latest_raw_frame
        old_frame = app_module.latest_frame
        app_module.latest_raw_frame = raw
        app_module.latest_frame = jpeg

    seen = {}
    monkeypatch.setattr(
        face_greet,
        "save_face_photo",
        lambda name, frame: (seen.update(capture=(name, frame)) or (True, "OK", {"Sofinka": 1})),
    )
    monkeypatch.setattr(
        voice_qa,
        "listen_and_answer",
        lambda duration=5, jpeg_bytes=None, frame_bgr=None: (
            seen.update(voice=(duration, jpeg_bytes, frame_bgr)) or (True, "Sofinka", "Ahoj!", "OK")
        ),
    )

    try:
        client = _client()
        r1 = client.post("/faces/capture", json={"name": "Sofinka"})
        assert r1.status_code == 200
        assert seen["capture"][0] == "Sofinka"
        assert seen["capture"][1] is raw

        r2 = client.post("/voice/ask", json={"duration": 5})
        assert r2.status_code == 200
        assert seen["voice"][0] == 5
        assert seen["voice"][1] == jpeg
        assert seen["voice"][2] is raw
    finally:
        with app_module.frame_lock:
            app_module.latest_raw_frame = old_raw
            app_module.latest_frame = old_frame


@pytest.mark.parametrize("payload", [{"duration": "abc"}, {"duration": 0}, {"duration": 1}, {"duration": 11}, {"duration": -2}, {"duration": True}, {"duration": None}, ["bad"]])
def test_voice_ask_rejects_invalid_duration(monkeypatch, payload):
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", "")
    called = []
    monkeypatch.setattr(voice_qa, "listen_and_answer", lambda **kw: called.append(kw))

    resp = _client().post("/voice/ask", json=payload)
    assert resp.status_code == 400
    assert called == []


# --------------------------------------------------------------------------- #
# Optional ROBOT_API_TOKEN
# --------------------------------------------------------------------------- #


def test_optional_api_token_disabled_allows_sensitive_endpoints(monkeypatch):
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", "")
    monkeypatch.setattr(speech, "speak_async", lambda *_a, **_kw: None)
    resp = _client().post("/speak", json={"text": "Ahoj"})
    assert resp.status_code == 200


def test_optional_api_token_protects_four_sensitive_endpoints(monkeypatch):
    token = "tajny-token-123"
    monkeypatch.setattr(config, "ROBOT_API_TOKEN", token)

    effects = []
    monkeypatch.setattr(threading, "Timer", lambda *_a, **_kw: SimpleNamespace(start=lambda: effects.append("shutdown")))
    monkeypatch.setattr(speech, "speak_async", lambda *_a, **_kw: effects.append("speak"))
    monkeypatch.setattr(
        face_greet,
        "save_face_photo",
        lambda *_a, **_kw: (effects.append("capture") or (True, "OK", {})),
    )
    monkeypatch.setattr(
        voice_qa,
        "listen_and_answer",
        lambda **_kw: (effects.append("voice") or (True, None, "Ahoj", "OK")),
    )
    monkeypatch.setattr(app_module.ultrasonic, "get_distance_cm", lambda: 42.0)
    monkeypatch.setattr(face_greet, "get_counts", lambda: {"Sofinka": 0, "Adamko": 0})
    monkeypatch.setattr(app_module.arm, "stop_manual_move", lambda: None)

    client = _client()
    sensitive = [
        ("/shutdown", {}),
        ("/speak", {"text": "Ahoj"}),
        ("/faces/capture", {"name": "Sofinka"}),
        ("/voice/ask", {"duration": 5}),
    ]

    # Missing, wrong, and diacritics token -> 401 with zero side effects
    for path, body in sensitive:
        assert client.post(path, json=body).status_code == 401
        assert client.post(path, json=body, headers={"X-Robot-Token": "wrong"}).status_code == 401
        assert client.post(path, json=body, headers={"X-Robot-Token": "čžýáíé"}).status_code == 401
    assert effects == []

    # Correct token -> 200
    good_headers = {"X-Robot-Token": token}
    for path, body in sensitive:
        assert client.post(path, json=body, headers=good_headers).status_code == 200
    assert effects == ["shutdown", "speak", "capture", "voice"]

    # Non-sensitive endpoints stay open
    assert client.get("/distance").status_code == 200
    assert client.get("/faces/status").status_code == 200
    assert client.post("/command/arm_stop").status_code == 200
