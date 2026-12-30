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

CAMERA_JOG_ACTIONS = frozenset({"cam_left", "cam_right", "cam_up", "cam_down"})
_jog_action = None
_jog_deadline = 0.0
_jog_next_step_at = 0.0
_jog_token = 0
_jog_wake = threading.Event()
_jog_thread = None


def is_manual_moving() -> bool:
    """Vráti True, ak práve beží manuálna jog slučka ramena alebo kamery."""
    with _kit_lock:
        return _jog_action is not None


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


def _move_shoulder_with_guard(angle, expected_jog_token=None) -> bool:
    """
    Ovláda obe ramenové servá naraz (jedno invertovane) pod jedným zámkom.
    Pri pohybe ramena dozadu cez zónu predného displeja najprv nadvihne zápästie (WRIST).
    Vráti True, ak bol pohyb ramena zapísaný; False pri chýbajúcom kite, release_servos() alebo zrušení jogu.
    """
    with _kit_lock:
        if not kit:
            return False
        if expected_jog_token is not None and (_jog_token != expected_jog_token or _jog_action is None):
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
                if expected_jog_token is not None and (_jog_token != expected_jog_token or _jog_action is None):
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
        if expected_jog_token is not None and (_jog_token != expected_jog_token or _jog_action is None):
            return False
        _set_servo_locked(SHOULDER_A, safe_a)
        _set_servo_locked(SHOULDER_B, 180 - safe_a)
        return True


def move_shoulder(angle) -> bool:
    """
    Ovláda obe ramenové servá naraz (jedno invertovane) pod jedným zámkom.
    Pri pohybe ramena dozadu cez zónu predného displeja najprv nadvihne zápästie (WRIST).
    Vráti True, ak bol pohyb ramena zapísaný; False pri chýbajúcom kite alebo prerušení cez release_servos().
    """
    return _move_shoulder_with_guard(angle, expected_jog_token=None)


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
        stop_manual_move(_schedule_cam_release=False)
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
        stop_manual_move(_schedule_cam_release=False)
        _cancel_timers()
        if not kit or not _active_channels:
            return False
        release_servos()
        return True


def _perform_jog_step(action, token, advance_schedule=True) -> bool:
    """Vykoná jeden 1° krok manuálneho jog pohybu."""
    global _jog_next_step_at
    step = config.MANUAL_STEP

    if action in ("arm_up", "arm_down"):
        sign = -1 if action == "arm_up" else 1
        with _kit_lock:
            if not kit or _jog_action != action or _jog_token != token:
                return False
            curr_s = current_angles.get(SHOULDER_A, default_angles[SHOULDER_A])
        if not _move_shoulder_with_guard(curr_s + sign * step, expected_jog_token=token):
            return False
        with _kit_lock:
            if not kit or _jog_action != action or _jog_token != token:
                return False
            curr_e = current_angles.get(ELBOW_CHANNEL, default_angles[ELBOW_CHANNEL])
            _set_servo_locked(ELBOW_CHANNEL, curr_e - sign * step)
            if advance_schedule:
                _jog_next_step_at = time.monotonic() + config.MANUAL_STEP_DELAY
            return True

    single_map = {
        "rotate_left": (ROTATE_CHANNEL, -step),
        "rotate_right": (ROTATE_CHANNEL, step),
        "elbow_up": (ELBOW_CHANNEL, -step),
        "elbow_down": (ELBOW_CHANNEL, step),
        "wrist_up": (WRIST_CHANNEL, -step),
        "wrist_down": (WRIST_CHANNEL, step),
        "cam_left": (PAN_CHANNEL, step),
        "cam_right": (PAN_CHANNEL, -step),
        "cam_up": (TILT_CHANNEL, -step),
        "cam_down": (TILT_CHANNEL, step),
    }
    entry = single_map.get(action)
    if entry is None:
        return False
    channel, delta = entry

    with _kit_lock:
        if not kit or _jog_action != action or _jog_token != token:
            return False
        curr = current_angles.get(channel, default_angles[channel])
        _set_servo_locked(channel, curr + delta)
        if action in CAMERA_JOG_ACTIONS:
            schedule_camera_release()
        if advance_schedule:
            _jog_next_step_at = time.monotonic() + config.MANUAL_STEP_DELAY
        return True


