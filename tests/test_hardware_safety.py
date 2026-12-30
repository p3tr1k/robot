import importlib
import threading
import time

import pytest


class RecordingServo:
    def __init__(self, channel, log):
        self.channel = channel
        self.log = log
        self._angle = None
        self.pulse_range = None

    @property
    def angle(self):
        return self._angle

    @angle.setter
    def angle(self, value):
        self._angle = value
        self.log.append((self.channel, value))

    def set_pulse_width_range(self, min_pulse, max_pulse):
        self.pulse_range = (min_pulse, max_pulse)


class RecordingKit:
    def __init__(self):
        self.log = []
        self.servo = [RecordingServo(i, self.log) for i in range(16)]


class FakePin:
    def __init__(self, pin, frequency=500):
        self.pin = pin
        self.frequency = frequency
        self.value = 0.0
        self.closed = False
        self.history = []

    def off(self):
        self.value = 0.0
        self.history.append(("off", 0.0))

    def close(self):
        self.closed = True
        self.history.append(("close", None))


def _setup_arm_and_motors(mock_rpi_hardware, monkeypatch):
    config = importlib.import_module("config")
    arm = importlib.import_module("arm")
    motors = importlib.import_module("motors")
    app = importlib.import_module("app")

    fake_kit = RecordingKit()
    mock_rpi_hardware["adafruit_servokit"].ServoKit.side_effect = lambda channels: fake_kit

    pins = []

    def make_pin(pin, frequency):
        dev = FakePin(pin, frequency=frequency)
        pins.append(dev)
        return dev

    mock_rpi_hardware["gpiozero"].PWMOutputDevice.side_effect = make_pin

    # Izolácia času v testoch init/release; pre park testy sa môže prepísať
    monkeypatch.setattr(arm.time, "sleep", lambda s: None)

    arm.initialize_arm()
    motors.initialize_motors()
    fake_kit.log.clear()

    return config, arm, motors, app, fake_kit, pins


# ------------------------------------------------------------------ limity serv


