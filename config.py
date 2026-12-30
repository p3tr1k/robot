"""Centrálna konfigurácia robota: piny, PCA9685 kanály, limity kĺbov, cesty a nastavenia.

Pevné hardvérové hodnoty (piny, kanály, dorazy) sú obyčajné konštanty a nedajú sa
prepísať cez prostredie. Prepísať sa dajú iba nehardvérové nastavenia (MAC reproduktora,
ALSA zariadenie, model Gemini, HTTP server, cesty k modelom/fotkám) a to cez premenné
prostredia alebo cez súbor `.env` (premenné prostredia majú prednosť).

Modul nesmie importovať žiadny iný modul projektu ani hardvérové knižnice.
"""

import os
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
SHM_DIR = Path("/dev/shm")


def get_temp_dir(shm_dir=None) -> str:
    """Vráti '/dev/shm' (RAM), ak existuje a je zapisovateľný, inak systémový tempdir."""
    candidate = Path(shm_dir) if shm_dir is not None else SHM_DIR
    try:
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return str(candidate)
    except OSError:
        pass
    return tempfile.gettempdir()


# --------------------------------------------------------------------------- #
# Načítanie nastavení (.env + premenné prostredia)
# --------------------------------------------------------------------------- #

def read_env_file(path=None):
    """Načíta jednoduchý `.env` súbor (KEY=VALUE) do slovníka. Chýbajúci súbor = prázdny slovník."""
    env_path = Path(path) if path is not None else ENV_FILE
    values = {}
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def get_setting(name, default=None, environ=None, env_file=None):
    """Vráti hodnotu nastavenia: premenná prostredia > `.env` súbor > default."""
    env = os.environ if environ is None else environ
    value = env.get(name)
    if value is not None and value.strip():
        return value.strip()
    file_value = read_env_file(env_file).get(name)
    if file_value:
        return file_value
    return default


def _to_int(name, value):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Nastavenie {name} musí byť celé číslo, dostal som {value!r}.") from None


_DISABLED_OBSTACLE_VALUES = ("0", "0.0", "off", "false", "no", "none", "disabled")


def _to_obstacle_stop_cm(name, value):
    text = str(value).strip().lower() if value is not None else ""
    if text in _DISABLED_OBSTACLE_VALUES:
        return 0.0
    try:
        distance = float(text)
    except (TypeError, ValueError):
        raise ValueError(
            f"Nastavenie {name} musí byť číslo alebo off/false/0, dostal som {value!r}."
        ) from None
    return 0.0 if distance <= 0 else distance


def _to_path(value):
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else BASE_DIR / path


def load_settings(environ=None, env_file=None):
    """Zostaví prepísateľné nastavenia. Parametre sú pre testy; bežne sa nepoužívajú."""
    env = os.environ if environ is None else environ
    file_values = read_env_file(env_file)

    def pick(name, default):
        value = env.get(name)
        if value is not None and value.strip():
            return value.strip()
        file_value = file_values.get(name)
        if file_value:
            return file_value
        return default

    return {
        "bt_speaker_mac": pick("BT_SPEAKER_MAC", "28:37:13:57:E4:2E"),  # HUAWEI CM510
        "alsa_capture_device": pick("ALSA_CAPTURE_DEVICE", "plughw:1,0"),
        "gemini_model": pick("GEMINI_MODEL", "gemini-3-flash-preview"),
        "http_host": pick("ROBOT_HTTP_HOST", "0.0.0.0"),
        "http_port": _to_int("ROBOT_HTTP_PORT", pick("ROBOT_HTTP_PORT", "5000")),
        "piper_model": _to_path(pick("ROBOT_PIPER_MODEL", BASE_DIR / "piper" / "sk_SK-lili-medium.onnx")),
        "models_dir": _to_path(pick("ROBOT_MODELS_DIR", BASE_DIR / "models")),
        "faces_dir": _to_path(pick("ROBOT_FACES_DIR", BASE_DIR / "faces")),
        "obstacle_stop_cm": _to_obstacle_stop_cm("OBSTACLE_STOP_CM", pick("OBSTACLE_STOP_CM", "18")),
        "api_token": pick("ROBOT_API_TOKEN", ""),
    }


_SETTINGS = load_settings()

# --------------------------------------------------------------------------- #
# Prepísateľné nastavenia
# --------------------------------------------------------------------------- #

