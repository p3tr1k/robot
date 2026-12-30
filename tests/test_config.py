import importlib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _config():
    return importlib.import_module("config")


def test_config_values_match_pre_refactor_baseline():
    """Čistý refaktor: presne tie isté piny, kanály, limity a uhly ako predtým."""
    c = _config()

    assert c.MOTOR_PINS == {"l_in1": 23, "l_in2": 16, "r_in3": 27, "r_in4": 22}
    assert c.MOTOR_PWM_FREQUENCY == 500
    assert c.MOTOR_WATCHDOG_TIMEOUT == 0.5

    assert (c.ULTRASONIC_TRIGGER_PIN, c.ULTRASONIC_ECHO_PIN, c.ULTRASONIC_ECHO_TIMEOUT) == (5, 6, 0.03)

    assert (c.DISPLAY_DC_PIN, c.DISPLAY_RST_PIN) == (24, 25)
    assert (c.DISPLAY_WIDTH, c.DISPLAY_HEIGHT) == (480, 320)
    assert (c.DISPLAY_SPI_BUS, c.DISPLAY_SPI_DEVICE, c.DISPLAY_SPI_SPEED_HZ) == (0, 0, 32000000)

    assert c.PCA9685_CHANNELS == 16
    assert (c.ROTATE_CHANNEL, c.SHOULDER_A, c.SHOULDER_B, c.ELBOW_CHANNEL) == (8, 10, 11, 12)
    assert (c.WRIST_CHANNEL, c.GRIP_CHANNEL, c.PAN_CHANNEL, c.TILT_CHANNEL) == (13, 15, 0, 1)

    assert c.SERVO_PULSE_RANGES == {
        8: (800, 2550),
        10: (500, 2550),
        11: (500, 2550),
        12: (500, 2550),
        13: (500, 2550),
        15: (500, 2500),
        0: (500, 2500),
        1: (500, 2500),
    }

    assert (c.SAFE_MIN, c.SAFE_MAX) == (0, 180)
    assert (c.GRIP_SAFE_MIN, c.GRIP_SAFE_MAX) == (80, 145)
    assert (c.ELBOW_SAFE_MIN, c.ELBOW_SAFE_MAX) == (30, 180)
    assert (c.ROTATE_SAFE_MIN, c.ROTATE_SAFE_MAX) == (90, 155)
    assert (c.PAN_SAFE_MIN, c.PAN_SAFE_MAX) == (45, 155)
    assert (c.SHOULDER_SAFE_MIN, c.SHOULDER_SAFE_MAX) == (10, 130)
    assert (c.TILT_SAFE_MIN, c.TILT_SAFE_MAX) == (50, 140)
    assert (c.WRIST_SAFE_MIN, c.WRIST_SAFE_MAX) == (0, 180)
    assert c.SERVO_LIMITS == {
        0: (45, 155),
        1: (50, 140),
        8: (90, 155),
        10: (10, 130),
        11: (50, 170),
        12: (30, 180),
        13: (0, 180),
        15: (80, 145),
    }
    assert c.DEFAULT_ANGLES == {8: 120, 10: 10, 11: 170, 12: 180, 13: 40, 15: 120, 0: 100, 1: 130}
    assert c.PARK_WRIST_ANGLE == 40
    assert c.PARK_SHOULDER_LIFT_ANGLE == 75
    assert c.PARK_ROTATE_ANGLE == 120
    assert c.WRIST_DISPLAY_SAFE_MAX == 40
    assert c.SHOULDER_WRIST_GUARD_MIN == 30
    assert c.SHOULDER_WRIST_GUARD_MAX == 125
    assert c.WRIST_GUARD_STEP_DELAY == 0.01
    assert c.PARKED_SHOULDER_MAX == 20
    assert c.PARKED_ELBOW_MIN == 175
    assert c.PARKED_ROTATE_TOLERANCE == 3
    assert (c.STEP, c.GRIP_STEP) == (2, 5)
    assert c.MANUAL_STEP == 1
    assert c.MANUAL_STEP_DELAY == 0.025
    assert c.MANUAL_JOG_WATCHDOG == 0.25

    assert c.CAMERA_SIZE == (640, 480)
    assert c.KNOWN_NAMES == ["Sofinka", "Adamko"]
    assert c.FACE_COSINE_THRESHOLD == 0.363
    assert c.FACE_GREET_COOLDOWN == 90.0
    assert c.SPEECH_DEFAULT_VOLUME == 0.50
    assert c.SPEECH_TARGET_RATE == 48000


