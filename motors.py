try:
    from gpiozero import PWMOutputDevice
except ImportError:  # knižnica nie je k dispozícii (napr. vývoj na ThinkPade)
    PWMOutputDevice = None
import logging
import threading
import time

import config

logger = logging.getLogger(__name__)

# Definícia pinov (BCM) - PWM priamo na IN pinoch (500 Hz pre plynulejší chod)
l_in1 = None
l_in2 = None
r_in3 = None
r_in4 = None

_motor_lock = threading.RLock()
_watchdog_timer = None
_current_dir = None
_current_speed = 0.0
WATCHDOG_TIMEOUT = config.MOTOR_WATCHDOG_TIMEOUT  # sekúnd bez príkazu -> automatické zastavenie
PWM_FREQUENCY = config.MOTOR_PWM_FREQUENCY        # Hz (frekvencia spínania PWM, nie rýchlosť)


def _cancel_watchdog():
    global _watchdog_timer
    if _watchdog_timer is not None:
        _watchdog_timer.cancel()
        _watchdog_timer = None


def _reset_watchdog():
    global _watchdog_timer
    _cancel_watchdog()
    _watchdog_timer = threading.Timer(WATCHDOG_TIMEOUT, stop)
    _watchdog_timer.daemon = True
    _watchdog_timer.start()


def initialize_motors():
    global l_in1, l_in2, r_in3, r_in4
    with _motor_lock:
        if l_in1 is not None:
            return
        try:
            if PWMOutputDevice is None:
                raise RuntimeError("knižnica gpiozero nie je nainštalovaná")
            pins = config.MOTOR_PINS
            l_in1 = PWMOutputDevice(pins["l_in1"], frequency=PWM_FREQUENCY)
            l_in2 = PWMOutputDevice(pins["l_in2"], frequency=PWM_FREQUENCY)
            r_in3 = PWMOutputDevice(pins["r_in3"], frequency=PWM_FREQUENCY)
            r_in4 = PWMOutputDevice(pins["r_in4"], frequency=PWM_FREQUENCY)
            logger.info("Motory inicializované (PWM 500 Hz + 0.5s watchdog).")
        except Exception as e:
            logger.error(f"Chyba pri inicializácii motorov: {e}")


def _clamp_speed(speed):
    """Prevedie rýchlosť (0.0-1.0 alebo 0-100) na rozsah 0.0-1.0."""
    val = float(speed)
    if val > 1.0:
        val = val / 100.0
    return max(0.0, min(1.0, val))


def _apply_pins(l1, l2, r3, r4, speed_val):
    if l_in1:
        l_in1.value = speed_val if l1 else 0.0
        l_in2.value = speed_val if l2 else 0.0
    if r_in3:
        r_in3.value = speed_val if r3 else 0.0
        r_in4.value = speed_val if r4 else 0.0


def _set_drive(direction_name, l1, l2, r3, r4, speed=1.0, soft_start=True):
    global _current_dir, _current_speed
    target_speed = _clamp_speed(speed)

    with _motor_lock:
        # Krátka pauza pri zmene smeru, aby nevznikol prúdový náraz z reverzu
        if _current_dir is not None and _current_dir != direction_name:
            _apply_pins(False, False, False, False, 0.0)
            _current_speed = 0.0
            time.sleep(0.04)

        # Plynulý rozbeh pri štarte z nuly (zmenší prúdovú špičku na batérii)
        if soft_start and _current_speed == 0.0 and target_speed > 0.35:
            for factor in (0.4, 0.7, 1.0):
                _apply_pins(l1, l2, r3, r4, target_speed * factor)
                time.sleep(0.03)
        else:
            _apply_pins(l1, l2, r3, r4, target_speed)

        _current_dir = direction_name
        _current_speed = target_speed
        _reset_watchdog()


def forward(speed=1.0):
    _set_drive("forward", True, False, True, False, speed, soft_start=True)


def backward(speed=1.0):
    _set_drive("backward", False, True, False, True, speed, soft_start=True)


def left(speed=1.0):
    # Otáčanie ide vždy na plný výkon (100 %), aby sa kolesá nezasekávali trením
    _set_drive("left", False, True, True, False, 1.0, soft_start=True)


def right(speed=1.0):
    # Otáčanie ide vždy na plný výkon (100 %), aby sa kolesá nezasekávali trením
    _set_drive("right", True, False, False, True, 1.0, soft_start=True)


def stop():
    global _current_dir, _current_speed
    with _motor_lock:
        _cancel_watchdog()
        _current_dir = None
        _current_speed = 0.0
        if l_in1:
            l_in1.off()
            l_in2.off()
        if r_in3:
            r_in3.off()
            r_in4.off()


def cleanup():
    global l_in1, l_in2, r_in3, r_in4
    stop()
    with _motor_lock:
        for dev in (l_in1, l_in2, r_in3, r_in4):
            if dev is not None:
                dev.close()
        l_in1 = l_in2 = r_in3 = r_in4 = None
