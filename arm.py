try:
    from adafruit_servokit import ServoKit
except ImportError:  # knižnica nie je k dispozícii (napr. vývoj na ThinkPade)
    ServoKit = None
import time
import logging
import threading

import config
from config import (
    ROTATE_CHANNEL,
    SHOULDER_A,
    SHOULDER_B,
    ELBOW_CHANNEL,
    WRIST_CHANNEL,
    GRIP_CHANNEL,
    PAN_CHANNEL,
    TILT_CHANNEL,
    SAFE_MIN,
    SAFE_MAX,
    GRIP_SAFE_MIN,
    GRIP_SAFE_MAX,
    ELBOW_SAFE_MIN,
    ELBOW_SAFE_MAX,
    ROTATE_SAFE_MIN,
    ROTATE_SAFE_MAX,
    PAN_SAFE_MIN,
    PAN_SAFE_MAX,
    STEP,
    GRIP_STEP,
)

logger = logging.getLogger(__name__)

# Singleton inštancia pre celého robota. Vytvorí ju až initialize_arm() (nie pri importe).
kit = None


def _create_kit():
    """Vytvorí ServoKit a nastaví pulzné rozsahy serv. Pri zlyhaní vráti None."""
    if ServoKit is None:
        logger.error("Nepodarilo sa inicializovať ServoKit: knižnica adafruit_servokit nie je nainštalovaná.")
        return None
    try:
        new_kit = ServoKit(channels=config.PCA9685_CHANNELS)
        for channel, (min_pulse, max_pulse) in config.SERVO_PULSE_RANGES.items():
            new_kit.servo[channel].set_pulse_width_range(min_pulse, max_pulse)
        return new_kit
    except Exception as e:
        logger.error(f"Nepodarilo sa inicializovať ServoKit: {e}")
        return None


# Predvolené (stredové/oddychové) uhly
default_angles = dict(config.DEFAULT_ANGLES)

# Pamäť poslednej polohy (aby sme po release nezačínali vždy od 90)
current_angles = default_angles.copy()
_kit_lock = threading.RLock()
_park_lock = threading.Lock()
_park_abort = threading.Event()
_active_channels = set()
_grip_token = 0
_cam_token = 0
_release_token = 0


def clamp_angle(channel, angle):
    """Oreže uhol podľa per-kanálového limitu v config.SERVO_LIMITS aj globálneho SAFE_MIN/MAX."""
    low, high = config.SERVO_LIMITS.get(channel, (SAFE_MIN, SAFE_MAX))
    return max(SAFE_MIN, min(SAFE_MAX, max(low, min(high, angle))))


def _set_servo_locked(channel, angle):
    """Zapíše orezaný uhol do serva a zaznamená aktívny kanál. Vyžaduje držanie _kit_lock a kit != None."""
    safe_angle = clamp_angle(channel, angle)
    kit.servo[channel].angle = safe_angle
    current_angles[channel] = safe_angle
    _active_channels.add(channel)
    return safe_angle


def move_servo(channel, angle):
    """
    Nastaví servo na uhol s automatickým strážením per-kanálových bezpečných limitov.
    """
    with _kit_lock:
        if not kit:
            return
        _set_servo_locked(channel, angle)


def move_shoulder(angle) -> bool:
    """
    Ovláda obe ramenové servá naraz (jedno invertovane) pod jedným zámkom.
    Pri pohybe ramena dozadu cez zónu predného displeja najprv nadvihne zápästie (WRIST).
    Vráti True, ak bol pohyb ramena zapísaný; False pri chýbajúcom kite alebo prerušení cez release_servos().
    """
    with _kit_lock:
        if not kit:
            return False
        curr_s = current_angles.get(SHOULDER_A, default_angles[SHOULDER_A])
        curr_w = current_angles.get(WRIST_CHANNEL, default_angles[WRIST_CHANNEL])
        safe_a = clamp_angle(SHOULDER_A, angle)
        token = _release_token

    needs_wrist_lift = (
        safe_a < curr_s
        and safe_a <= config.SHOULDER_WRIST_GUARD_MAX
        and curr_s > config.SHOULDER_WRIST_GUARD_MIN
        and curr_w > config.WRIST_DISPLAY_SAFE_MAX
    )

    if needs_wrist_lift:
        target_w = clamp_angle(WRIST_CHANNEL, config.WRIST_DISPLAY_SAFE_MAX)
        while True:
            with _kit_lock:
                if not kit or _release_token != token:
                    return False
                w = current_angles.get(WRIST_CHANNEL, default_angles[WRIST_CHANNEL])
                if w <= target_w:
                    break
                next_w = max(target_w, w - STEP)
                _set_servo_locked(WRIST_CHANNEL, next_w)
            if next_w > target_w and config.WRIST_GUARD_STEP_DELAY > 0:
                time.sleep(config.WRIST_GUARD_STEP_DELAY)

    with _kit_lock:
        if not kit or _release_token != token:
            return False
        _set_servo_locked(SHOULDER_A, safe_a)
        _set_servo_locked(SHOULDER_B, 180 - safe_a)
        return True


