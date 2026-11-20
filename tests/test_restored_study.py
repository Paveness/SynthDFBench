import csv
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.storage import sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run

spec = importlib.util.spec_from_file_location("verify_restored_study", Path(__file__).resolve().parents[1] / "scripts/verify_restored_study.py")
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


@pytest.fixture
def relocated_study(tmp_path):
    original = tmp_path / "original"
    experiment = generate_experiment(
        RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 3}),
                  mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
        original / "experiments", severities=[.5], experiment_id="EXP-RESTORE")
    cases = []
    for case in sorted((experiment / "cases").glob("CASE-*")):
        export = tmp_path / (case.name + ".csv")
        with closing(sqlite3.connect(case / "artifacts/mutated/history.sqlite")) as database:
            cursor = database.execute("SELECT * FROM visits ORDER BY record_id")
            with export.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow([item[0] for item in cursor.description])
                writer.writerows(cursor)
        record_tool_run(case, RunObservation(tool=ToolDetails(name="Unit test fixture", version="1", settings={}),
                                             status="success"), results_path=export, evaluate=True,
                        output_dir=original / "results/EXP-RESTORE/runs", run_id="RUN-" + case.name[5:])
        cases.append({"experiment_id": "EXP-RESTORE", "case_id": case.name,
                      "manifest_sha256": sha256(case / "manifest.json")})
    study = original / "results/member5-study-20261118"
    study.mkdir()
    (study / "preparation.json").write_text(json.dumps({"study_id": "member5-study-20261118", "cases": cases}))
    (study / "final-summary.json").write_text(json.dumps({"methods": {"Unit test fixture": {}},
        "recorded_attempts": 2, "expected_case_method_combinations": 2, "scored_attempts": 2}))
    moved = tmp_path / "restored"
    assert original.resolve().is_relative_to(tmp_path.resolve()) and moved.resolve().is_relative_to(tmp_path.resolve())
    original.rename(moved)
    return original, moved


def test_relocated_study_verifies_when_original_absolute_roots_are_missing(relocated_study):
    old, moved = relocated_study
    assert not old.exists()
    result = restore.verify_restored_study(moved)
    assert result["recorded_attempts"] == 2 and result["scored_attempts"] == 2
    assert result["missing_combinations"] == 0
    assert all(Path(row["resolved_case_directory"]).is_relative_to(moved) for row in result["attempts"])
    assert all(Path(row["original_case_directory"]).is_relative_to(old) for row in result["attempts"])


def test_tampered_restored_export_is_rejected(relocated_study):
    _, moved = relocated_study
    path = next((moved / "results/EXP-RESTORE/runs").glob("RUN-*/exports/*.csv"))
    path.write_bytes(b"changed bytes")
    with pytest.raises(SynthDFBenchError, match="integrity"):
        restore.verify_restored_study(moved)


def test_missing_run_is_not_reported_as_complete(relocated_study):
    _, moved = relocated_study
    source = next((moved / "results/EXP-RESTORE/runs").glob("RUN-*"))
    hidden = source.with_name(".unpublished-" + source.name)
    assert source.resolve().is_relative_to(moved.resolve()) and hidden.resolve().is_relative_to(moved.resolve())
    source.rename(hidden)
    with pytest.raises(ValueError, match="missing declared observations"):
        restore.verify_restored_study(moved)


def test_unknown_or_duplicate_experiment_selection_is_rejected(relocated_study):
    _, moved = relocated_study
    for values in (["EXP-UNKNOWN"], ["EXP-RESTORE", "EXP-RESTORE"]):
        with pytest.raises(ValueError, match="unique experiment IDs"):
            restore.verify_restored_study(moved, experiment_ids=values)
