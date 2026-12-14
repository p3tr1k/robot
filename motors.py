# /// script
# dependencies = [
#   "gpiozero",
# ]
# ///

from gpiozero import PWMOutputDevice
import logging
import threading
import time

logger = logging.getLogger(__name__)

# Definícia pinov (BCM) - PWM priamo na IN pinoch funguje bez úpravy hardvéru
l_in1 = None
l_in2 = None
r_in3 = None
r_in4 = None

_motor_lock = threading.RLock()
_watchdog_timer = None
WATCHDOG_TIMEOUT = 0.5  # sekúnd bez príkazu -> automatické zastavenie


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
            l_in1 = PWMOutputDevice(23)
            l_in2 = PWMOutputDevice(24)
            r_in3 = PWMOutputDevice(27)
            r_in4 = PWMOutputDevice(22)
            logger.info("Motory inicializované s PWM a 0.5s bezpečnostným watchdogom.")
        except Exception as e:
            logger.error(f"Chyba pri inicializácii motorov: {e}")


def _clamp_speed(speed):
    """Prevedie rýchlosť (0.0-1.0 alebo 0-100) na rozsah 0.0-1.0."""
    val = float(speed)
    if val > 1.0:
        val = val / 100.0
    return max(0.0, min(1.0, val))


def _set_drive(l1, l2, r3, r4, speed=1.0):
    s = _clamp_speed(speed)
    with _motor_lock:
        if l_in1:
            l_in1.value = s if l1 else 0.0
            l_in2.value = s if l2 else 0.0
        if r_in3:
            r_in3.value = s if r3 else 0.0
            r_in4.value = s if r4 else 0.0
        _reset_watchdog()


def forward(speed=1.0):
    _set_drive(True, False, True, False, speed)


def backward(speed=1.0):
    _set_drive(False, True, False, True, speed)


def left(speed=1.0):
    _set_drive(False, True, True, False, speed)


def right(speed=1.0):
    _set_drive(True, False, False, True, speed)


def stop():
    with _motor_lock:
        _cancel_watchdog()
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
