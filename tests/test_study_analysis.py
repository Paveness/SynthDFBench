"""Study statistics must retain failures, repeats and unobserved planned cases."""

import csv
import json
import sqlite3
from contextlib import closing

import pytest

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.corrections import correct_run_attribution
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.storage import sha256
from synthdfbench.study_analysis import analyze_study, collect_study_analysis
from synthdfbench import study_analysis
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


@pytest.fixture
def study_fixture(tmp_path):
    experiments = {}
    for name, seed in (("A", 111), ("B", 222), ("C", 333)):
        experiments[name] = generate_experiment(
            RunConfig(seed=seed, generator=PluginSelection(name="sqlite-demo", options={"records": 10}),
                      mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
            tmp_path / "experiments", severities=[.2, .4], experiment_id=f"EXP-STUDY-{name}")

    def record(name, label="CONTROL", *, suffix="001", status="success", empty=False, scored=True,
               tool=None):
        case = experiments[name] / "cases" / f"CASE-STUDY-{name}-{label}"
        run_id = f"RUN-STUDY-{name}-{label}-{suffix}"
        observation = RunObservation(tool=tool or ToolDetails(name="Test fixture reader", version="1.0", settings={}),
                                     status=status, error="Fixture interruption" if status != "success" else None)
        options = {"output_dir": tmp_path / "results" / f"EXP-STUDY-{name}" / "runs", "run_id": run_id}
        if status == "failed":
            return record_tool_run(case, observation, **options)
        export = tmp_path / f"{run_id}.csv"
        with closing(sqlite3.connect(case / "artifacts/mutated/history.sqlite")) as connection:
            cursor = connection.execute("SELECT * FROM visits ORDER BY record_id")
            with export.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow([column[0] for column in cursor.description])
                if not empty:
                    writer.writerows(cursor)
        return record_tool_run(case, observation, results_path=export, evaluate=scored, **options)

    return experiments, record


def test_case_weighting_differs_from_attempt_weighting_and_keeps_all_repeats(study_fixture, tmp_path):
    experiments, record = study_fixture
    record("A", "M001")
    record("A", "M001", suffix="002", empty=True, status="partial")
    record("B", "M001")
    study = collect_study_analysis([experiments["A"], experiments["B"]], results_root=tmp_path / "results")
    assert len(study["attempts"]) == 3
    summary = next(row for row in study["summaries"] if row["severity"] == .2)
    assert summary["recorded_cases"] == 2
    assert summary["scored_attempts"] == 3
    assert summary["repeated_attempts"] == 1
    assert summary["cases_with_repeated_attempts"] == 1
    assert summary["partial_attempts"] == 1
    assert summary["micro_f1"] == pytest.approx(32 / (32 + 4 + 14))
    assert summary["attempt_macro_f1"] == pytest.approx((.8 + 0 + .8) / 3)
    assert summary["case_macro_f1"] == pytest.approx(((.8 + 0) / 2 + .8) / 2)
    assert summary["minimum_f1"] == 0
    assert summary["maximum_f1"] == .8
    assert summary["seeds"] == [111, 222]


def test_failed_unscored_and_wholly_unrun_experiments_are_coverage_gaps(study_fixture, tmp_path):
    experiments, record = study_fixture
    record("A")
    record("A", "M001", status="failed")
    record("A", "M002", scored=False)
    study = collect_study_analysis(list(experiments.values()), results_root=tmp_path / "results",
                                   expected_tools=["Test fixture reader", "Unrun external tool"])
    assert len(study["sources"]) == 3
    assert len(study["coverage"]) == 18
    assert len(study["attempts"]) == 3
    assert len(study["failures"]) == 1
    assert all(row["f1"] is None for row in study["attempts"] if row["severity"] > 0)
    assert all(row["coverage_status"] == "not_recorded" for row in study["coverage"]
               if row["expected_tool"] == "Unrun external tool" or row["experiment_id"] != "EXP-STUDY-A")
    assert all(row["micro_f1"] is None for row in study["summaries"] if row["severity"] > 0)
    assert next(row for row in study["coverage"] if row["case_id"] == "CASE-STUDY-A-M001"
                and row["expected_tool"] == "Test fixture reader")["coverage_status"] == "recorded_unscored"


def test_no_observations_produces_no_scores(study_fixture, tmp_path):
    experiments, _ = study_fixture
    root = analyze_study([experiments["C"]], results_root=tmp_path / "results",
                         output_dir=tmp_path / "analysis", plots=False)
    study = json.loads((root / "study.json").read_text())
    assert study["attempts"] == [] and study["summaries"] == [] and study["figures"] == []
    assert len(study["coverage"]) == 3
    assert "No selected observations" in (root / "report.md").read_text()
    with (root / "comparison.csv").open(newline="") as stream:
        assert list(csv.DictReader(stream)) == []


def test_unknown_tool_metadata_cannot_pool_even_same_tool_name(study_fixture, tmp_path):
    experiments, record = study_fixture
    record("A", "M001", tool=ToolDetails(name="Test fixture reader"))
    record("B", "M001", tool=ToolDetails(name="Test fixture reader"))
    study = collect_study_analysis([experiments["A"], experiments["B"]], results_root=tmp_path / "results")
    assert len(study["summaries"]) == 2
    assert all(row["scored_attempts"] == 1 for row in study["summaries"])
    assert all("unknown_metadata_scope" in value for value in study["conditions"].values())


def test_different_tool_settings_are_separate_condition_groups(study_fixture, tmp_path):
    experiments, record = study_fixture
    record("A", "M001")
    record("B", "M001", tool=ToolDetails(name="Test fixture reader", version="1.0", settings={"mode": "other"}))
    study = collect_study_analysis([experiments["A"], experiments["B"]], results_root=tmp_path / "results")
    assert len(study["summaries"]) == 2
    assert len({row["conditions_sha256"] for row in study["summaries"]}) == 2


def test_tampered_run_export_aborts_without_publishing(study_fixture, tmp_path):
    experiments, record = study_fixture
    directory = record("A")
    export = next((directory / "exports").iterdir())
    export.write_bytes(export.read_bytes() + b"tampered")
    with pytest.raises(SynthDFBenchError):
        analyze_study([experiments["A"]], results_root=tmp_path / "results",
                       output_dir=tmp_path / "analysis", plots=False)
    assert not (tmp_path / "analysis").exists()


def test_outputs_are_checksummed_and_existing_analysis_is_protected(study_fixture, tmp_path):
    experiments, record = study_fixture
    record("A")
    root = analyze_study([experiments["A"]], results_root=tmp_path / "results",
                         output_dir=tmp_path / "analysis", plots=False)
    checksums = (root / "checksums.sha256").read_text()
    for line in checksums.splitlines():
        digest, name = line.split("  ")
        assert sha256(root / name) == digest
    with pytest.raises(SynthDFBenchError, match="already exists"):
        analyze_study([experiments["A"]], results_root=tmp_path / "results", output_dir=root, plots=False)
    assert (root / "checksums.sha256").read_text() == checksums


def test_png_svg_are_saved_from_observed_scores(study_fixture, tmp_path):
    pytest.importorskip("matplotlib")
    experiments, record = study_fixture
    record("A")
    record("A", "M001")
    root = analyze_study([experiments["A"]], results_root=tmp_path / "results", output_dir=tmp_path / "plots")
    study = json.loads((root / "study.json").read_text())
    assert len(study["figures"]) == 1
    figure = study["figures"][0]
    assert (root / figure["png"]).read_bytes().startswith(b"\x89PNG")
    assert "<svg" in (root / figure["svg"]).read_text()
    assert "severity profile" in (root / "report.md").read_text()


def test_duplicate_inputs_and_inconsistent_coverage_filter_are_rejected(study_fixture, tmp_path):
    experiments, _ = study_fixture
    with pytest.raises(ValueError, match="unique"):
        collect_study_analysis([experiments["A"], experiments["A"]])
    with pytest.raises(ValueError, match="agree"):
        collect_study_analysis([experiments["A"]], tool="One", expected_tools=["Other"])


def test_attribution_correction_projects_one_attempt_and_preserves_chain(study_fixture, tmp_path):
    experiments, record = study_fixture
    directory = record("A")
    original_hash = sha256(directory / "run.json")
    case = experiments["A"] / "cases" / "CASE-STUDY-A-CONTROL"
    support = tmp_path / "fixture-support.txt"
    support.write_text("Synthetic unit-test support for the attribution projection; no external tool execution claim.")
    correct_run_attribution(directory, input_kind="evidence", reason="Exercise test attribution correction",
                            operator="Unit test fixture", basis="Synthetic fixture linkage only",
                            observed_input_sha256=sha256(case / "evidence/evidence.zip"),
                            supporting_files=[support], same_attempt=True, correction_id="CORR-STUDY-TEST")
    study = collect_study_analysis([experiments["A"]], results_root=tmp_path / "results")
    assert len(study["attempts"]) == 1
    attempt = study["attempts"][0]
    assert attempt["input_kind"] == "evidence"
    assert attempt["run_sha256"] == original_hash == sha256(directory / "run.json")
    assert len(attempt["attribution"]["attribution_corrections"]) == 1
    assert study["summaries"][0]["recorded_attempts"] == 1
    assert study["summaries"][0]["repeated_attempts"] == 0


@pytest.mark.parametrize("inside", ["experiment", "runs"])
def test_analysis_cannot_write_inside_authoritative_source_trees(study_fixture, tmp_path, inside):
    experiments, record = study_fixture
    run = record("A")
    output = (experiments["A"] if inside == "experiment" else run.parent) / "analysis-output"
    with pytest.raises(SynthDFBenchError, match="outside generated experiments and recorded runs"):
        analyze_study([experiments["A"]], results_root=tmp_path / "results", output_dir=output, plots=False)
    assert not output.exists()


def test_added_run_during_analysis_prevents_stale_publication(study_fixture, tmp_path, monkeypatch):
    experiments, record = study_fixture
    record("A")

    def add_observation(study, output):
        record("A", "M001")
        return []

    monkeypatch.setattr(study_analysis, "_plot_study", add_observation)
    output = tmp_path / "analysis"
    with pytest.raises(SynthDFBenchError, match="changed while building study analysis"):
        analyze_study([experiments["A"]], results_root=tmp_path / "results", output_dir=output)
    assert not output.exists()


def test_changed_export_during_analysis_prevents_publication(study_fixture, tmp_path, monkeypatch):
    experiments, record = study_fixture
    run = record("A")

    def change_export(study, output):
        export = next((run / "exports").iterdir())
        export.write_bytes(b"changed during plot generation")
        return []

    monkeypatch.setattr(study_analysis, "_plot_study", change_export)
    output = tmp_path / "analysis"
    with pytest.raises(SynthDFBenchError):
        analyze_study([experiments["A"]], results_root=tmp_path / "results", output_dir=output)
    assert not output.exists()


def test_added_correction_during_analysis_prevents_stale_publication(study_fixture, tmp_path, monkeypatch):
    experiments, record = study_fixture
    run = record("A")
    case = experiments["A"] / "cases" / "CASE-STUDY-A-CONTROL"
    support = tmp_path / "new-attribution.txt"
    support.write_text("Synthetic test correction appended during publication.")

    def append_correction(study, output):
        correct_run_attribution(run, input_kind="evidence", reason="Exercise concurrent correction detection",
                                operator="Unit test fixture", basis="Synthetic fixture only",
                                observed_input_sha256=sha256(case / "evidence/evidence.zip"),
                                supporting_files=[support], same_attempt=True, correction_id="CORR-STUDY-CONCURRENT")
        return []

    monkeypatch.setattr(study_analysis, "_plot_study", append_correction)
    output = tmp_path / "analysis"
    with pytest.raises(SynthDFBenchError, match="changed while building study analysis"):
        analyze_study([experiments["A"]], results_root=tmp_path / "results", output_dir=output)
    assert not output.exists()