def initialize_arm():
    global kit
    with _kit_lock:
        if kit is None:
            kit = _create_kit()
        # Zabezpečíme, že po štarte (alebo reštarte aplikácie) sa do serv neposiela žiadny "duch" PWM signál,
        # ktorý by ich mohol držať v napätí a prehrievať, kým užívateľ nevydá prvý príkaz.
        logger.info("Inicializujem rameno: Vypínam všetky PWM signály (Release).")
        release_servos()


def _cancel_timers():
    """Zruší čakajúce časovače (gripper/kamera) a zneplatní ich tokeny."""
    global grip_timer, cam_timer, _grip_token, _cam_token
    with _kit_lock:
        _grip_token += 1
        _cam_token += 1
        for timer in (grip_timer, cam_timer):
            if timer is not None:
                timer.cancel()
        grip_timer = None
        cam_timer = None


def release_servos():
    global _release_token
    with _kit_lock:
        _release_token += 1
        _cancel_timers()
        if not kit:
            _active_channels.clear()
            return
        logger.info("Uvoľňujem všetky servá (vypínam PWM)...")
        for i in range(config.PCA9685_CHANNELS):
            try:
                kit.servo[i].angle = None
                time.sleep(0.005)  # Malá pauza pre zbernicu
            except Exception as e:
                logger.error(f"Chyba pri uvoľňovaní kanálu {i}: {e}")
        _active_channels.clear()

        # Odhad pádu ramena po vypnutí serv (Workaround pre gravitáciu)
        shoulder = current_angles.get(SHOULDER_A, default_angles[SHOULDER_A])
        if shoulder > 105:
            current_angles[SHOULDER_A] = config.SHOULDER_SAFE_MAX
            current_angles[SHOULDER_B] = 180 - config.SHOULDER_SAFE_MAX
            logger.info("Rameno uvoľnené. Odhad polohy: Padlo dopredu (%s°).", config.SHOULDER_SAFE_MAX)
        elif shoulder < 75:
            current_angles[SHOULDER_A] = config.SHOULDER_SAFE_MIN
            current_angles[SHOULDER_B] = 180 - config.SHOULDER_SAFE_MIN
            logger.info("Rameno uvoľnené. Odhad polohy: Padlo dozadu (%s°).", config.SHOULDER_SAFE_MIN)
        else:
            logger.info("Rameno uvoľnené. Odhad polohy: Zostalo stáť kolmo.")


def release_servos_if_active():
    """Zruší časovače a uvoľní servá iba ak je aktívny nejaký PWM kanál."""
    with _kit_lock:
        _cancel_timers()
        if not kit or not _active_channels:
            return False
        release_servos()
        return True


def rotate_left():
    curr = current_angles.get(ROTATE_CHANNEL, default_angles[ROTATE_CHANNEL])
    safe_angle = max(ROTATE_SAFE_MIN, curr - STEP)
    move_servo(ROTATE_CHANNEL, safe_angle)


def rotate_right():
    curr = current_angles.get(ROTATE_CHANNEL, default_angles[ROTATE_CHANNEL])
    safe_angle = min(ROTATE_SAFE_MAX, curr + STEP)
    move_servo(ROTATE_CHANNEL, safe_angle)