def test_per_channel_limits_and_shoulder_mirroring(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        for ch, (low, high) in config.SERVO_LIMITS.items():
            arm.move_servo(ch, -999)
            assert fake_kit.servo[ch].angle == low
            assert arm.current_angles[ch] == low

            arm.move_servo(ch, 999)
            assert fake_kit.servo[ch].angle == high
            assert arm.current_angles[ch] == high

        # Zrkadlenie ramena SHOULDER_A / SHOULDER_B pod jedným limitom
        arm.move_shoulder(999)
        assert fake_kit.servo[config.SHOULDER_A].angle == config.SHOULDER_SAFE_MAX
        assert fake_kit.servo[config.SHOULDER_B].angle == 180 - config.SHOULDER_SAFE_MAX
        assert arm.current_angles[config.SHOULDER_A] == 130
        assert arm.current_angles[config.SHOULDER_B] == 50

        arm.move_shoulder(-50)
        assert fake_kit.servo[config.SHOULDER_A].angle == config.SHOULDER_SAFE_MIN
        assert fake_kit.servo[config.SHOULDER_B].angle == 180 - config.SHOULDER_SAFE_MIN
        assert arm.current_angles[config.SHOULDER_A] == 10
        assert arm.current_angles[config.SHOULDER_B] == 170

        # cam_up / cam_down s fallbackom 130° a orezaním 50..140°
        arm.current_angles.pop(config.TILT_CHANNEL, None)
        arm.cam_up()
        assert arm.current_angles[config.TILT_CHANNEL] == 128

        arm.current_angles.pop(config.TILT_CHANNEL, None)
        arm.cam_down()
        assert arm.current_angles[config.TILT_CHANNEL] == 132

        arm.current_angles[config.TILT_CHANNEL] = 50
        arm.cam_up()
        assert arm.current_angles[config.TILT_CHANNEL] == 50

        arm.current_angles[config.TILT_CHANNEL] = 140
        arm.cam_down()
        assert arm.current_angles[config.TILT_CHANNEL] == 140

        # Gravitačný odhad v release_servos() pre naklonenie dopredu -> SHOULDER_SAFE_MAX (130°)
        arm.current_angles[config.SHOULDER_A] = 120
        arm.release_servos()
        assert arm.current_angles[config.SHOULDER_A] == config.SHOULDER_SAFE_MAX
        assert arm.current_angles[config.SHOULDER_B] == 180 - config.SHOULDER_SAFE_MAX

        arm.current_angles[config.SHOULDER_A] = 50
        arm.release_servos()
        assert arm.current_angles[config.SHOULDER_A] == config.SHOULDER_SAFE_MIN
        assert arm.current_angles[config.SHOULDER_B] == 180 - config.SHOULDER_SAFE_MIN
    finally:
        arm.cleanup()
        motors.cleanup()


# ------------------------------------------------------------------ parkovanie


def test_park_arm_step_order_from_front_pose(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(config, "PARK_STEP_DELAY", 0.0)
    monkeypatch.setattr(config, "PARK_FINAL_DELAY", 0.0)
    try:
        arm.current_angles[config.SHOULDER_A] = 120
        arm.current_angles[config.SHOULDER_B] = 60
        arm.current_angles[config.WRIST_CHANNEL] = 30
        arm.current_angles[config.ROTATE_CHANNEL] = 95
        arm.current_angles[config.ELBOW_CHANNEL] = 60
        fake_kit.log.clear()

        result = arm.park_arm()
        assert result == "completed"

        # WRIST je už bezpečne zdvihnutý (30° <= 40°): pred dosiahnutím SHOULDER_A == 75 sa neznižuje
        first_shoulder_75 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.SHOULDER_A and val == 75
        )
        wrist_before_75 = [
            val for ch, val in fake_kit.log[:first_shoulder_75] if ch == config.WRIST_CHANNEL
        ]
        assert wrist_before_75 == []

        first_wrist_40 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.WRIST_CHANNEL and val == 40
        )
        first_rotate_120 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.ROTATE_CHANNEL and val == 120
        )
        first_elbow_180 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.ELBOW_CHANNEL and val == 180
        )
        first_shoulder_10 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.SHOULDER_A and val == 10
        )
        assert first_shoulder_75 < first_wrist_40 < first_elbow_180 < first_shoulder_10
        assert first_shoulder_75 < first_rotate_120 < first_elbow_180 < first_shoulder_10
        assert all(s.angle is None for s in fake_kit.servo)
        assert arm.is_parked() is True
    finally:
        arm.cleanup()
        motors.cleanup()


def test_park_arm_lifts_wrist_before_shoulder_when_tilted_down(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(config, "PARK_STEP_DELAY", 0.0)
    monkeypatch.setattr(config, "PARK_FINAL_DELAY", 0.0)
    try:
        arm.current_angles[config.SHOULDER_A] = 120
        arm.current_angles[config.SHOULDER_B] = 60
        arm.current_angles[config.WRIST_CHANNEL] = 120
        arm.current_angles[config.ROTATE_CHANNEL] = 95
        arm.current_angles[config.ELBOW_CHANNEL] = 60
        fake_kit.log.clear()

        result = arm.park_arm()
        assert result == "completed"

        first_shoulder_write = next(
            i for i, (ch, _val) in enumerate(fake_kit.log) if ch == config.SHOULDER_A
        )
        first_wrist_40 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.WRIST_CHANNEL and val == 40
        )
        first_shoulder_75 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.SHOULDER_A and val == 75
        )
        first_rotate_120 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.ROTATE_CHANNEL and val == 120
        )
        first_elbow_180 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.ELBOW_CHANNEL and val == 180
        )
        first_shoulder_10 = next(
            i for i, (ch, val) in enumerate(fake_kit.log) if ch == config.SHOULDER_A and val == 10
        )
        assert first_wrist_40 < first_shoulder_write
        assert first_shoulder_75 < first_rotate_120 < first_elbow_180 < first_shoulder_10
        assert all(s.angle is None for s in fake_kit.servo)
        assert arm.is_parked() is True
    finally:
        arm.cleanup()
        motors.cleanup()


