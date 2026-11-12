"""Independent launcher acceptance checks for one everyday .venv.

The tiny modules below are explicitly synthetic process-launch fixtures. They
record which interpreter the script selected; they perform no forensic work.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


PROJECT = Path(__file__).resolve().parents[1]


def _windows_shells():
    if os.name != "nt":
        return [pytest.param(None, marks=pytest.mark.skip(reason="Windows launcher"))]
    found = []
    seen = set()
    for name in ("powershell.exe", "pwsh.exe"):
        executable = shutil.which(name)
        if executable is not None and executable.casefold() not in seen:
            seen.add(executable.casefold())
            found.append(pytest.param(executable, id=Path(executable).stem))
    return found or [
        pytest.param(None, marks=pytest.mark.skip(reason="PowerShell unavailable"))
    ]


def _tiny_environment(destination: Path) -> Path:
    result = subprocess.run(
        [sys._base_executable, "-m", "venv", "--without-pip", str(destination)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return destination / "Scripts/python.exe"


def _fixture_project(tmp_path: Path):
    project = tmp_path / "project with spaces"
    scripts = project / "scripts"
    scripts.mkdir(parents=True)
    launcher = scripts / "dashboard.ps1"
    shutil.copy2(PROJECT / "scripts/dashboard.ps1", launcher)

    # A normal -m search from the launcher's project cwd finds this stub. It
    # writes only the owned test capture, never launches a real dashboard.
    package = project / "synthdfbench"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "payload = dict(executable=sys.executable, arguments=sys.argv[1:], "
        "cwd=str(Path.cwd()))\n"
        "Path(os.environ['SDFB_LAUNCH_CAPTURE']).write_text("
        "json.dumps(payload), encoding='utf-8')\n",
        encoding="utf-8",
    )
    outside = tmp_path / "outside project"
    outside.mkdir()
    capture = tmp_path / "synthetic-launch.json"
    return project, launcher, outside, capture


def _run_launcher(shell, launcher, outside, capture, *arguments, plain_error=False):
    environment = os.environ.copy()
    for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH"):
        environment.pop(name, None)
    environment.update(
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        SDFB_LAUNCH_CAPTURE=str(capture),
    )
    if plain_error:
        # Assert the exception's actual message, rather than PowerShell's
        # width-dependent pretty rendering of an ErrorRecord. Keep the default
        # launcher invocation and all semantic error assertions unchanged.
        assert not arguments
        environment["SDFB_TEST_LAUNCHER"] = str(launcher)
        command = [
            shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-Command",
            "try { & $env:SDFB_TEST_LAUNCHER; exit $LASTEXITCODE } "
            "catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }",
        ]
    else:
        command = [
            shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(launcher), *map(str, arguments),
        ]
    return subprocess.run(
        command,
        cwd=outside, env=environment, capture_output=True, text=True, timeout=45,
    )


@pytest.mark.parametrize("shell", _windows_shells())
def test_dashboard_default_uses_standard_venv_even_when_legacy_full_exists(
    tmp_path, shell
):
    project, launcher, outside, capture = _fixture_project(tmp_path)
    wanted = _tiny_environment(project / ".venv")
    _tiny_environment(project / ".venv-full")

    result = _run_launcher(shell, launcher, outside, capture, "-Port", 8765)

    assert result.returncode == 0, result.stdout + result.stderr
    observed = json.loads(capture.read_text(encoding="utf-8"))
    assert Path(observed["executable"]).resolve() == wanted.resolve()
    assert Path(observed["cwd"]).resolve() == project.resolve()
    assert observed["arguments"] == [
        "dashboard", "--project-dir", str(project), "--port", "8765",
    ]


@pytest.mark.parametrize("shell", _windows_shells())
def test_dashboard_explicit_environment_override_with_spaces_remains_supported(
    tmp_path, shell
):
    project, launcher, outside, capture = _fixture_project(tmp_path)
    wanted = _tiny_environment(tmp_path / "deliberate custom environment")

    result = _run_launcher(
        shell, launcher, outside, capture, "-Environment", wanted.parent.parent,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    observed = json.loads(capture.read_text(encoding="utf-8"))
    assert Path(observed["executable"]).resolve() == wanted.resolve()
    assert Path(observed["cwd"]).resolve() == project.resolve()
    assert observed["arguments"] == [
        "dashboard", "--project-dir", str(project), "--port", "0",
    ]
    assert not (project / ".venv").exists()


@pytest.mark.parametrize("shell", _windows_shells())
def test_dashboard_does_not_fall_back_to_legacy_full_when_standard_venv_is_missing(
    tmp_path, shell
):
    project, launcher, outside, capture = _fixture_project(tmp_path)
    legacy = _tiny_environment(project / ".venv-full")
    config = legacy.parent.parent / "pyvenv.cfg"
    before = config.read_bytes()

    result = _run_launcher(shell, launcher, outside, capture, plain_error=True)

    assert result.returncode != 0
    assert "environment not found" in (result.stdout + result.stderr).casefold()
    assert str(project / ".venv" / "Scripts" / "python.exe") in (
        result.stdout + result.stderr
    )
    assert not capture.exists(), "The legacy environment must not be launched"
    assert config.read_bytes() == before
    assert not (project / ".venv").exists()

