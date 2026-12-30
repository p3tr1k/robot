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
_cache_lock = threading.Lock()
_stop_event = threading.Event()
_poll_thread = None

_cached_distance = None
_cached_at = None
_last_measure_end = None
_obstacle_callback = None

_ECHO_TIMEOUT = config.ULTRASONIC_ECHO_TIMEOUT  # max 30 ms čakanie (cca 5 m), nikdy nezamrzne


def initialize_sensor():
    global _trig, _echo, _poll_thread
    with _sensor_lock:
        if _trig is not None:
            return
        trig = None
        echo = None
        try:
            if OutputDevice is None or InputDevice is None:
                raise RuntimeError("knižnica gpiozero nie je nainštalovaná")
            trig = OutputDevice(TRIGGER_PIN, initial_value=False)
            echo = InputDevice(ECHO_PIN, pull_up=False)
            _trig = trig
            _echo = echo
            _stop_event.clear()
            thread = threading.Thread(target=_poll_loop, daemon=True, name="ultrasonic-poll")
            _poll_thread = thread
            thread.start()
            logger.info(f"Ultrazvukový senzor inicializovaný (TRIG=GPIO{TRIGGER_PIN}, ECHO=GPIO{ECHO_PIN}).")
        except Exception as e:
            for dev in (trig, echo):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            _trig = None
            _echo = None
            _poll_thread = None
            logger.error(f"Chyba pri inicializácii ultrazvuku: {e}")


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
        if _stop_event.is_set() or time.monotonic() > deadline:
            return None
        time.sleep(0.00002)
    t_start = time.monotonic()

    deadline = t_start + _ECHO_TIMEOUT
    while _echo.value == 1:
        if _stop_event.is_set() or time.monotonic() > deadline:
            return None
        time.sleep(0.00002)
    t_end = time.monotonic()

    dist = (t_end - t_start) * 17150.0
    if 1.0 <= dist <= 400.0:
        return round(dist, 1)
    return None


def measure_once():
    """Vykoná jedno meranie (s rešpektovaním minimálneho akustického odstupu) a aktualizuje cache."""
    global _cached_distance, _cached_at, _last_measure_end
    with _sensor_lock:
        if _trig is None or _echo is None:
            return None
        with _cache_lock:
            if _last_measure_end is not None and (time.monotonic() - _last_measure_end) < config.ULTRASONIC_MIN_INTERVAL:
                return _get_cached_distance_locked()
        try:
            dist = _single_read_cm()
        except Exception as e:
            logger.error(f"Chyba pri čítaní ultrazvuku: {e}")
            dist = None
        finished_at = time.monotonic()
        with _cache_lock:
            _last_measure_end = finished_at
            _cached_distance = dist
            _cached_at = finished_at if dist is not None else None
            cb = _obstacle_callback

    if cb is not None and is_forward_blocked():
        try:
            cb()
        except Exception as e:
            logger.error(f"Chyba v callbacku pre prekážku: {e}")
    return dist


def _poll_loop():
    while not _stop_event.is_set():
        measure_once()
        interval = max(config.ULTRASONIC_MIN_INTERVAL, config.ULTRASONIC_POLL_INTERVAL)
        _stop_event.wait(interval)


def _get_cached_distance_locked():
    if _cached_distance is None or _cached_at is None:
        return None
    if (time.monotonic() - _cached_at) > config.ULTRASONIC_MAX_AGE:
        return None
    return _cached_distance


def get_distance_cm():
    """Neblokujúce O(1) čítanie poslednej čerstvej vzdialenosti v cm z cache alebo None."""
    with _cache_lock:
        return _get_cached_distance_locked()


def set_obstacle_callback(callback):
    """Registruje callback volaný mimo zámkov, keď meranie deteguje prekážku vpred."""
    global _obstacle_callback
    with _cache_lock:
        _obstacle_callback = callback


def get_obstacle_threshold_cm() -> float:
    """Dynamicky vráti prah automatickej brzdy vpred (0.0 = vypnuté)."""
    value = config.OBSTACLE_STOP_CM
    if value is None or value <= 0:
        return 0.0
    return float(value)


def is_forward_blocked() -> bool:
    """Vráti True, ak je brzda zapnutá a posledné čerstvé meranie je pod prahom."""
    threshold = get_obstacle_threshold_cm()
    if threshold <= 0.0:
        return False
    dist = get_distance_cm()
    return dist is not None and dist < threshold


def cleanup():
    global _trig, _echo, _poll_thread, _cached_distance, _cached_at, _last_measure_end, _obstacle_callback
    _stop_event.set()
    with _sensor_lock:
        thread = _poll_thread
        _poll_thread = None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.0)
    with _sensor_lock:
        for dev in (_trig, _echo):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        _trig = None
        _echo = None
    with _cache_lock:
        _cached_distance = None
        _cached_at = None
        _last_measure_end = None
        _obstacle_callback = None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    initialize_sensor()
    try:
        while True:
            print(f"Vzdialenosť: {get_distance_cm()} cm")
            time.sleep(0.3)
    except KeyboardInterrupt:
        cleanup()
