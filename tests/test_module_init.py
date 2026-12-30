import importlib
import threading
from unittest.mock import MagicMock


class FakeServo:
    def __init__(self):
        self.angle = 90
        self.pulse_range = None

    def set_pulse_width_range(self, min_pulse, max_pulse):
        self.pulse_range = (min_pulse, max_pulse)


class FakeKit:
    def __init__(self):
        self.servo = [FakeServo() for _ in range(16)]


class FakePin:
    def __init__(self, pin, **kwargs):
        self.pin = pin
        self.kwargs = kwargs
        self.value = 0.0
        self.closed = False

    def on(self):
        self.value = 1.0

    def off(self):
        self.value = 0.0

    def close(self):
        self.closed = True


def _no_sleep(module, monkeypatch):
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)


def test_arm_initialize_creates_kit_sets_pulse_ranges_and_releases(mock_rpi_hardware, monkeypatch):
    fake_kit = FakeKit()
    mock_rpi_hardware["adafruit_servokit"].ServoKit.side_effect = lambda channels: fake_kit
    config = importlib.import_module("config")
    arm = importlib.import_module("arm")
    _no_sleep(arm, monkeypatch)

    assert arm.kit is None
    arm.initialize_arm()

    mock_rpi_hardware["adafruit_servokit"].ServoKit.assert_called_once_with(channels=16)
    assert arm.kit is fake_kit
    for channel, expected in config.SERVO_PULSE_RANGES.items():
        assert fake_kit.servo[channel].pulse_range == expected
    assert all(servo.angle is None for servo in fake_kit.servo)  # všetky PWM vypnuté

    # Limity ostali: 0..180 v move_servo, gripper obmedzený na 80..145.
    arm.move_servo(arm.WRIST_CHANNEL, 999)
    assert fake_kit.servo[13].angle == 180
    arm.grip_close()
    assert fake_kit.servo[15].angle == 145
    arm.grip_open()
    assert fake_kit.servo[15].angle == 80


def test_arm_cleanup_cancels_timers_releases_servos_and_drops_kit(mock_rpi_hardware, monkeypatch):
    fake_kit = FakeKit()
    mock_rpi_hardware["adafruit_servokit"].ServoKit.side_effect = lambda channels: fake_kit
    arm = importlib.import_module("arm")
    _no_sleep(arm, monkeypatch)
    arm.initialize_arm()

    arm.grip_close()   # naplánuje 10 s časovač
    arm.cam_left()     # naplánuje 0.3 s časovač
    assert arm.grip_timer is not None and arm.cam_timer is not None
    grip_timer, cam_timer = arm.grip_timer, arm.cam_timer

    arm.cleanup()

    assert arm.grip_timer is None and arm.cam_timer is None
    grip_timer.join(timeout=2)
    cam_timer.join(timeout=2)
    assert not grip_timer.is_alive() and not cam_timer.is_alive()
    assert all(servo.angle is None for servo in fake_kit.servo)
    assert arm.kit is None
    arm.arm_up()  # po cleanup je to bezpečný no-op


def test_motors_initialize_uses_configured_pins_and_cleanup_closes(mock_rpi_hardware, monkeypatch):
    created = []

    def factory(pin, frequency):
        device = FakePin(pin, frequency=frequency)
        created.append(device)
        return device

    mock_rpi_hardware["gpiozero"].PWMOutputDevice.side_effect = factory
    motors = importlib.import_module("motors")
    _no_sleep(motors, monkeypatch)

    motors.initialize_motors()
    assert [(d.pin, d.kwargs["frequency"]) for d in created] == [(23, 500), (16, 500), (27, 500), (22, 500)]

    motors.forward(1.0)
    assert [d.value for d in created] == [1.0, 0.0, 1.0, 0.0]
    assert motors._watchdog_timer is not None

    motors.cleanup()
    assert all(d.value == 0.0 and d.closed for d in created)
    assert motors._watchdog_timer is None
    assert motors.l_in1 is None


def test_ultrasonic_initialize_uses_configured_pins_and_cleanup_closes(mock_rpi_hardware):
    gpiozero = mock_rpi_hardware["gpiozero"]
    trig, echo = FakePin(5), FakePin(6)
    gpiozero.OutputDevice.side_effect = lambda pin, **kwargs: trig
    gpiozero.InputDevice.side_effect = lambda pin, **kwargs: echo
    ultrasonic = importlib.import_module("ultrasonic")

    ultrasonic.initialize_sensor()
    gpiozero.OutputDevice.assert_called_once_with(5, initial_value=False)
    gpiozero.InputDevice.assert_called_once_with(6, pull_up=False)

    ultrasonic.cleanup()
    assert trig.closed and echo.closed
    assert ultrasonic.get_distance_cm() is None


def test_display_initialize_uses_configured_pins_spi_and_cleanup_closes(mock_rpi_hardware, monkeypatch):
    gpiozero = mock_rpi_hardware["gpiozero"]
    pins = []
    gpiozero.OutputDevice.side_effect = lambda pin, **kwargs: pins.append(FakePin(pin)) or pins[-1]
    spi = MagicMock(name="spi")
    mock_rpi_hardware["spidev"].SpiDev.return_value = spi

    display = importlib.import_module("display")
    _no_sleep(display, monkeypatch)
    monkeypatch.setattr(display, "_get_ip", lambda: "192.168.0.10")

    display.initialize_display()

    assert [p.pin for p in pins] == [24, 25]
    spi.open.assert_called_once_with(0, 0)
    assert spi.max_speed_hz == 32000000
    assert display._initialized is True
    assert spi.writebytes.called  # úvodná tvár sa vykreslila

    display.cleanup()
    spi.close.assert_called_once()
    assert all(p.closed for p in pins)
    assert display._initialized is False


def test_speech_bt_autoconnect_thread_can_be_stopped(mock_rpi_hardware, monkeypatch):
    speech = importlib.import_module("speech")
    calls = threading.Event()
    monkeypatch.setattr(speech, "ensure_bt_connected", lambda: calls.set() or True)

    thread = speech.start_bt_autoconnect(interval=0.05)
    assert calls.wait(timeout=2)
    assert thread.is_alive()
    assert speech.start_bt_autoconnect(interval=0.05) is thread  # druhý štart nevytvorí duplicitné vlákno

    speech.stop_bt_autoconnect(timeout=2)
    assert not thread.is_alive()