def _jog_worker():
    """Pozadová slučka pre plynulé 1° krokovanie manuálneho pohybu s watchdogom."""
    global _jog_action, _jog_thread
    while True:
        with _kit_lock:
            if _jog_action is None or not kit or is_parking():
                _jog_action = None
                _jog_thread = None
                return
            now = time.monotonic()
            if now >= _jog_deadline:
                was_cam = _jog_action in CAMERA_JOG_ACTIONS
                _jog_action = None
                _jog_thread = None
                if was_cam:
                    schedule_camera_release()
                return
            action = _jog_action
            token = _jog_token
            wait_for = min(_jog_next_step_at - now, _jog_deadline - now)
            _jog_wake.clear()
        if wait_for > 0:
            _jog_wake.wait(wait_for)
            continue
        _perform_jog_step(action, token, advance_schedule=True)


def _start_or_refresh_jog(action):
    """Spustí nový manuálny jog pohyb (1. krok synchrónne) alebo predĺži jeho watchdog heartbeat."""
    global _jog_action, _jog_deadline, _jog_next_step_at, _jog_token, _jog_thread
    with _kit_lock:
        if not kit or is_parking():
            return
        now = time.monotonic()
        # Heartbeat cesta: rovnaká akcia už beží, iba predĺžime watchdog.
        if _jog_action == action and _jog_thread is not None and now < _jog_deadline:
            _jog_deadline = now + config.MANUAL_JOG_WATCHDOG
            _jog_wake.set()
            return
        # Nový stisk / zmena smeru
        if _jog_action in CAMERA_JOG_ACTIONS and action not in CAMERA_JOG_ACTIONS:
            schedule_camera_release()
        _jog_token += 1
        token = _jog_token
        _jog_action = action
        _jog_deadline = now + config.MANUAL_JOG_WATCHDOG
        _jog_next_step_at = now + config.MANUAL_STEP_DELAY

    # 1. krok synchrónne (zaručí 1° pohyb aj pri krátkom ťuknutí)
    _perform_jog_step(action, token, advance_schedule=False)

    with _kit_lock:
        if kit is not None and _jog_action == action and _jog_token == token:
            after = time.monotonic()
            _jog_next_step_at = after + config.MANUAL_STEP_DELAY
            _jog_deadline = max(_jog_deadline, after + config.MANUAL_JOG_WATCHDOG)
            if _jog_thread is None:
                _jog_thread = threading.Thread(target=_jog_worker, daemon=True, name="arm-manual-jog")
                _jog_thread.start()
            _jog_wake.set()


def stop_manual_move(wait=False, _schedule_cam_release=True):
    """Okamžite zastaví manuálnu jog slučku bez uvoľnenia PWM (okrem auto-release kamery)."""
    global _jog_action, _jog_token
    with _kit_lock:
        was_action = _jog_action
        _jog_action = None
        _jog_token += 1
        thread = _jog_thread
        _jog_wake.set()
        if _schedule_cam_release and was_action in CAMERA_JOG_ACTIONS and kit is not None:
            schedule_camera_release()
    if wait and thread is not None and thread is not threading.current_thread():
        thread.join(timeout=0.5)


def rotate_left():
    _start_or_refresh_jog("rotate_left")


def rotate_right():
    _start_or_refresh_jog("rotate_right")


def arm_up():
    _start_or_refresh_jog("arm_up")


def arm_down():
    _start_or_refresh_jog("arm_down")


def elbow_up():
    _start_or_refresh_jog("elbow_up")


def elbow_down():
    _start_or_refresh_jog("elbow_down")


def wrist_up():
    _start_or_refresh_jog("wrist_up")


def wrist_down():
    _start_or_refresh_jog("wrist_down")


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
    _start_or_refresh_jog("cam_left")


def cam_right():
    _start_or_refresh_jog("cam_right")


def cam_up():
    _start_or_refresh_jog("cam_up")


def cam_down():
    _start_or_refresh_jog("cam_down")


def cam_center():
    with _kit_lock:
        if _jog_action in CAMERA_JOG_ACTIONS:
            stop_manual_move(_schedule_cam_release=False)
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
        stop_manual_move(wait=True, _schedule_cam_release=False)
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
    stop_manual_move(wait=True, _schedule_cam_release=False)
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