def test_config_defaults_for_overridable_settings(tmp_path):
    c = _config()
    s = c.load_settings(environ={}, env_file=tmp_path / "missing.env")

    assert s["bt_speaker_mac"] == "28:37:13:57:E4:2E"
    assert s["alsa_capture_device"] == "plughw:1,0"
    assert s["gemini_model"] == "gemini-3-flash-preview"
    assert s["http_host"] == "0.0.0.0"
    assert s["http_port"] == 5000
    assert s["piper_model"] == c.BASE_DIR / "piper" / "sk_SK-lili-medium.onnx"
    assert s["models_dir"] == c.BASE_DIR / "models"
    assert s["faces_dir"] == c.BASE_DIR / "faces"
    assert s["api_token"] == ""
    assert c.ROBOT_API_TOKEN == ""


def test_config_paths_are_relative_to_repo_not_hardcoded():
    c = _config()
    assert c.BASE_DIR == REPO_ROOT
    assert c.ENV_FILE == REPO_ROOT / ".env"


def test_config_override_from_environment_variables(tmp_path):
    c = _config()
    s = c.load_settings(
        environ={
            "BT_SPEAKER_MAC": "AA:BB:CC:DD:EE:FF",
            "ALSA_CAPTURE_DEVICE": "plughw:2,0",
            "GEMINI_MODEL": "test-model",
            "ROBOT_HTTP_HOST": "127.0.0.1",
            "ROBOT_HTTP_PORT": "8081",
            "ROBOT_FACES_DIR": "/tmp/robot-faces",
            "ROBOT_MODELS_DIR": "my-models",
        },
        env_file=tmp_path / "missing.env",
    )
    assert s["bt_speaker_mac"] == "AA:BB:CC:DD:EE:FF"
    assert s["alsa_capture_device"] == "plughw:2,0"
    assert s["gemini_model"] == "test-model"
    assert s["http_host"] == "127.0.0.1"
    assert s["http_port"] == 8081
    assert s["faces_dir"] == Path("/tmp/robot-faces")
    assert s["models_dir"] == c.BASE_DIR / "my-models"  # relatívna cesta sa berie od koreňa projektu


def test_config_override_from_env_file_and_environment_precedence(tmp_path):
    c = _config()
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# komentár\n"
        "\n"
        'BT_SPEAKER_MAC="11:22:33:44:55:66"\n'
        "GEMINI_MODEL='file-model'\n"
        "ROBOT_HTTP_PORT=9000\n"
        "NIE_JE_PRIRADENIE\n",
        encoding="utf-8",
    )

    from_file = c.load_settings(environ={}, env_file=env_file)
    assert from_file["bt_speaker_mac"] == "11:22:33:44:55:66"
    assert from_file["gemini_model"] == "file-model"
    assert from_file["http_port"] == 9000

    # Premenné prostredia majú prednosť pred .env súborom.
    mixed = c.load_settings(environ={"GEMINI_MODEL": "env-model"}, env_file=env_file)
    assert mixed["gemini_model"] == "env-model"
    assert mixed["bt_speaker_mac"] == "11:22:33:44:55:66"


