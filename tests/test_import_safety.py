import ast
import importlib
import threading
from pathlib import Path

from conftest import PROJECT_MODULES

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_importing_all_modules_does_not_touch_hardware(mock_rpi_hardware):
    threads_before = threading.active_count()

    for name in PROJECT_MODULES:
        importlib.import_module(name)

    hw = mock_rpi_hardware
    hw["adafruit_servokit"].ServoKit.assert_not_called()
    hw["gpiozero"].OutputDevice.assert_not_called()
    hw["gpiozero"].InputDevice.assert_not_called()
    hw["gpiozero"].PWMOutputDevice.assert_not_called()
    hw["gpiozero"].DistanceSensor.assert_not_called()
    hw["spidev"].SpiDev.assert_not_called()
    hw["picamera2"].Picamera2.assert_not_called()
    hw["piper_tts"].PiperVoice.assert_not_called()
    hw["piper_tts"].PiperVoice.load.assert_not_called()

    # Žiadne vlákno sa nespustilo.
    assert threading.active_count() == threads_before

    # Hardvérové singletony sú po importe nevytvorené.
    arm = importlib.import_module("arm")
    motors = importlib.import_module("motors")
    ultrasonic = importlib.import_module("ultrasonic")
    display = importlib.import_module("display")
    app = importlib.import_module("app")
    assert arm.kit is None
    assert motors.l_in1 is None and motors.r_in4 is None
    assert ultrasonic._trig is None and ultrasonic._echo is None
    assert display._initialized is False
    assert app.picam2 is None and app.cap is None
    assert app._hardware_started is False
    assert app._threads == []


def test_modules_import_and_degrade_gracefully_without_hardware_libraries(no_hardware_libraries):
    for name in PROJECT_MODULES:
        importlib.import_module(name)

    arm = importlib.import_module("arm")
    motors = importlib.import_module("motors")
    ultrasonic = importlib.import_module("ultrasonic")
    display = importlib.import_module("display")

    # Inicializácia bez knižníc zaloguje chybu, ale nezhodí aplikáciu.
    arm.initialize_arm()
    motors.initialize_motors()
    ultrasonic.initialize_sensor()
    display.initialize_display()

    assert arm.kit is None
    assert motors.l_in1 is None
    assert ultrasonic.get_distance_cm() is None
    assert display._initialized is False


def _project_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found & set(PROJECT_MODULES)


def test_project_modules_have_no_circular_imports():
    graph = {name: _project_imports(REPO_ROOT / f"{name}.py") for name in PROJECT_MODULES}

    visiting, done = set(), set()

    def visit(node, trail):
        assert node not in visiting, f"Cyklický import: {' -> '.join(trail + [node])}"
        if node in done:
            return
        visiting.add(node)
        for dep in graph[node]:
            visit(dep, trail + [node])
        visiting.discard(node)
        done.add(node)

    for name in PROJECT_MODULES:
        visit(name, [])

    # config je koreň: nesmie importovať nič z projektu.
    assert graph["config"] == set()


def test_diagnostic_scripts_do_not_import_runtime_modules():
    for path in sorted((REPO_ROOT / "scripts").rglob("*.py")):
        assert _project_imports(path) == set(), (
            f"{path.name} importuje moduly projektu (riziko inicializácie hardvéru pri importe)"
        )
