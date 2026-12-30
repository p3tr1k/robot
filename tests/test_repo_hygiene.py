import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _has_main_guard(tree: ast.AST) -> bool:
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            left = node.test.left
            comparators = node.test.comparators
            if (
                isinstance(left, ast.Name)
                and left.id == "__name__"
                and len(comparators) == 1
                and isinstance(comparators[0], ast.Constant)
                and comparators[0].value == "__main__"
            ):
                return True
    return False


def test_no_root_hardware_test_scripts():
    assert list(REPO_ROOT.glob("test_*.py")) == [], "Root test_*.py files risk accidental hardware actuation under pytest"
    for legacy in ("camera.py", "off_button.py", "test_shoulder.py", "resume.md"):
        assert not (REPO_ROOT / legacy).exists(), f"Legacy script {legacy} should be removed"


def test_gitignore_protects_sensitive_and_runtime_paths():
    lines = {
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    required = {".env", "__pycache__/", ".venv/", "piper/", "models/", "faces/", ".lgd-nfy*"}
    missing = required - lines
    assert not missing, f"Missing entries in .gitignore: {sorted(missing)}"


def test_all_python_files_parse_cleanly():
    py_files = list(REPO_ROOT.glob("*.py"))
    for subdir in ("scripts", "tests"):
        folder = REPO_ROOT / subdir
        if folder.exists():
            py_files.extend(folder.rglob("*.py"))
    assert py_files, "Expected at least one Python file"
    for path in sorted(py_files):
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path))


def test_diagnostic_scripts_have_main_guard():
    diag_dir = REPO_ROOT / "scripts" / "diagnostics"
    scripts = sorted(diag_dir.glob("*.py"))
    assert scripts, "Expected diagnostic scripts in scripts/diagnostics/"
    for path in scripts:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        assert _has_main_guard(tree), f"{path.name} must guard execution with if __name__ == '__main__':"


def test_systemd_unit_does_not_run_implicit_uv_sync():
    unit_text = (REPO_ROOT / "robot-web.service").read_text(encoding="utf-8")
    assert "ExecStart=/home/robot/robot/.venv/bin/python /home/robot/robot/app.py" in unit_text
    assert "uv run app.py" not in unit_text
    assert "EnvironmentFile=-/home/robot/robot/.env" in unit_text


def test_documentation_files_are_consistent():
    for doc in ("README.md", "AGENTS.md", "GEMINI.md", "TODO.md"):
        assert (REPO_ROOT / doc).exists(), f"Missing documentation file: {doc}"

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for token in (
        "config.py",
        "make test",
        "make deploy",
        "OBSTACLE_STOP_CM",
        "ROBOT_API_TOKEN",
        "scripts/setup_models.sh",
    ):
        assert token in readme, f"README.md is missing expected reference: {token}"
    assert "uv run --with adafruit-circuitpython-servokit" not in readme
