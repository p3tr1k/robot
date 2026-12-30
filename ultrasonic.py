try:
    from gpiozero import OutputDevice, InputDevice
except ImportError:  # knižnica nie je k dispozícii (napr. vývoj na ThinkPade)
    OutputDevice = None
    InputDevice = None
import logging
import threading
import time

import config

logger = logging.getLogger(__name__)

TRIGGER_PIN = config.ULTRASONIC_TRIGGER_PIN  # Pin 29
ECHO_PIN = config.ULTRASONIC_ECHO_PIN        # Pin 31 (cez odporový delič 1k + 2k)

_trig = None
_echo = None
_sensor_lock = threading.RLock()
_ECHO_TIMEOUT = config.ULTRASONIC_ECHO_TIMEOUT  # max 30 ms čakanie (cca 5 m), nikdy nezamrzne


def initialize_sensor():
    global _trig, _echo
    with _sensor_lock:
        if _trig is not None:
            return
        try:
            if OutputDevice is None or InputDevice is None:
                raise RuntimeError("knižnica gpiozero nie je nainštalovaná")
            _trig = OutputDevice(TRIGGER_PIN, initial_value=False)
            _echo = InputDevice(ECHO_PIN, pull_up=False)
            logger.info(f"Ultrazvukový senzor inicializovaný (TRIG=GPIO{TRIGGER_PIN}, ECHO=GPIO{ECHO_PIN}).")
        except Exception as e:
            logger.error(f"Chyba pri inicializácii ultrazvuku: {e}")
            _trig = None
            _echo = None


def _single_read_cm():
    if _trig is None or _echo is None:
        return None
    _trig.off()
    time.sleep(0.000002)
    _trig.on()
    time.sleep(0.00001)
    _trig.off()

    deadline = time.monotonic() + _ECHO_TIMEOUT
    while _echo.value == 0:
        if time.monotonic() > deadline:
            return None
    t_start = time.monotonic()

    deadline = t_start + _ECHO_TIMEOUT
    while _echo.value == 1:
        if time.monotonic() > deadline:
            return None
    t_end = time.monotonic()

    dist = (t_end - t_start) * 17150.0
    if 1.0 <= dist <= 400.0:
        return round(dist, 1)
    return None


def get_distance_cm():
    """Vráti nameranú vzdialenosť v cm (neblokujúce, max ~30 ms) alebo None."""
    with _sensor_lock:
        try:
            return _single_read_cm()
        except Exception as e:
            logger.error(f"Chyba pri čítaní ultrazvuku: {e}")
            return None


def cleanup():
    global _trig, _echo
    with _sensor_lock:
        for dev in (_trig, _echo):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        _trig = None
        _echo = None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    initialize_sensor()
    try:
        while True:
            print(f"Vzdialenosť: {get_distance_cm()} cm")
            time.sleep(0.3)
    except KeyboardInterrupt:
        cleanup()
