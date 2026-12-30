import sys
import types
from unittest.mock import MagicMock

import pytest

# Moduly projektu, ktoré importujú hardvérové knižnice alebo ich konfiguráciu.
PROJECT_MODULES = (
    "config",
    "arm",
    "motors",
    "ultrasonic",
    "display",
    "speech",
    "face_greet",
    "voice_qa",
    "app",
)

HARDWARE_LIBRARIES = ("adafruit_servokit", "gpiozero", "spidev", "picamera2", "piper_tts", "piper")


@pytest.fixture(autouse=True)
def fresh_project_imports(monkeypatch):
    """Každý test importuje moduly projektu odznova (žiadny stav z predošlých testov)."""
    for name in PROJECT_MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    yield


@pytest.fixture
def no_hardware_libraries(monkeypatch):
    """Simuluje stroj bez hardvérových knižníc (import skončí ImportError)."""
    for name in HARDWARE_LIBRARIES:
        monkeypatch.setitem(sys.modules, name, None)


@pytest.fixture
def mock_rpi_hardware(monkeypatch):
    """Stub Raspberry Pi hardware libraries in sys.modules for unit tests on ThinkPad."""
    created = {}

    def _register(name, module):
        monkeypatch.setitem(sys.modules, name, module)
        created[name] = module

    # adafruit_servokit
    servokit_mod = types.ModuleType("adafruit_servokit")
    servokit_mod.ServoKit = MagicMock(name="ServoKit")
    _register("adafruit_servokit", servokit_mod)

    # gpiozero
    gpiozero_mod = types.ModuleType("gpiozero")
    gpiozero_mod.OutputDevice = MagicMock(name="OutputDevice")
    gpiozero_mod.InputDevice = MagicMock(name="InputDevice")
    gpiozero_mod.PWMOutputDevice = MagicMock(name="PWMOutputDevice")
    gpiozero_mod.DistanceSensor = MagicMock(name="DistanceSensor")
    _register("gpiozero", gpiozero_mod)

    # spidev
    spidev_mod = types.ModuleType("spidev")
    spidev_mod.SpiDev = MagicMock(name="SpiDev")
    _register("spidev", spidev_mod)

    # picamera2
    picam_mod = types.ModuleType("picamera2")
    picam_mod.Picamera2 = MagicMock(name="Picamera2")
    _register("picamera2", picam_mod)

    # piper_tts
    piper_mod = types.ModuleType("piper_tts")
    piper_mod.PiperVoice = MagicMock(name="PiperVoice")
    _register("piper_tts", piper_mod)

    return created