def arm_up():
    curr_shoulder = current_angles.get(SHOULDER_A, default_angles[SHOULDER_A])
    if not move_shoulder(curr_shoulder - STEP):  # Po výmene serv ide uhol pre UP nadol (smerom k 0)
        return

    # Pridanie pohybu lakťa (inverzne k ramenu pre udržanie roviny)
    curr_elbow = current_angles.get(ELBOW_CHANNEL, default_angles[ELBOW_CHANNEL])
    safe_elbow = min(ELBOW_SAFE_MAX, curr_elbow + STEP)
    move_servo(ELBOW_CHANNEL, safe_elbow)


def arm_down():
    curr_shoulder = current_angles.get(SHOULDER_A, default_angles[SHOULDER_A])
    if not move_shoulder(curr_shoulder + STEP):  # Po výmene serv ide uhol pre DOWN nahor (smerom k 180)
        return

    # Pridanie pohybu lakťa (inverzne k ramenu pre udržanie roviny)
    curr_elbow = current_angles.get(ELBOW_CHANNEL, default_angles[ELBOW_CHANNEL])
    safe_elbow = max(ELBOW_SAFE_MIN, curr_elbow - STEP)
    move_servo(ELBOW_CHANNEL, safe_elbow)


def elbow_up():
    curr = current_angles.get(ELBOW_CHANNEL, default_angles[ELBOW_CHANNEL])
    safe_angle = max(ELBOW_SAFE_MIN, curr - STEP) # Zamedzenie prejdenia za limit
    move_servo(ELBOW_CHANNEL, safe_angle)


def elbow_down():
    curr = current_angles.get(ELBOW_CHANNEL, default_angles[ELBOW_CHANNEL])
    safe_angle = min(ELBOW_SAFE_MAX, curr + STEP) # Zamedzenie prejdenia za limit
    move_servo(ELBOW_CHANNEL, safe_angle)


def wrist_up():
    curr = current_angles.get(WRIST_CHANNEL, default_angles[WRIST_CHANNEL])
    safe_angle = max(config.WRIST_SAFE_MIN, curr - STEP)
    move_servo(WRIST_CHANNEL, safe_angle)


def wrist_down():
    curr = current_angles.get(WRIST_CHANNEL, default_angles[WRIST_CHANNEL])
    safe_angle = min(config.WRIST_SAFE_MAX, curr + STEP)
    move_servo(WRIST_CHANNEL, safe_angle)


grip_timer = None


def _auto_release_gripper(token=None):
    global grip_timer
    try:
        with _kit_lock:
            if not kit or (token is not None and token != _grip_token):
                return
            kit.servo[GRIP_CHANNEL].angle = None
            _active_channels.discard(GRIP_CHANNEL)
            grip_timer = None
        logger.info("Gripper automaticky uvoľnený (PWM vypnuté).")
    except Exception as e:
        logger.error(f"Chyba pri automatickom uvoľňovaní grippera: {e}")


def schedule_gripper_release(delay=0.5):
    global grip_timer, _grip_token
    with _kit_lock:
        if grip_timer:
            grip_timer.cancel()
        _grip_token += 1
        timer = threading.Timer(delay, _auto_release_gripper, args=(_grip_token,))
        timer.daemon = True
        grip_timer = timer
        timer.start()


def grip_open():
    # Na tvrdo skok pre maximálny krútiaci moment, obmedzený na bezpečný limit 80, aby sa neprevrátil mechanizmus
    move_servo(GRIP_CHANNEL, GRIP_SAFE_MIN)
    schedule_gripper_release(0.5) # Rýchle uvoľnenie po otvorení


def grip_close():
    # Na tvrdo skok do zatvorenej polohy s maximálnou silou
    move_servo(GRIP_CHANNEL, GRIP_SAFE_MAX)
    schedule_gripper_release(10.0) # Drží pozíciu 10 sekúnd po pustení tlačidla, aby udržal predmet


cam_timer = None


def _auto_release_camera(token=None):
    global cam_timer
    try:
        with _kit_lock:
            if not kit or (token is not None and token != _cam_token):
                return
            kit.servo[PAN_CHANNEL].angle = None
            kit.servo[TILT_CHANNEL].angle = None
            _active_channels.discard(PAN_CHANNEL)
            _active_channels.discard(TILT_CHANNEL)
            cam_timer = None
        logger.info("Servá kamery automaticky uvoľnené proti traseniu.")
    except Exception as e:
        logger.error(f"Chyba pri uvoľňovaní kamery: {e}")


