"""Synthetic integration fixtures: corrections are metadata, never new attempts."""

import csv
import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from synthdfbench.cli import main
from synthdfbench.corrections import correct_run_attribution, resolve_run_attribution
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.report_models import ExperimentReport
from synthdfbench.reports import collect_experiment_report, generate_experiment_report
from synthdfbench.robustness import RobustnessReport, generate_robustness_report
from synthdfbench.schema_export import SCHEMAS, export_schemas
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case


def saved_fixture(project: Path, name="EXP-CORR-A", seed=11):
    experiment = generate_experiment(
        RunConfig(seed=seed, mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
        project / "experiments", severities=[0.2], experiment_id=name,
    )
    entry = validate_experiment(experiment).cases[0]
    case = experiment / entry.case_path
    results = project / f"{name}-synthetic.csv"
    # Export synthetic generated data; this fixture makes no external execution claim.
    with closing(sqlite3.connect(case / validate_case(case).mutated.primary)) as db:
        cursor = db.execute("SELECT * FROM visits ORDER BY record_id")
        with results.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow([column[0] for column in cursor.description])
            writer.writerows(cursor)
    run = record_tool_run(
        case, RunObservation(tool=ToolDetails(name="Synthetic report fixture", version="1", settings={}),
                             status="success", notes="Synthetic integration fixture, not an external source observation."),
        results_path=results, evaluate=True, output_dir=project / "results" / name / "runs",
        run_id=f"RUN-{name[4:]}-CONTROL", experiment_dir=experiment,
    )
    support = project / f"{name}-source.txt"
    support.write_text("Synthetic correction provenance for integration testing only.\n", encoding="utf-8")
    return experiment, case, run, support


def append_correction(fixture, **overrides):
    experiment, case, run, support = fixture
    options = {
        "input_kind": "evidence", "reason": "Synthetic metadata correction for the same fixture attempt",
        "operator": "Fixture operator", "basis": "Synthetic supporting observation; no forensic execution is asserted",
        "observed_input_sha256": sha256(case / validate_case(case).evidence.primary),
        "supporting_files": [support], "same_attempt": True, "correction_id": "CORR-TEST",
    }
    options.update(overrides)
    return correct_run_attribution(run, **options)


def test_corrected_attempt_is_counted_once_in_published_experiment_and_robustness_reports(tmp_path):
    first = saved_fixture(tmp_path)
    second = saved_fixture(tmp_path, name="EXP-CORR-B", seed=22)
    for fixture in (first, second):
        run_hash = sha256(fixture[2] / "run.json")
        append_correction(fixture)
        assert sha256(fixture[2] / "run.json") == run_hash
        report_dir = generate_experiment_report(
            fixture[0], runs_dir=fixture[2].parent,
            output_dir=tmp_path / "results" / fixture[0].name / "reports", report_id="REPORT-CORRECTED",
        )
        report = read_model(report_dir / "report.json", ExperimentReport)
        attempts = [row for row in report.rows if row.run]
        assert len(attempts) == 1 and len(report.groups) == 1
        assert report.groups[0].input_kind == attempts[0].run.input_kind == "evidence"
        assert attempts[0].run.run_id == validate_tool_run(fixture[2]).run_id
        assert len(attempts[0].attribution_corrections) == 1
        assert attempts[0].run.metrics.true_positives == 10
    target = generate_robustness_report(
        [first[0], second[0]], runs_dirs=[first[2].parent, second[2].parent],
        output_dir=tmp_path / "results/robustness/reports", report_id="REPORT-CORR-ROBUST",
    )
    combined = read_model(target / "report.json", RobustnessReport)
    assert sum(item.recorded_attempts for item in combined.summaries) == 2
    assert sum(item.scored_attempts for item in combined.summaries) == 2
    assert sum(item.micro.true_positives for item in combined.summaries if item.micro) == 20
    assert all(item.conditions["input_kind"] == "evidence" for item in combined.summaries)
    assert sum(len(row.attribution_corrections) for source in combined.sources for row in source.rows) == 2
    # Version 1.2 snapshots remain readable when uncorrected; correction snapshots need 1.3.
    old = combined.model_dump(mode="json")
    old["schema_version"] = "1.2"
    with pytest.raises(ValidationError, match="schema version 1.3"):
        RobustnessReport.model_validate(old)


def test_dashboard_saved_report_becomes_snapshot_when_correction_appends_without_run_change(tmp_path):
    fixture = saved_fixture(tmp_path)
    experiment, case, run, support = fixture
    reports = tmp_path / "results" / experiment.name / "reports"
    original = generate_experiment_report(experiment, runs_dir=run.parent, output_dir=reports, report_id="REPORT-ORIGINAL")
    store = DashboardStore(tmp_path)
    assert store.load(experiment.name)["saved_reports"][0]["status"] == "current"
    original_hash = sha256(run / "run.json")
    append_correction(fixture)
    data = store.load(experiment.name)
    assert data["run_error"] is None
    assert data["saved_reports"][0]["status"] == "snapshot"
    assert sha256(run / "run.json") == original_hash
    assert store.read_saved_report(experiment.name, original.name).rows[0].run.input_kind == "artifact"
    generate_experiment_report(experiment, runs_dir=run.parent, output_dir=reports, report_id="REPORT-CURRENT")
    statuses = {row["report_id"]: row["status"] for row in store.load(experiment.name)["saved_reports"]}
    assert statuses == {"REPORT-CURRENT": "current", "REPORT-ORIGINAL": "snapshot"}


def test_correction_added_during_report_build_prevents_stale_publication(tmp_path):
    from synthdfbench.reports import render_markdown

    fixture = saved_fixture(tmp_path)
    experiment, case, run, support = fixture
    destination = tmp_path / "results" / experiment.name / "reports"
    original_hash = sha256(run / "run.json")

    def append_while_rendering(report):
        append_correction(fixture)
        return render_markdown(report)

    with patch("synthdfbench.reports.render_markdown", side_effect=append_while_rendering):
        with pytest.raises(SynthDFBenchError, match="source run changed"):
            generate_experiment_report(experiment, runs_dir=run.parent, output_dir=destination,
                                       report_id="REPORT-STALE")
    assert not (destination / "REPORT-STALE").exists()
    assert sha256(run / "run.json") == original_hash
    assert len(resolve_run_attribution(run).chain) == 1


def test_cli_requires_explicit_attestation_and_inspects_saved_correction(tmp_path, capsys):
    fixture = saved_fixture(tmp_path)
    experiment, case, run, support = fixture
    args = [
        "correct-run-input", str(run), "--input-kind", "evidence", "--operator", "Fixture operator",
        "--reason", "Synthetic original input selection needs correction",
        "--basis", "Synthetic supporting source observation; no external execution claim",
        "--observed-input-sha256", sha256(case / validate_case(case).evidence.primary),
        "--support-file", str(support), "--correction-id", "CORR-CLI",
    ]
    with pytest.raises(SystemExit) as missing_attestation:
        main(args)
    assert missing_attestation.value.code == 2
    assert resolve_run_attribution(run).chain == []
    capsys.readouterr()
    assert main([*args, "--same-attempt"]) == 0
    assert Path(capsys.readouterr().out.strip()).name == "CORR-CLI"
    assert main(["inspect-corrections", str(run)]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["original"]["input_kind"] == "artifact"
    assert inspected["effective"]["input_kind"] == "evidence"
    assert len(inspected["chain"]) == 1
    # A standard command boundary failure produces an error without a traceback.
    assert main([*args, "--same-attempt"]) == 1
    assert "Traceback" not in capsys.readouterr().err


def test_schema_export_includes_correction_contract_and_current_report_versions(tmp_path):
    export_schemas(tmp_path)
    correction = json.loads((tmp_path / "run_attribution_correction.schema.json").read_text(encoding="utf-8"))
    assert "run_attribution_correction" in SCHEMAS
    assert {"same_attempt", "observed_input_sha256", "basis", "supporting_files", "original"} <= set(correction["required"])
    for name in ("experiment_report", "robustness_report"):
        schema = json.loads((tmp_path / f"{name}.schema.json").read_text(encoding="utf-8"))
        assert schema["properties"]["schema_version"]["default"] == "1.3"


def test_saved_correction_snapshot_cannot_precede_original_recording(tmp_path):
    fixture = saved_fixture(tmp_path)
    append_correction(fixture)
    report = collect_experiment_report(fixture[0], runs_dir=fixture[2].parent)
    document = report.model_dump(mode="json")
    row = next(item for item in document["rows"] if item["run"])
    run = next(item.run for item in report.rows if item.run)
    row["attribution_corrections"][0]["correction"]["created_at"] = (run.recorded_at - timedelta(seconds=1)).isoformat()
    with pytest.raises(ValidationError, match="cannot precede the original recording"):
        ExperimentReport.model_validate(document)