def test_get_setting_precedence_and_blank_values(tmp_path):
    c = _config()
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=from-file\nEMPTY=\n", encoding="utf-8")

    assert c.get_setting("GEMINI_API_KEY", "x", environ={"GEMINI_API_KEY": "from-env"}, env_file=env_file) == "from-env"
    assert c.get_setting("GEMINI_API_KEY", "x", environ={}, env_file=env_file) == "from-file"
    assert c.get_setting("GEMINI_API_KEY", "x", environ={"GEMINI_API_KEY": "   "}, env_file=env_file) == "from-file"
    assert c.get_setting("EMPTY", "dflt", environ={}, env_file=env_file) == "dflt"
    assert c.get_setting("MISSING", "dflt", environ={}, env_file=env_file) == "dflt"
    assert c.get_setting("MISSING", environ={}, env_file=tmp_path / "nope.env") is None


def test_invalid_port_raises_clear_error(tmp_path):
    c = _config()
    with pytest.raises(ValueError, match="ROBOT_HTTP_PORT"):
        c.load_settings(environ={"ROBOT_HTTP_PORT": "abc"}, env_file=tmp_path / "missing.env")


def test_module_constants_pick_up_environment_at_import(monkeypatch):
    monkeypatch.setenv("BT_SPEAKER_MAC", "AA:AA:AA:AA:AA:AA")
    monkeypatch.setenv("ROBOT_HTTP_PORT", "5055")
    c = _config()
    assert c.BT_SPEAKER_MAC == "AA:AA:AA:AA:AA:AA"
    assert c.HTTP_PORT == 5055

    speech = importlib.import_module("speech")
    assert speech.BT_SPEAKER_MAC == "AA:AA:AA:AA:AA:AA"


def test_voice_qa_reads_api_key_dynamically_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    voice_qa = importlib.import_module("voice_qa")
    env_file = tmp_path / ".env"
    monkeypatch.setattr(voice_qa, "ENV_FILE", env_file)

    assert voice_qa._load_api_key() == ""
    env_file.write_text("GEMINI_API_KEY=abc123\n", encoding="utf-8")
    assert voice_qa._load_api_key() == "abc123"  # bez reštartu, ako doteraz
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    assert voice_qa._load_api_key() == "from-env"


def test_config_api_token_override_env_and_env_file(tmp_path):
    c = _config()
    env_file = tmp_path / ".env"
    env_file.write_text("ROBOT_API_TOKEN=token-from-file\n", encoding="utf-8")

    assert c.load_settings(environ={}, env_file=env_file)["api_token"] == "token-from-file"
    assert (
        c.load_settings(environ={"ROBOT_API_TOKEN": "token-from-env"}, env_file=env_file)["api_token"]
        == "token-from-env"
    )
    assert c.load_settings(environ={"ROBOT_API_TOKEN": "   "}, env_file=env_file)["api_token"] == "token-from-file"


def test_get_temp_dir_prefers_writable_shm_and_falls_back(tmp_path, monkeypatch):
    import tempfile

    c = _config()
    shm = tmp_path / "shm"
    shm.mkdir()
    assert c.get_temp_dir(shm_dir=shm) == str(shm)

    missing = tmp_path / "does-not-exist"
    assert c.get_temp_dir(shm_dir=missing) == tempfile.gettempdir()

    monkeypatch.setattr(c.os, "access", lambda *_args, **_kwargs: False)
    assert c.get_temp_dir(shm_dir=shm) == tempfile.gettempdir()


def test_step6_config_constants():
    c = _config()
    assert c.SPEECH_MAX_TEXT_LENGTH == 500
    assert c.SPEECH_MIN_VOLUME == 0.0
    assert c.SPEECH_MAX_VOLUME == 1.0
    assert c.BT_CONNECT_TIMEOUT == 6
    assert c.BT_RECONNECT_MAX_BACKOFF == 120.0
    assert c.BT_RECONNECT_BACKOFF_FACTOR == 2.0
    assert c.VOICE_MIN_DURATION == 2
    assert c.VOICE_MAX_DURATION == 10
    assert c.VOICE_DEFAULT_DURATION == 5