def schedule_camera_release(delay=0.3):
    global cam_timer, _cam_token
    with _kit_lock:
        if cam_timer:
            cam_timer.cancel()
        _cam_token += 1
        timer = threading.Timer(delay, _auto_release_camera, args=(_cam_token,))
        timer.daemon = True
        cam_timer = timer
        timer.start()


# Proxy funkcie pre kameru (aby sme nemuseli prepisovať app.py)
def cam_left():
    curr = current_angles.get(PAN_CHANNEL, default_angles[PAN_CHANNEL])
    safe_angle = min(PAN_SAFE_MAX, curr + STEP)
    move_servo(PAN_CHANNEL, safe_angle)
    schedule_camera_release()


def cam_right():
    curr = current_angles.get(PAN_CHANNEL, default_angles[PAN_CHANNEL])
    safe_angle = max(PAN_SAFE_MIN, curr - STEP)
    move_servo(PAN_CHANNEL, safe_angle)
    schedule_camera_release()


def cam_up():
    curr = current_angles.get(TILT_CHANNEL, default_angles[TILT_CHANNEL])
    move_servo(TILT_CHANNEL, curr - STEP)
    schedule_camera_release()


def cam_down():
    curr = current_angles.get(TILT_CHANNEL, default_angles[TILT_CHANNEL])
    move_servo(TILT_CHANNEL, curr + STEP)
    schedule_camera_release()


def cam_center():
    move_servo(PAN_CHANNEL, default_angles[PAN_CHANNEL])
    move_servo(TILT_CHANNEL, default_angles[TILT_CHANNEL])
    schedule_camera_release()


def is_parking() -> bool:
    """Vráti True, ak práve beží sekvencia parkovania ramena."""
    return _park_lock.locked()


def _is_in_parked_zone() -> bool:
    with _kit_lock:
        shoulder = current_angles.get(SHOULDER_A, default_angles[SHOULDER_A])
        elbow = current_angles.get(ELBOW_CHANNEL, default_angles[ELBOW_CHANNEL])
        rotate = current_angles.get(ROTATE_CHANNEL, default_angles[ROTATE_CHANNEL])
    return (
        shoulder <= config.PARKED_SHOULDER_MAX
        and elbow >= config.PARKED_ELBOW_MIN
        and abs(rotate - config.PARK_ROTATE_ANGLE) <= config.PARKED_ROTATE_TOLERANCE
    )


def is_parked() -> bool:
    """Vráti True, ak rameno neparkuje a nachádza sa v bezpečnej zaparkovanej zóne."""
    return (not is_parking()) and _is_in_parked_zone()


def abort_park():
    """Pošle signál na okamžité prerušenie bežiacej parkovacej sekvencie."""
    _park_abort.set()


def try_begin_park() -> bool:
    """Neblokujúco rezervuje parkovanie. Vráti False, ak už jedno beží."""
    if not _park_lock.acquire(blocking=False):
        return False
    _park_abort.clear()
    return True


def cancel_prelocked_park():
    """Uvoľní zámok rezervovaný cez try_begin_park(), ak parkovanie ešte nezačalo."""
    if _park_lock.locked():
        _park_lock.release()


def _move_smoothly(targets, delay=None, include_shoulder=False) -> bool:
    """Plynulo presunie zadané servá na cieľové uhly. Pri prerušení vráti False."""
    if delay is None:
        delay = config.PARK_STEP_DELAY

    while True:
        with _kit_lock:
            if _park_abort.is_set() or not kit:
                return False
            moved = False
            if include_shoulder:
                target_s = clamp_angle(SHOULDER_A, targets[SHOULDER_A])
                curr_s = int(round(current_angles.get(SHOULDER_A, target_s)))
                if curr_s != target_s:
                    curr_s += 1 if curr_s < target_s else -1
                    safe_a = clamp_angle(SHOULDER_A, curr_s)
                    _set_servo_locked(SHOULDER_A, safe_a)
                    _set_servo_locked(SHOULDER_B, 180 - safe_a)
                    moved = True

            for ch, target in targets.items():
                if include_shoulder and ch == SHOULDER_A:
                    continue
                target_c = clamp_angle(ch, target)
                curr = int(round(current_angles.get(ch, target_c)))
                if curr != target_c:
                    curr += 1 if curr < target_c else -1
                    _set_servo_locked(ch, curr)
                    moved = True

            if not moved:
                return True

        if _park_abort.is_set():
            return False
        if delay > 0 and _park_abort.wait(delay):
            return False


