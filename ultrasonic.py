# /// script
# dependencies = [
#   "gpiozero",
# ]
# ///

from gpiozero import OutputDevice, InputDevice
import logging
import threading
import time

logger = logging.getLogger(__name__)

TRIGGER_PIN = 5  # Pin 29
ECHO_PIN = 6     # Pin 31 (cez odporový delič 1k + 2k)

_trig = None
_echo = None
_sensor_lock = threading.RLock()
_ECHO_TIMEOUT = 0.03  # max 30 ms čakanie (cca 5 m), nikdy nezamrzne


def initialize_sensor():
    global _trig, _echo
    with _sensor_lock:
        if _trig is not None:
            return
        try:
            _trig = OutputDevice(TRIGGER_PIN, initial_value=False)
            _echo = InputDevice(ECHO_PIN, pull_up=False)
            logger.info("Ultrazvukový senzor inicializovaný (TRIG=GPIO5, ECHO=GPIO6).")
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