BT_SPEAKER_MAC = _SETTINGS["bt_speaker_mac"]
ALSA_CAPTURE_DEVICE = _SETTINGS["alsa_capture_device"]
GEMINI_MODEL = _SETTINGS["gemini_model"]
HTTP_HOST = _SETTINGS["http_host"]
HTTP_PORT = _SETTINGS["http_port"]
PIPER_MODEL = _SETTINGS["piper_model"]
MODELS_DIR = _SETTINGS["models_dir"]
FACES_DIR = _SETTINGS["faces_dir"]
OBSTACLE_STOP_CM = _SETTINGS["obstacle_stop_cm"]
ROBOT_API_TOKEN = _SETTINGS["api_token"]

FACE_DETECTOR_MODEL = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
FACE_RECOGNIZER_MODEL = MODELS_DIR / "face_recognition_sface_2021dec.onnx"

# --------------------------------------------------------------------------- #
# Kamera
# --------------------------------------------------------------------------- #

CAMERA_SIZE = (640, 480)  # (šírka, výška)

# --------------------------------------------------------------------------- #
# Kolesá (BCM GPIO, PWM na IN pinoch H-mostíka)
# --------------------------------------------------------------------------- #

MOTOR_PINS = {"l_in1": 23, "l_in2": 16, "r_in3": 27, "r_in4": 22}
MOTOR_PWM_FREQUENCY = 500       # Hz
MOTOR_WATCHDOG_TIMEOUT = 0.5    # s bez príkazu -> automatické zastavenie

# --------------------------------------------------------------------------- #
# Ultrazvuk HY-SRF05 (ECHO cez delič 1k + 2k)
# --------------------------------------------------------------------------- #

ULTRASONIC_TRIGGER_PIN = 5
ULTRASONIC_ECHO_PIN = 6
ULTRASONIC_ECHO_TIMEOUT = 0.03  # s
ULTRASONIC_MIN_INTERVAL = 0.06  # s minimálny akustický odstup medzi pulzmi
ULTRASONIC_POLL_INTERVAL = 0.08 # s interval merania v pozadí
ULTRASONIC_MAX_AGE = 0.5        # s maximálny vek cachovaného merania

# --------------------------------------------------------------------------- #
# 3.5" SPI displej
# --------------------------------------------------------------------------- #

DISPLAY_DC_PIN = 24
DISPLAY_RST_PIN = 25
DISPLAY_WIDTH = 480
DISPLAY_HEIGHT = 320
DISPLAY_SPI_BUS = 0
DISPLAY_SPI_DEVICE = 0
DISPLAY_SPI_SPEED_HZ = 32000000
DISPLAY_IP_CACHE_TTL = 30.0     # s cache lokálnej LAN IP

# --------------------------------------------------------------------------- #
# PCA9685 servá: kanály, pulzné rozsahy, limity a predvolené uhly
# --------------------------------------------------------------------------- #

PCA9685_CHANNELS = 16

ROTATE_CHANNEL = 8
SHOULDER_A = 10
SHOULDER_B = 11
ELBOW_CHANNEL = 12
WRIST_CHANNEL = 13
GRIP_CHANNEL = 15
PAN_CHANNEL = 0
TILT_CHANNEL = 1

SERVO_PULSE_RANGES = {
    ROTATE_CHANNEL: (800, 2550),
    SHOULDER_A: (500, 2550),
    SHOULDER_B: (500, 2550),
    ELBOW_CHANNEL: (500, 2550),
    WRIST_CHANNEL: (500, 2550),
    GRIP_CHANNEL: (500, 2500),
    PAN_CHANNEL: (500, 2500),
    TILT_CHANNEL: (500, 2500),
}

SAFE_MIN = 0
SAFE_MAX = 180

GRIP_SAFE_MIN = 80
GRIP_SAFE_MAX = 145

ELBOW_SAFE_MIN = 30
ELBOW_SAFE_MAX = 180

ROTATE_SAFE_MIN = 90
ROTATE_SAFE_MAX = 155

PAN_SAFE_MIN = 45
PAN_SAFE_MAX = 155

SHOULDER_SAFE_MIN = 10
SHOULDER_SAFE_MAX = 130

TILT_SAFE_MIN = 50
TILT_SAFE_MAX = 140

WRIST_SAFE_MIN = 0
WRIST_SAFE_MAX = 180