def park_arm(_prelocked=False) -> str:
    """
    Postupne a bezpečne zaparkuje rameno na chrbát:
    0. Ak je zápästie sklopené nadol (WRIST > 40°), najprv ho zdvihne na 40° pred pohybom ramena.
    1. Zdvihne rameno (SHOULDER -> 75°) samostatne bez pohybu zápästia.
    2. Vycentruje základňu (ROTATE -> 120°) a dorovná zápästie (WRIST -> 40°).
    3. Zloží lakeť (ELBOW -> 180°) na rameno (skráti páku na minimum).
    4. Dokončí položenie zloženého ramena na chrbát (SHOULDER -> 10°).
    5. Uvoľní všetky servá (ak parkovanie nebolo prerušené).
    """
    if not _prelocked and not try_begin_park():
        logger.warning("Parkovanie ramena už prebieha.")
        return "busy"

    try:
        _cancel_timers()
        with _kit_lock:
            has_kit = kit is not None
        if not has_kit:
            return "completed"

        logger.info("Začínam bezpečnú parkovaciu sekvenciu...")

        if _is_in_parked_zone():
            if not _move_smoothly(
                {
                    SHOULDER_A: default_angles[SHOULDER_A],
                    WRIST_CHANNEL: config.PARK_WRIST_ANGLE,
                    ROTATE_CHANNEL: config.PARK_ROTATE_ANGLE,
                    ELBOW_CHANNEL: default_angles[ELBOW_CHANNEL],
                },
                delay=config.PARK_STEP_DELAY,
                include_shoulder=True,
            ):
                logger.info("Parkovanie ramena bolo prerušené.")
                return "aborted"
        else:
            with _kit_lock:
                curr_wrist = current_angles.get(WRIST_CHANNEL, default_angles[WRIST_CHANNEL])
            if curr_wrist > config.PARK_WRIST_ANGLE:
                if not _move_smoothly(
                    {WRIST_CHANNEL: config.PARK_WRIST_ANGLE},
                    delay=config.PARK_STEP_DELAY,
                    include_shoulder=False,
                ):
                    logger.info("Parkovanie ramena bolo prerušené.")
                    return "aborted"

            steps = (
                (
                    {SHOULDER_A: config.PARK_SHOULDER_LIFT_ANGLE},
                    config.PARK_STEP_DELAY,
                    True,
                ),
                (
                    {
                        ROTATE_CHANNEL: config.PARK_ROTATE_ANGLE,
                        WRIST_CHANNEL: config.PARK_WRIST_ANGLE,
                    },
                    config.PARK_STEP_DELAY,
                    False,
                ),
                (
                    {ELBOW_CHANNEL: default_angles[ELBOW_CHANNEL]},
                    config.PARK_STEP_DELAY,
                    False,
                ),
                (
                    {SHOULDER_A: default_angles[SHOULDER_A]},
                    config.PARK_FINAL_DELAY,
                    True,
                ),
            )
            for targets, delay, include_shoulder in steps:
                if not _move_smoothly(targets, delay=delay, include_shoulder=include_shoulder):
                    logger.info("Parkovanie ramena bolo prerušené.")
                    return "aborted"

        with _kit_lock:
            if _park_abort.is_set():
                logger.info("Parkovanie ramena bolo prerušené pred uvoľnením serv.")
                return "aborted"
            release_servos()

        logger.info("Rameno úspešne zaparkované na chrbte.")
        return "completed"
    finally:
        _park_lock.release()


def cleanup():
    global kit, current_angles
    abort_park()
    acquired = _park_lock.acquire(timeout=0.5)
    try:
        with _kit_lock:
            # park_arm() # Nateraz ZAKÁZANÉ. Spôsobuje mechanické kolízie pri vypínaní.
            _cancel_timers()
            release_servos()
            kit = None
            current_angles = default_angles.copy()
    finally:
        if acquired:
            _park_lock.release()