def test_park_arm_shortcut_from_parked_zone(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(config, "PARK_STEP_DELAY", 0.0)
    monkeypatch.setattr(config, "PARK_FINAL_DELAY", 0.0)
    try:
        arm.current_angles[config.SHOULDER_A] = 12
        arm.current_angles[config.SHOULDER_B] = 168
        arm.current_angles[config.ELBOW_CHANNEL] = 178
        arm.current_angles[config.ROTATE_CHANNEL] = 119
        arm.current_angles[config.WRIST_CHANNEL] = 88
        fake_kit.log.clear()

        result = arm.park_arm()
        assert result == "completed"

        shoulder_values = [
            val for ch, val in fake_kit.log if ch == config.SHOULDER_A and val is not None
        ]
        assert shoulder_values
        assert max(shoulder_values) <= 12  # nesmie sa dvíhať na 75°
        assert all(s.angle is None for s in fake_kit.servo)
        assert arm.is_parked() is True
    finally:
        arm.cleanup()
        motors.cleanup()


# ------------------------------------------------------------------ prerušenie parkovania


def _start_background_park(config, arm, app, monkeypatch):
    monkeypatch.setattr(config, "PARK_STEP_DELAY", 0.05)
    monkeypatch.setattr(config, "PARK_FINAL_DELAY", 0.05)
    arm.current_angles[config.SHOULDER_A] = 120
    arm.current_angles[config.SHOULDER_B] = 60
    arm.current_angles[config.WRIST_CHANNEL] = config.PARK_WRIST_ANGLE
    arm.current_angles[config.ELBOW_CHANNEL] = 60
    arm.current_angles[config.ROTATE_CHANNEL] = 95

    outcome = {}
    client = app.create_app().test_client()

    def run_park():
        outcome["response"] = client.post("/command/park_arm")

    thread = threading.Thread(target=run_park, daemon=True)
    thread.start()

    deadline = time.monotonic() + 2.0
    while not arm.is_parking() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert arm.is_parking() is True
    return client, thread, outcome


def test_release_servos_aborts_parking_immediately(mock_rpi_hardware, monkeypatch):
    config, arm, motors, app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        client, thread, outcome = _start_background_park(config, arm, app, monkeypatch)

        t0 = time.monotonic()
        resp = client.post("/release_servos")
        elapsed = time.monotonic() - t0

        assert resp.status_code == 200
        assert elapsed < 0.2

        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert outcome["response"].status_code == 200
        assert outcome["response"].get_json()["status"] == "aborted"
        assert all(s.angle is None for s in fake_kit.servo)

        log_len = len(fake_kit.log)
        time.sleep(0.08)
        assert len(fake_kit.log) == log_len  # po release_servos už žiadny zápis
    finally:
        arm.cleanup()
        motors.cleanup()


def test_stop_command_aborts_parking_without_releasing_servos(mock_rpi_hardware, monkeypatch):
    config, arm, motors, app, fake_kit, pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        client, thread, outcome = _start_background_park(config, arm, app, monkeypatch)

        t0 = time.monotonic()
        resp = client.post("/command/stop")
        elapsed = time.monotonic() - t0

        assert resp.status_code == 200
        assert elapsed < 0.2

        thread.join(timeout=2.0)
        assert not thread.is_alive()
        assert outcome["response"].status_code == 200
        assert outcome["response"].get_json()["status"] == "aborted"
        assert motors.is_moving() is False
        assert all(p.value == 0.0 for p in pins)
        # Servá nesmú byť po stop uvoľnené na None
        assert fake_kit.servo[config.SHOULDER_A].angle is not None
    finally:
        arm.cleanup()
        motors.cleanup()


def test_concurrent_commands_return_409_busy_while_parking(mock_rpi_hardware, monkeypatch):
    config, arm, motors, app, _fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        client, thread, outcome = _start_background_park(config, arm, app, monkeypatch)

        for path in ("/command/park_arm", "/command/arm_up", "/command/forward"):
            resp = client.post(path)
            assert resp.status_code == 409
            assert resp.get_json()["status"] == "busy"

        client.post("/command/stop")
        thread.join(timeout=2.0)
        assert outcome["response"].get_json()["status"] == "aborted"
    finally:
        arm.cleanup()
        motors.cleanup()


# ------------------------------------------------------------------ blokácia jazdy


def test_drive_blocked_when_arm_not_parked_and_allowed_when_parked(mock_rpi_hardware, monkeypatch):
    config, arm, motors, app, fake_kit, pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(motors.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "PARK_STEP_DELAY", 0.0)
    monkeypatch.setattr(config, "PARK_FINAL_DELAY", 0.0)
    client = app.create_app().test_client()
    try:
        # Po štarte je rameno zaparkované -> jazda povolená
        assert arm.is_parked() is True
        assert client.post("/command/forward").status_code == 200
        assert motors.is_moving() is True
        client.post("/command/stop")

        # Vychýlenie ramena mimo tolerancie parkovacej zóny -> jazda zablokovaná
        for action, steps in (("arm_down", 3), ("elbow_up", 3), ("rotate_left", 2)):
            arm.current_angles = arm.default_angles.copy()
            for _ in range(steps):
                client.post(f"/command/{action}")
            assert arm.is_parked() is False, f"{action} × {steps} mal opustiť zaparkovanú zónu"
            assert arm._active_channels

            for drive_action in ("forward", "backward", "left", "right"):
                resp = client.post(f"/command/{drive_action}")
                assert resp.status_code == 409
                assert resp.get_json()["status"] == "arm_not_parked"
                assert motors.is_moving() is False
                assert all(p.value == 0.0 for p in pins)
                assert arm._active_channels  # aktívne PWM ramena ostalo zapnuté

        # Po zaparkovaní je jazda opäť povolená
        park_resp = client.post("/command/park_arm")
        assert park_resp.status_code == 200
        assert park_resp.get_json()["status"] == "success"
        assert arm.is_parked() is True
        assert client.post("/command/forward").status_code == 200
        assert motors.is_moving() is True
    finally:
        arm.cleanup()
        motors.cleanup()


def test_camera_and_gripper_keep_parked_and_drive_cancels_timers_and_pwm(mock_rpi_hardware, monkeypatch):
    config, arm, motors, app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(motors.time, "sleep", lambda s: None)
    client = app.create_app().test_client()
    try:
        assert client.post("/command/cam_left").status_code == 200
        assert client.post("/command/grip_close").status_code == 200
        assert arm.is_parked() is True
        assert arm.cam_timer is not None
        assert arm.grip_timer is not None
        assert arm._active_channels

        resp = client.post("/command/forward")
        assert resp.status_code == 200
        assert arm.cam_timer is None
        assert arm.grip_timer is None
        assert not arm._active_channels
        assert all(s.angle is None for s in fake_kit.servo)
        assert motors.is_moving() is True
    finally:
        arm.cleanup()
        motors.cleanup()


# ------------------------------------------------------------------ elektrické vylúčenie & časovače


def test_servo_command_stops_motors_and_cancels_watchdog(mock_rpi_hardware, monkeypatch):
    _config, arm, motors, app, _fake_kit, pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(motors.time, "sleep", lambda s: None)
    client = app.create_app().test_client()
    try:
        assert client.post("/command/forward").status_code == 200
        assert motors.is_moving() is True
        assert motors._watchdog_timer is not None

        assert client.post("/command/cam_left").status_code == 200
        assert motors.is_moving() is False
        assert motors._watchdog_timer is None
        assert all(p.value == 0.0 for p in pins)
    finally:
        arm.cleanup()
        motors.cleanup()


def test_timer_tokens_prevent_stale_callbacks_and_are_daemon(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        arm.grip_close()
        stale_grip_token = arm._grip_token
        assert arm.grip_timer.daemon is True

        arm.grip_open()
        assert arm._grip_token > stale_grip_token
        # Starý callback nesmie vypnúť gripper
        arm._auto_release_gripper(stale_grip_token)
        assert fake_kit.servo[config.GRIP_CHANNEL].angle == config.GRIP_SAFE_MIN

        arm.cam_left()
        stale_cam_token = arm._cam_token
        assert arm.cam_timer.daemon is True
        arm.cam_right()
        assert arm._cam_token > stale_cam_token
        arm._auto_release_camera(stale_cam_token)
        assert fake_kit.servo[config.PAN_CHANNEL].angle is not None

        # Aktuálny token uvoľní
        arm._auto_release_camera(arm._cam_token)
        assert fake_kit.servo[config.PAN_CHANNEL].angle is None
        assert fake_kit.servo[config.TILT_CHANNEL].angle is None
    finally:
        arm.cleanup()
        motors.cleanup()


# ------------------------------------------------------------------ motors.py atomická init a prerušiteľný soft-start


def test_motors_atomic_init_failure_cleans_up_and_retry_succeeds(mock_rpi_hardware):
    motors = importlib.import_module("motors")
    created = []
    fail_on_third = True

    def factory(pin, frequency):
        if fail_on_third and len(created) == 2:
            raise RuntimeError("GPIO busy")
        dev = FakePin(pin, frequency=frequency)
        created.append(dev)
        return dev

    mock_rpi_hardware["gpiozero"].PWMOutputDevice.side_effect = factory
    try:
        motors.initialize_motors()
        assert len(created) == 2
        assert all(d.closed for d in created)
        assert (motors.l_in1, motors.l_in2, motors.r_in3, motors.r_in4) == (None, None, None, None)

        # Bezpečné volania bez watchdofgu
        motors.forward(1.0)
        assert motors.is_moving() is False
        assert motors._watchdog_timer is None
        motors.stop()

        # Opakovaný pokus uspeje
        fail_on_third = False
        created.clear()
        motors.initialize_motors()
        assert len(created) == 4
        assert all(not d.closed for d in created)
        assert motors._pins_ready() is True
    finally:
        motors.cleanup()


def test_motors_soft_start_is_interruptible_by_stop(mock_rpi_hardware):
    motors = importlib.import_module("motors")
    pins = []

    def factory(pin, frequency):
        dev = FakePin(pin, frequency=frequency)
        pins.append(dev)
        return dev

    mock_rpi_hardware["gpiozero"].PWMOutputDevice.side_effect = factory
    motors.initialize_motors()
    try:
        t = threading.Thread(target=motors.forward, args=(1.0,), daemon=True)
        t.start()
        time.sleep(0.01)

        t0 = time.monotonic()
        motors.stop()
        elapsed = time.monotonic() - t0
        t.join(timeout=0.5)

        assert elapsed < 0.05
        assert not t.is_alive()
        assert motors.is_moving() is False
        assert all(p.value == 0.0 for p in pins)
        assert motors._watchdog_timer is None
    finally:
        motors.cleanup()


# ------------------------------------------------------------------ ochrana displeja pred WRIST


@pytest.mark.parametrize("start_shoulder,expected_shoulder", [(126, 124), (110, 108)])
def test_arm_up_lifts_wrist_before_shoulder_in_display_zone(
    mock_rpi_hardware, monkeypatch, start_shoulder, expected_shoulder
):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    monkeypatch.setattr(config, "WRIST_GUARD_STEP_DELAY", 0.0)
    try:
        arm.current_angles[config.SHOULDER_A] = start_shoulder
        arm.current_angles[config.SHOULDER_B] = 180 - start_shoulder
        arm.current_angles[config.ELBOW_CHANNEL] = 100
        arm.current_angles[config.WRIST_CHANNEL] = 120
        fake_kit.log.clear()

        arm.arm_up()

        wrist_indices = [i for i, (ch, _val) in enumerate(fake_kit.log) if ch == config.WRIST_CHANNEL]
        wrist_values = [val for ch, val in fake_kit.log if ch == config.WRIST_CHANNEL]
        first_shoulder_idx = next(
            i for i, (ch, _val) in enumerate(fake_kit.log) if ch == config.SHOULDER_A
        )
        first_elbow_idx = next(
            i for i, (ch, _val) in enumerate(fake_kit.log) if ch == config.ELBOW_CHANNEL
        )

        assert wrist_values == list(range(118, 39, -config.STEP))
        assert max(wrist_indices) < first_shoulder_idx < first_elbow_idx
        assert arm.current_angles[config.WRIST_CHANNEL] == config.WRIST_DISPLAY_SAFE_MAX
        assert arm.current_angles[config.SHOULDER_A] == expected_shoulder
        assert arm.current_angles[config.SHOULDER_B] == 180 - expected_shoulder
        assert arm.current_angles[config.ELBOW_CHANNEL] == 102
    finally:
        arm.cleanup()
        motors.cleanup()


@pytest.mark.parametrize("start_shoulder", [130, 28])
def test_arm_up_outside_display_zone_leaves_wrist_unchanged(
    mock_rpi_hardware, monkeypatch, start_shoulder
):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        arm.current_angles[config.SHOULDER_A] = start_shoulder
        arm.current_angles[config.SHOULDER_B] = 180 - start_shoulder
        arm.current_angles[config.WRIST_CHANNEL] = 120
        fake_kit.log.clear()

        arm.arm_up()

        assert not any(ch == config.WRIST_CHANNEL for ch, _val in fake_kit.log)
        assert arm.current_angles[config.WRIST_CHANNEL] == 120
        assert arm.current_angles[config.SHOULDER_A] == start_shoulder - config.STEP
    finally:
        arm.cleanup()
        motors.cleanup()


def test_arm_down_and_safe_wrist_do_not_adjust_wrist(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    try:
        # Pohyb dopredu (arm_down) so sklopeným WRIST -> bez zmeny
        arm.current_angles[config.SHOULDER_A] = 110
        arm.current_angles[config.SHOULDER_B] = 70
        arm.current_angles[config.WRIST_CHANNEL] = 100
        fake_kit.log.clear()

        arm.arm_down()

        assert not any(ch == config.WRIST_CHANNEL for ch, _val in fake_kit.log)
        assert arm.current_angles[config.WRIST_CHANNEL] == 100
        assert arm.current_angles[config.SHOULDER_A] == 112

        # WRIST už bezpečne hore (30° <= 40°) -> arm_up ho neznižuje
        arm.current_angles[config.SHOULDER_A] = 110
        arm.current_angles[config.SHOULDER_B] = 70
        arm.current_angles[config.WRIST_CHANNEL] = 30
        fake_kit.log.clear()

        arm.arm_up()

        assert not any(ch == config.WRIST_CHANNEL for ch, _val in fake_kit.log)
        assert arm.current_angles[config.WRIST_CHANNEL] == 30
        assert arm.current_angles[config.SHOULDER_A] == 108
    finally:
        arm.cleanup()
        motors.cleanup()


def test_move_shoulder_aborts_on_release_token_change(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    released = {"done": False}

    def release_mid_lift(_seconds):
        if not released["done"]:
            released["done"] = True
            arm.release_servos()

    monkeypatch.setattr(config, "WRIST_GUARD_STEP_DELAY", 0.01)
    monkeypatch.setattr(arm.time, "sleep", release_mid_lift)
    try:
        arm.current_angles[config.SHOULDER_A] = 110
        arm.current_angles[config.SHOULDER_B] = 70
        arm.current_angles[config.WRIST_CHANNEL] = 120
        fake_kit.log.clear()

        assert arm.move_shoulder(108) is False

        assert released["done"] is True
        assert not any(
            ch in (config.SHOULDER_A, config.SHOULDER_B) and val is not None
            for ch, val in fake_kit.log
        )
        assert all(s.angle is None for s in fake_kit.servo)
    finally:
        arm.cleanup()
        motors.cleanup()


def test_arm_up_skips_elbow_when_move_shoulder_aborts_on_release(mock_rpi_hardware, monkeypatch):
    config, arm, motors, _app, fake_kit, _pins = _setup_arm_and_motors(mock_rpi_hardware, monkeypatch)
    released = {"done": False}

    def release_mid_lift(_seconds):
        if not released["done"]:
            released["done"] = True
            arm.release_servos()

    monkeypatch.setattr(config, "WRIST_GUARD_STEP_DELAY", 0.01)
    monkeypatch.setattr(arm.time, "sleep", release_mid_lift)
    try:
        arm.current_angles[config.SHOULDER_A] = 110
        arm.current_angles[config.SHOULDER_B] = 70
        arm.current_angles[config.ELBOW_CHANNEL] = 100
        arm.current_angles[config.WRIST_CHANNEL] = 120
        fake_kit.log.clear()

        arm.arm_up()

        assert released["done"] is True
        assert not any(
            ch in (config.SHOULDER_A, config.SHOULDER_B, config.ELBOW_CHANNEL) and val is not None
            for ch, val in fake_kit.log
        )
        assert arm.current_angles[config.ELBOW_CHANNEL] == 100
        assert all(s.angle is None for s in fake_kit.servo)
    finally:
        arm.cleanup()
        motors.cleanup()


# ------------------------------------------------------------------ šablóna index.html


def test_index_html_handles_arm_not_parked_and_calls_park_arm(mock_rpi_hardware):
    app = importlib.import_module("app")
    client = app.create_app().test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "arm_not_parked" in html
    assert "parkArm()" in html
    assert "response.status === 409" in html