SERVO_LIMITS = {
    PAN_CHANNEL: (PAN_SAFE_MIN, PAN_SAFE_MAX),                      # (45, 155)
    TILT_CHANNEL: (TILT_SAFE_MIN, TILT_SAFE_MAX),                   # (50, 140)
    ROTATE_CHANNEL: (ROTATE_SAFE_MIN, ROTATE_SAFE_MAX),             # (90, 155)
    SHOULDER_A: (SHOULDER_SAFE_MIN, SHOULDER_SAFE_MAX),             # (10, 130)
    SHOULDER_B: (180 - SHOULDER_SAFE_MAX, 180 - SHOULDER_SAFE_MIN), # (50, 170)
    ELBOW_CHANNEL: (ELBOW_SAFE_MIN, ELBOW_SAFE_MAX),                # (30, 180)
    WRIST_CHANNEL: (WRIST_SAFE_MIN, WRIST_SAFE_MAX),                # (0, 180)
    GRIP_CHANNEL: (GRIP_SAFE_MIN, GRIP_SAFE_MAX),                   # (80, 145)
}

DEFAULT_ANGLES = {
    ROTATE_CHANNEL: 120,
    SHOULDER_A: 10,
    SHOULDER_B: 170,
    ELBOW_CHANNEL: 180,
    WRIST_CHANNEL: 40,
    GRIP_CHANNEL: 120,
    PAN_CHANNEL: 100,
    TILT_CHANNEL: 130,
}

# Parkovanie a ochrana predného 3.5" displeja pred nárazom zápästia (WRIST)
# Pozn.: pre WRIST_CHANNEL menší uhol = viac dohora (wrist_up uberá uhol).
PARK_WRIST_ANGLE = 40
PARK_SHOULDER_LIFT_ANGLE = 75
PARK_ROTATE_ANGLE = 120
PARK_STEP_DELAY = 0.02
PARK_FINAL_DELAY = 0.025

WRIST_DISPLAY_SAFE_MAX = 40       # max. uhol WRIST (najviac nadol) pri prechode nad displejom
SHOULDER_WRIST_GUARD_MIN = 30     # zadná hranica zóny displeja pre SHOULDER_A
SHOULDER_WRIST_GUARD_MAX = 125    # predná hranica zóny displeja pre SHOULDER_A
WRIST_GUARD_STEP_DELAY = 0.01     # pauza medzi krokmi automatického zdvihu WRIST

PARKED_SHOULDER_MAX = 20
PARKED_ELBOW_MIN = 175
PARKED_ROTATE_TOLERANCE = 3

STEP = 2
GRIP_STEP = 5

# Plynulý server-side manuálny pohyb ramena a kamery (jog loop)
MANUAL_STEP = 1                 # krok v stupňoch na jeden tik lokálnej slučky
MANUAL_STEP_DELAY = 0.025       # s medzi 1° krokmi (~40°/s, rovnaká plynulosť ako park_arm)
MANUAL_JOG_WATCHDOG = 0.25      # s bez HTTP heartbeatu z UI -> automatické zastavenie pohybu

# --------------------------------------------------------------------------- #
# Reč (Bluetooth reproduktor + Piper)
# --------------------------------------------------------------------------- #

SPEECH_DEFAULT_VOLUME = 0.50
SPEECH_MIN_VOLUME = 0.0
SPEECH_MAX_VOLUME = 1.0
SPEECH_MAX_TEXT_LENGTH = 500
SPEECH_TARGET_RATE = 48000
BT_AUTOCONNECT_INTERVAL = 10.0  # s
BT_CONNECT_TIMEOUT = 6          # s
BT_RECONNECT_MAX_BACKOFF = 120.0
BT_RECONNECT_BACKOFF_FACTOR = 2.0

# --------------------------------------------------------------------------- #
# Hlasové otázky (Gemini)
# --------------------------------------------------------------------------- #

VOICE_MIN_DURATION = 2
VOICE_MAX_DURATION = 10
VOICE_DEFAULT_DURATION = 5

# --------------------------------------------------------------------------- #
# Rozpoznávanie tvárí
# --------------------------------------------------------------------------- #

KNOWN_NAMES = ["Sofinka", "Adamko"]
FACE_COSINE_THRESHOLD = 0.363
FACE_GREET_COOLDOWN = 90.0  # s medzi pozdravmi tej istej osoby

# --------------------------------------------------------------------------- #
# Životný cyklus aplikácie
# --------------------------------------------------------------------------- #

SHUTDOWN_THREAD_JOIN_TIMEOUT = 3.0  # s na vlákno pri stop_hardware()
