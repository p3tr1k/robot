# /// script
# dependencies = [
#   "gpiozero",
# ]
# ///

from gpiozero import DistanceSensor
import logging
import threading
import time

logger = logging.getLogger(__name__)

TRIGGER_PIN = 5  # Pin 29
ECHO_PIN = 6     # Pin 31 (cez odporový delič 1k + 2k)

_sensor = None
_sensor_lock = threading.RLock()


def initialize_sensor():
    global _sensor
    with _sensor_lock:
        if _sensor is not None:
            return
        try:
            _sensor = DistanceSensor(echo=ECHO_PIN, trigger=TRIGGER_PIN, max_distance=4.0)
            logger.info("Ultrazvukový senzor inicializovaný (TRIG=GPIO5, ECHO=GPIO6).")
        except Exception as e:
            logger.error(f"Chyba pri inicializácii ultrazvuku: {e}")
            _sensor = None


def get_distance_cm():
    """Vráti nameranú vzdialenosť v cm (zaokrúhlenú na 1 desatinné miesto) alebo None."""
    with _sensor_lock:
        if _sensor is None:
            return None
        try:
            return round(_sensor.distance * 100.0, 1)
        except Exception as e:
            logger.error(f"Chyba pri čítaní ultrazvuku: {e}")
            return None


def cleanup():
    global _sensor
    with _sensor_lock:
        if _sensor is not None:
            try:
                _sensor.close()
            except Exception as e:
                logger.error(f"Chyba pri zatváraní ultrazvuku: {e}")
            _sensor = None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    initialize_sensor()
    try:
        while True:
            dist = get_distance_cm()
            print(f"Vzdialenosť: {dist} cm")
            time.sleep(0.3)
    except KeyboardInterrupt:
        cleanup()
