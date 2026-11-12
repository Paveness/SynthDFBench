"""One real integration check for the runnable project smoke workflow."""

import importlib.util
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from synthdfbench.robustness import RobustnessReport
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.experiment_models import ExperimentManifest
from synthdfbench.models import GroundTruth, MutationLog
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_runs import validate_tool_run


@pytest.fixture(scope="module")
def smoke_script():
    path = Path(__file__).resolve().parents[1] / "scripts/smoke.py"
    spec = importlib.util.spec_from_file_location("synthdfbench_smoke_test_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def require_overwrite_capabilities():
    """The page-targeted smoke needs the same capabilities as the real mutator."""
    if not hasattr(sqlite3.Connection, "deserialize"):
        pytest.skip("SQLite deserialize is unavailable in this interpreter")
    with sqlite3.connect(":memory:") as connection:
        try:
            connection.execute("CREATE VIRTUAL TABLE temp.smoke_dbstat USING dbstat(main)")
            connection.execute("CREATE TABLE smoke_probe (id INTEGER)")
            if connection.execute(
                "SELECT count(*) FROM smoke_dbstat WHERE name='smoke_probe'"
            ).fetchone()[0] == 0:
                pytest.skip("SQLite DBSTAT is unavailable in this interpreter")
        except sqlite3.Error:
            pytest.skip("SQLite DBSTAT is unavailable in this interpreter")


def test_chrome_visits_smoke_runs_actual_control_and_page_overwrite(tmp_path, smoke_script):
    require_overwrite_capabilities()
    output = tmp_path / "chrome-visits-smoke"
    summary_path = smoke_script.run_chrome_visits_smoke(output)
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["passed"] is True
    assert summary_path == output / "summary.json"

    experiments = [path for path in (output / "experiments").iterdir()
                   if path.is_dir() and (path / "experiment.json").is_file()]
    assert len(experiments) == 1
    experiment_dir = experiments[0]
    manifest = read_model(experiment_dir / "experiment.json", ExperimentManifest)
    assert manifest.baseline_config.seed == 12345
    assert manifest.baseline_config.generator.name == "sqlite-chrome-visits"
    assert manifest.baseline_config.generator.options["records"] == 100
    assert manifest.baseline_config.mutator.name == "member3-partial-page-overwrite"
    assert manifest.baseline_config.image_builder.name == "zip-bundle"
    assert [case.role for case in manifest.cases] == ["control", "corrupted"]
    assert manifest.cases[1].severity == 0.25

    control, damaged = manifest.cases
    control_dir = experiment_dir / control.case_path
    damaged_dir = experiment_dir / damaged.case_path
    control_truth = read_model(control_dir / "ground_truth.json", GroundTruth)
    damaged_truth = read_model(damaged_dir / "ground_truth.json", GroundTruth)
    # Both cases must carry the pre-insertion generated truth, not query output
    # relabeled as expected evidence.
    assert control_truth.records == damaged_truth.records
    assert len(control_truth.records) > 100  # Multiple visits are distinct from URLs.
    control_case_manifest = json.loads((control_dir / "manifest.json").read_text(encoding="utf-8"))
    damaged_case_manifest = json.loads((damaged_dir / "manifest.json").read_text(encoding="utf-8"))
    clean_relative = control_case_manifest["clean"]["primary"]
    mutated_relative = damaged_case_manifest["mutated"]["primary"]
    clean_bytes = (control_dir / clean_relative).read_bytes()
    changed_bytes = (damaged_dir / mutated_relative).read_bytes()
    assert changed_bytes != clean_bytes
    mutation = read_model(damaged_dir / "mutation.json", MutationLog)
    assert mutation.changes
    visits_overwrites = [change for change in mutation.changes
                         if change.operation == "overwrite" and change.details.get("table") == "visits"]
    assert visits_overwrites
    assert all(change.offset is not None and change.length == 64 for change in visits_overwrites)
    reconstructed = bytearray(clean_bytes)
    for change in mutation.changes:
        if change.operation != "overwrite":
            continue
        assert change.offset is not None and change.length is not None
        reconstructed[change.offset:change.offset + change.length] = bytes(change.length)
    assert bytes(reconstructed) == changed_bytes

    store = DashboardStore(output, experiments_dir=output / "experiments", results_dir=output / "results")
    report_dirs = [path for path in (output / "results" / manifest.experiment_id / "reports").iterdir()
                   if path.is_dir() and (path / "report.json").is_file()]
    assert len(report_dirs) == 1
    report = store.read_saved_report(manifest.experiment_id, report_dirs[0].name)
    assert report.experiment.experiment_id == manifest.experiment_id
    assert report.experiment_sha256 == sha256(experiment_dir / "experiment.json")
    assert len(report.rows) == 2
    rows_by_case = {row.case_id: row for row in report.rows}
    assert set(rows_by_case) == {control.case_id, damaged.case_id}

    control_row = rows_by_case[control.case_id]
    assert control_row.run is not None and control_row.evaluation is not None
    assert control_row.run.status == "success"
    assert control_row.evaluation.metrics.true_positives == len(control_truth.records)
    assert control_row.evaluation.metrics.false_positives == 0
    assert control_row.evaluation.metrics.false_negatives == 0

    damaged_row = rows_by_case[damaged.case_id]
    assert damaged_row.run is not None  # Preserve the observed M001 outcome even when damaged.
    assert damaged_row.run.status in {"success", "partial", "failed"}
    if damaged_row.run.status == "failed":
        assert damaged_row.evaluation is None
        assert damaged_row.run.results is None
    elif damaged_row.evaluation is None:
        assert "Evaluation unavailable" in damaged_row.run.notes
    for row in (control_row, damaged_row):
        run_dir = Path(row.run_directory)
        verified = validate_tool_run(run_dir, case_dir=experiment_dir / next(
            case.case_path for case in manifest.cases if case.case_id == row.case_id
        ), experiment_dir=experiment_dir)
        assert verified.run_id == row.run.run_id
        provenance = [item for item in verified.attachments if item.original_name.endswith("-provenance.zip")]
        assert provenance
        with zipfile.ZipFile(run_dir / provenance[0].path) as archive:
            assert {"execution.json", "rows.jsonl", "checksums.sha256"}.issubset(archive.namelist())
            diagnostic = json.loads(archive.read("execution.json"))
        extraction_dir = (output / "results" / manifest.experiment_id / "sqlite-extractions"
                          / diagnostic["attempt_id"])
        assert (extraction_dir / "execution.json").is_file()
        if verified.results is not None:
            assert verified.results.original_name in diagnostic["outputs"]
            original_csv = extraction_dir / verified.results.original_name
            assert original_csv.read_bytes() == (run_dir / verified.results.path).read_bytes()
            assert sha256(original_csv) == diagnostic["outputs"][verified.results.original_name]["sha256"]
        if verified.results is not None:
            archived_csv = run_dir / verified.results.path
            assert archived_csv.is_file()

    # Saved report checksums are enforced when reopening, not just emitted.
    report_markdown = report_dirs[0] / "report.md"
    report_markdown.write_bytes(report_markdown.read_bytes() + b"\n tampered\n")
    with pytest.raises(SynthDFBenchError, match="checksums"):
        store.read_saved_report(manifest.experiment_id, report_dirs[0].name)


def test_chrome_visits_cli_rejects_url_tuning_before_reserving_output(tmp_path, smoke_script):
    destination = tmp_path / "incompatible"
    with pytest.raises(SystemExit) as error:
        smoke_script.main(["--mode", "chrome-visits", "--output-dir", str(destination), "--records", "10"])
    assert error.value.code != 0
    assert not destination.exists()


def test_chrome_visits_smoke_preserves_synthetic_m001_csv_rejection(
    tmp_path, smoke_script, monkeypatch,
):
    require_overwrite_capabilities()
    original_record = smoke_script.record_tool_run

    def reject_only_damaged_evaluation(case, observation, **kwargs):
        if Path(case).name.endswith("M001") and kwargs.get("evaluate"):
            raise SynthDFBenchError("malformed CSV row at line 17")
        return original_record(case, observation, **kwargs)

    # Inject a known CSV-format rejection at scoring, after real extraction and
    # handoff. The CSV itself is produced by this synthetic smoke fixture.
    monkeypatch.setattr(smoke_script, "record_tool_run", reject_only_damaged_evaluation)
    output = tmp_path / "rejected-m001"
    summary = json.loads(smoke_script.run_chrome_visits_smoke(output).read_text(encoding="utf-8"))
    assert summary["passed"] is True  # CONTROL still scores exactly.
    variant = next(item for item in summary["cases"] if item["role"] == "corrupted")
    if variant["extraction_status"] == "failed":
        pytest.skip("the real M001 query failed without a CSV to inject a scoring rejection into")
    assert variant["extraction_status"] in {"success", "partial"}
    assert variant["metrics"] is None
    assert "malformed CSV row at line 17" in variant["evaluation_error"]
    run = validate_tool_run(Path(variant["run_directory"]))
    assert run.status == variant["extraction_status"]
    assert run.results is not None  # Keep the original export despite rejecting its score.
    assert run.evaluation is run.metrics is None
    assert "Evaluation unavailable" in run.notes
    assert "malformed CSV row at line 17" in run.notes
    assert run.attachments  # Diagnostic provenance still accompanies the attempt.


def test_real_workflow_preserves_control_scores_and_damaged_outcomes(tmp_path, smoke_script):
    summary_path = smoke_script.run_smoke(
        tmp_path / "smoke", seeds=[11, 22], records=25, severities=[0.5],
    )
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["passed"] is True
    assert len(summary["cases"]) == 4
    for item in summary["cases"]:
        run = validate_tool_run(Path(item["run_directory"]))
        assert run.tool.name == "Python sqlite3 urls extractor"
        assert run.status == item["extraction_status"]
        assert run.tool.settings["method_id"] == "python-sqlite3-active-urls-v1"
        assert run.attachments  # Actual execution and archived implementation.
        if item["role"] == "control":
            assert run.metrics.true_positives == 25
            assert run.metrics.false_positives == run.metrics.false_negatives == 0
        if run.status == "failed":
            assert item["metrics"] is None
            assert run.results is run.evaluation is None
    robustness = read_model(Path(summary["robustness_report"]) / "report.json", RobustnessReport)
    assert robustness.seeds == [11, 22]
    assert len(robustness.sources) == 2
    assert sum(summary.recorded_attempts for summary in robustness.summaries) == 4
    # An existing output folder is never overwritten by another invocation.
    before = summary_path.read_bytes()
    with pytest.raises(FileExistsError):
        smoke_script.run_smoke(tmp_path / "smoke", seeds=[11, 22], records=25, severities=[0.5])
    assert summary_path.read_bytes() == before


def test_smoke_rejects_duplicate_seeds_before_creating_output(tmp_path, smoke_script):
    destination = tmp_path / "bad"
    with pytest.raises(ValueError, match="distinct seeds"):
        smoke_script.run_smoke(destination, seeds=[7, 7])
    assert not destination.exists()


def test_evaluation_rejection_preserves_real_attempt_without_a_score(tmp_path, smoke_script, monkeypatch):
    def reject_export(*args, **kwargs):
        raise SynthDFBenchError("explicit test of an unavailable scalar comparison")

    monkeypatch.setattr(smoke_script, "evaluate_case", reject_export)
    path = smoke_script.run_smoke(tmp_path / "unscored", seeds=[11, 22], records=25, severities=[0.5])
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert summary["passed"] is False  # An unscored control cannot pass the smoke check.
    for item in summary["cases"]:
        run = validate_tool_run(Path(item["run_directory"]))
        assert run.metrics is run.evaluation is None
        if item["role"] == "control":
            assert run.status == "success"  # Execution and accuracy remain separate.
            assert run.results is not None
            assert "Evaluation unavailable" in run.notes
            assert "unavailable scalar comparison" in item["evaluation_error"]
