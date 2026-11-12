"""Independent acceptance checks for setup, capabilities and safe handover.

These tests exercise declared behavior rather than treating imported branch
implementations as an oracle. All generated files live under pytest tmp_path.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

import synthdfbench
from synthdfbench import doctor
from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.builtin import SQLiteDemoGenerator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reproducibility import reproduce_case
from synthdfbench.storage import sha256


PROJECT = Path(__file__).resolve().parents[1]


def _independent_sqlite_capabilities():
    """Use a separate database and known payload to determine actual features."""
    connection = sqlite3.connect(":memory:")
    copy = None
    try:
        connection.execute("CREATE TABLE known_payload (value TEXT)")
        connection.execute("INSERT INTO known_payload VALUES ('handover-check')")
        connection.commit()
        try:
            rows = connection.execute(
                "SELECT name FROM dbstat WHERE name = 'known_payload'"
            ).fetchall()
            dbstat = bool(rows)
        except sqlite3.Error:
            dbstat = False
        try:
            snapshot = connection.serialize()
            copy = sqlite3.connect(":memory:")
            copy.deserialize(snapshot)
            deserialize = copy.execute(
                "SELECT value FROM known_payload"
            ).fetchall() == [("handover-check",)]
        except (AttributeError, sqlite3.Error):
            deserialize = False
        return dbstat, deserialize
    finally:
        if copy is not None:
            copy.close()
        connection.close()


def test_doctor_reports_the_executing_interpreter_and_actual_capabilities():
    wanted_dbstat, wanted_deserialize = _independent_sqlite_capabilities()
    report = doctor.runtime_status(require_dbstat=True)

    assert Path(report["python_executable"]).resolve() == Path(sys.executable).resolve()
    assert Path(report["framework_source"]).resolve() == Path(synthdfbench.__file__).resolve()
    assert report["sqlite"] == sqlite3.sqlite_version
    assert report["sqlite_dbstat"] is wanted_dbstat
    assert report["sqlite_deserialize"] is wanted_deserialize
    if not (wanted_dbstat and wanted_deserialize):
        assert report["ready"] is False
    # The diagnostic report is suitable for the CLI's JSON output.
    json.dumps(report)


class _ConnectionProxy:
    def __init__(self, connection, *, block_dbstat=False, block_deserialize=False):
        self.connection = connection
        self.block_dbstat = block_dbstat
        self.block_deserialize = block_deserialize
        self.closed = False

    def execute(self, statement, *args, **kwargs):
        if self.block_dbstat and "dbstat" in statement.casefold():
            raise sqlite3.OperationalError("no such module: dbstat")
        return self.connection.execute(statement, *args, **kwargs)

    def deserialize(self, *args, **kwargs):
        if self.block_deserialize:
            raise sqlite3.DatabaseError("deserialize is unavailable for this probe")
        return self.connection.deserialize(*args, **kwargs)

    def close(self):
        self.connection.close()
        self.closed = True

    def __getattr__(self, name):
        return getattr(self.connection, name)


@pytest.mark.parametrize("missing", ["dbstat", "deserialize"])
def test_doctor_required_mode_rejects_failed_capability_probes_and_closes_databases(
    monkeypatch, missing
):
    original_connect = sqlite3.connect
    opened = []

    def connect(*args, **kwargs):
        proxy = _ConnectionProxy(
            original_connect(*args, **kwargs),
            block_dbstat=missing == "dbstat",
            block_deserialize=missing == "deserialize",
        )
        opened.append(proxy)
        return proxy

    monkeypatch.setattr(doctor.sqlite3, "connect", connect)
    report = doctor.runtime_status(require_dbstat=True)
    assert report["ready"] is False
    assert report["sqlite_" + missing] is False
    assert any(missing.casefold() in issue.casefold() for issue in report["issues"])
    assert opened and all(connection.closed for connection in opened)


def _powershell():
    executable = shutil.which("pwsh") or shutil.which("powershell")
    if os.name != "nt" or executable is None:
        pytest.skip("Windows PowerShell setup check")
    return executable


def test_doctor_cli_emits_diagnostics_and_nonzero_exit_for_missing_required_feature(
    monkeypatch, capsys
):
    from synthdfbench.cli import main

    original_connect = sqlite3.connect
    monkeypatch.setattr(
        doctor.sqlite3, "connect",
        lambda *args, **kwargs: _ConnectionProxy(
            original_connect(*args, **kwargs), block_dbstat=True
        ),
    )
    status = main(["doctor", "--require-dbstat"])
    report = json.loads(capsys.readouterr().out)
    assert status == 1
    assert report["ready"] is False
    assert report["sqlite_dbstat"] is False


@pytest.mark.parametrize("looks_like_venv", [False, True])
def test_setup_preserves_nonempty_unusable_environment_with_spaces(
    tmp_path, looks_like_venv
):
    shell = _powershell()
    destination = tmp_path / "keep my existing folder"
    destination.mkdir()
    marker = destination / "important.txt"
    marker.write_bytes(b"existing user content\r\n")
    if looks_like_venv:
        (destination / "pyvenv.cfg").write_text("home = missing-runtime\n", encoding="utf-8")
    before = {
        p.relative_to(destination).as_posix(): p.read_bytes()
        for p in destination.rglob("*") if p.is_file()
    }

    result = subprocess.run(
        [
            shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(PROJECT / "scripts/setup.ps1"),
            "-PythonExe", sys.executable,
            "-Environment", str(destination),
        ],
        cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )

    assert result.returncode != 0, result.stdout
    assert {
        p.relative_to(destination).as_posix(): p.read_bytes()
        for p in destination.rglob("*") if p.is_file()
    } == before
    assert not (destination / "Scripts/python.exe").exists()


def _load_tsk_verifier():
    spec = importlib.util.spec_from_file_location(
        "handover_tsk_verifier", PROJECT / "scripts/verify_tsk_image.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("location", ["case", "descendant", "ancestor"])
def test_tsk_verifier_rejects_overlapping_output_before_tool_execution(
    tmp_path, monkeypatch, location
):
    verifier = _load_tsk_verifier()
    case = tmp_path / "source case"
    case.mkdir()
    marker = case / "keep.bin"
    marker.write_bytes(b"preserved source bytes")
    output = {
        "case": case,
        "descendant": case / "verification",
        "ancestor": tmp_path,
    }[location]
    # Isolate the path guard from image generation and external tool discovery.
    monkeypatch.setattr(
        verifier, "validate_case",
        lambda _: SimpleNamespace(evidence=SimpleNamespace(format="raw-fat16")),
    )
    monkeypatch.setattr(
        verifier.subprocess, "run",
        lambda *args, **kwargs: pytest.fail("overlapping output must not launch a tool"),
    )
    with pytest.raises(ValueError, match="overlap"):
        verifier.verify(case, tmp_path / "missing tools", output)
    assert marker.read_bytes() == b"preserved source bytes"
    assert sorted(p.relative_to(case).as_posix() for p in case.rglob("*")) == ["keep.bin"]


def test_reproduction_rejects_changed_plugin_identity_without_publication(tmp_path):
    original = generate_case(
        Settings(
            output_dir=tmp_path / "original",
            run=RunConfig(
                seed=23,
                generator=PluginSelection(name="sqlite-demo", options={"records": 3}),
            ),
        ),
        case_id="CASE-HANDOVER-SOURCE",
    )
    before = {
        p.relative_to(original).as_posix(): sha256(p)
        for p in original.rglob("*") if p.is_file()
    }

    class NewVersion(SQLiteDemoGenerator):
        version = "99.0.0"

    registry = default_registry()
    registry._plugins["generator"]["sqlite-demo"] = NewVersion()
    destination = tmp_path / "replayed"
    with pytest.raises(SynthDFBenchError, match="version"):
        reproduce_case(
            original, destination, case_id="CASE-HANDOVER-COPY", registry=registry
        )
    assert not (destination / "CASE-HANDOVER-COPY").exists()
    assert {
        p.relative_to(original).as_posix(): sha256(p)
        for p in original.rglob("*") if p.is_file()
    } == before

