"""Backups must preserve raw bytes and reject incomplete or changing snapshots."""

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import package_member5_study as packaging
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.storage import sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


@pytest.fixture
def backup_fixture(tmp_path):
    repo = tmp_path / "repository"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "--quiet"], check=True)
    (repo / ".gitignore").write_text("/experiments/\n/results/\n/.venv/\n")
    (repo / "source.py").write_text("print('preserved source snapshot')\n")
    (repo / ".venv").mkdir()
    (repo / ".venv" / "excluded-runtime.dat").write_bytes(b"runtime omitted")
    experiment = generate_experiment(
        RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 3}),
                  mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
        repo / "experiments", severities=[.2], experiment_id="EXP-PACKAGE-TEST")
    case = experiment / "cases" / "CASE-PACKAGE-TEST-CONTROL"
    raw = tmp_path / "raw-export.csv"
    raw.write_bytes(b'Raw,Unmodified\r\n"value",42\r\n')
    run = record_tool_run(case, RunObservation(tool=ToolDetails(name="Unit test fixture", version="1", settings={}),
                                              status="success"), results_path=raw,
                          output_dir=repo / "results/EXP-PACKAGE-TEST/runs", run_id="RUN-PACKAGE-TEST")
    study = repo / "results" / "study-fixture"
    study.mkdir()
    (study / "coverage.csv").write_text("case,status\ncase-fixture,not_recorded\n")
    autopsy = tmp_path / "closed-autopsy-fixture"
    autopsy.mkdir()
    (autopsy / "fixture.db").write_bytes(b"test-only closed-case byte fixture")
    return repo, experiment, study, run, raw, autopsy


def test_archive_preserves_source_evidence_exports_and_optional_closed_case(backup_fixture, tmp_path):
    repo, experiment, study, run, raw, autopsy = backup_fixture
    output = packaging.package_study([experiment], repo_root=repo, study_dir=study,
                                     output_dir=tmp_path / "backup", autopsy_case_dirs=[autopsy])
    manifest = json.loads((output / "manifest.json").read_text())
    archive = output / manifest["archive"]
    assert manifest["status"] == "verified"
    assert manifest["archive_sha256"] == sha256(archive)
    assert manifest["experiments"][0]["validated_recorded_attempts"] == 1
    with zipfile.ZipFile(archive) as package:
        assert package.read("SynthDFBench/source.py") == (repo / "source.py").read_bytes()
        assert package.read("SynthDFBench/results/EXP-PACKAGE-TEST/runs/RUN-PACKAGE-TEST/exports/raw-export.csv") == raw.read_bytes()
        assert package.read("Autopsy-cases/closed-autopsy-fixture/fixture.db") == (autopsy / "fixture.db").read_bytes()
        assert not any(".venv" in name or "/.git/" in name for name in package.namelist())
        for line in package.read("backup/checksums.sha256").decode().splitlines():
            digest, name = line.split("  ")
            assert hashlib.sha256(package.read(name)).hexdigest() == digest
        inventory = json.loads(package.read("backup/inventory.json"))
        assert all(item["source_path"] for item in inventory["files"])
        assert any(item["category"] == "autopsy_case" for item in inventory["files"])
    for line in (output / "checksums.sha256").read_text().splitlines():
        digest, name = line.split("  ")
        assert sha256(output / name) == digest
    assert raw.read_bytes() == b'Raw,Unmodified\r\n"value",42\r\n'


def test_existing_output_and_recursive_destination_are_protected(backup_fixture, tmp_path):
    repo, experiment, study, *_ = backup_fixture
    existing = tmp_path / "backup"
    existing.mkdir()
    (existing / "sentinel.txt").write_text("keep existing backup")
    with pytest.raises(SynthDFBenchError, match="already exists"):
        packaging.package_study([experiment], repo_root=repo, study_dir=study, output_dir=existing)
    assert (existing / "sentinel.txt").read_text() == "keep existing backup"
    with pytest.raises(ValueError, match="outside the repository"):
        packaging.package_study([experiment], repo_root=repo, study_dir=study, output_dir=repo / "backup")
    assert not (repo / "backup").exists()


def test_changing_source_aborts_atomic_publication(backup_fixture, tmp_path, monkeypatch):
    repo, experiment, study, *_ = backup_fixture
    original = packaging.sha256
    target = repo / "source.py"

    def changing_hash(path):
        if Path(path) == target:
            target.write_text("changed during snapshot\n")
        return original(path)

    monkeypatch.setattr(packaging, "sha256", changing_hash)
    with pytest.raises(ValueError, match="source changed before backup completed"):
        packaging.package_study([experiment], repo_root=repo, study_dir=study, output_dir=tmp_path / "backup")
    assert not (tmp_path / "backup").exists()


def test_tampered_archived_run_blocks_backup(backup_fixture, tmp_path):
    repo, experiment, study, run, *_ = backup_fixture
    export = next((run / "exports").iterdir())
    export.write_bytes(b"tampered raw bytes")
    with pytest.raises(SynthDFBenchError):
        packaging.package_study([experiment], repo_root=repo, study_dir=study, output_dir=tmp_path / "backup")
    assert not (tmp_path / "backup").exists()
