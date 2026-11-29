"""Public multi-seed generation and derived database metadata preserve records."""
import csv
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from synthdfbench import batches, catalog
from synthdfbench.batches import generate_batch, validate_batch
from synthdfbench.cli import main
from synthdfbench.corrections import correct_run_attribution
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.reports import generate_experiment_report
from synthdfbench.schema_export import schema_for
from synthdfbench.storage import sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run
from synthdfbench.validation import validate_case


def recipe():
    return RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 8}),
                     mutator=PluginSelection(name="sqlite-demo-title-bitflip"))


def test_batch_cli_generates_distinct_seed_inputs_with_matching_controls(tmp_path, capsys):
    assert main(["batch", "--seeds", "11", "22", "--severities", "0.1", "0.4",
                 "--mutator", "sqlite-demo-title-bitflip", "--records", "8",
                 "--batch-id", "BATCH-CLI", "--output-dir", str(tmp_path)]) == 0
    output = Path(capsys.readouterr().out.strip())
    saved = validate_batch(output)
    assert saved.seeds == [11, 22] and saved.tool_status == "not_run"
    clean_hashes = []
    for entry in saved.experiments:
        document = json.loads((output / entry.path / "experiment.json").read_text(encoding="utf-8"))
        assert len(document["cases"]) == 3
        clean_hashes.append(document["clean_sha256"])
    assert clean_hashes[0] != clean_hashes[1]
    assert main(["validate-batch", str(output)]) == 0
    assert main(["batch", "--seeds", "11", "22", "--severities", "0.1", "--mutator", "sqlite-demo-title-bitflip",
                 "--batch-id", "BATCH-CLI", "--output-dir", str(tmp_path)]) == 1


def test_batch_fails_atomically_and_rejects_duplicates(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="unique"):
        generate_batch(recipe(), tmp_path, seeds=[11, 11], severities=[0.2], batch_id="BATCH-DUP")
    original = batches.generate_experiment
    count = 0

    def fail_second(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            raise RuntimeError("synthetic failure after first completed seed")
        return original(*args, **kwargs)

    monkeypatch.setattr(batches, "generate_experiment", fail_second)
    with pytest.raises(RuntimeError, match="second|first completed"):
        generate_batch(recipe(), tmp_path, seeds=[11, 22], severities=[0.2], batch_id="BATCH-ATOMIC")
    assert not (tmp_path / "BATCH-ATOMIC").exists()


def test_clean_batch_and_manifest_tampering(tmp_path):
    output = generate_batch(RunConfig(), tmp_path, seeds=[3, 4], severities=[], mode="extraction", batch_id="BATCH-CLEAN")
    assert validate_batch(output).mode == "extraction"
    (output / "batch.json").write_text((output / "batch.json").read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(SynthDFBenchError, match="batch.sha256"):
        validate_batch(output)
    assert schema_for(batches.BatchManifest)["properties"]["tool_status"]["const"] == "not_run"


@pytest.fixture
def sources(tmp_path):
    experiments = [
        generate_experiment(recipe().model_copy(update={"seed": seed}), tmp_path / "experiments",
                            severities=[0.2], experiment_id=f"EXP-CATALOG-{seed}")
        for seed in (11, 22)
    ]
    results = tmp_path / "results"
    tool = ToolDetails(name="Synthetic catalog fixture", version="1", settings={})
    runs = []
    for index, experiment in enumerate(experiments):
        document = json.loads((experiment / "experiment.json").read_text(encoding="utf-8"))
        case = experiment / document["cases"][0]["case_path"]
        csv_path = tmp_path / "fixture-export.csv"
        if index == 0:
            with closing(sqlite3.connect(case / validate_case(case).mutated.primary)) as db:
                cursor = db.execute("SELECT * FROM visits ORDER BY record_id")
                with csv_path.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow([value[0] for value in cursor.description])
                    writer.writerows(cursor)
        run = record_tool_run(case, RunObservation(tool=tool, status="success" if index == 0 else "failed",
            error=None if index == 0 else "Synthetic viewer failure", notes="Synthetic test fixture only"),
            results_path=csv_path if index == 0 else None, evaluate=index == 0,
            output_dir=results / experiment.name / "runs", run_id="RUN-SAME", experiment_dir=experiment)
        runs.append(run)
    generate_experiment_report(experiments[0], runs_dir=runs[0].parent,
        output_dir=results / experiments[0].name / "reports", report_id="REPORT-BEFORE-CORRECTION")
    case = experiments[0] / json.loads((experiments[0] / "experiment.json").read_text(encoding="utf-8"))["cases"][0]["case_path"]
    proof = tmp_path / "synthetic-source-proof.txt"
    proof.write_text("Synthetic source observation for correction test only", encoding="utf-8")
    correct_run_attribution(runs[0], input_kind="evidence", operator="Fixture operator", reason="Synthetic correction",
        basis="Synthetic observed source fixture; no actual GUI execution asserted", same_attempt=True,
        observed_input_sha256=sha256(case / validate_case(case).evidence.primary), supporting_files=[proof])
    return experiments, results, runs


def test_catalog_indexes_validated_corrected_records_once_and_preserves_null_metrics(sources, tmp_path, capsys):
    experiments, results, runs = sources
    original_hashes = [sha256(path / "run.json") for path in runs]
    (results / "reports").mkdir()
    output = catalog.build_catalog(experiments, results_root=results, output_dir=tmp_path / "catalog")
    summary = catalog.summarize_catalog(output)
    assert summary["counts"] == {"experiments": 2, "cases": 4, "runs": 2, "reports": 1}
    assert summary["source_coverage"] == {
        "results_root": str(results), "experiments_without_results_directory": [],
    }
    assert summary["scored_runs"] == summary["corrected_attempts"] == 1
    records = catalog.list_catalog(output, table="runs")
    assert len(records) == 2 and {row["run_id"] for row in records} == {"RUN-SAME"}
    good = next(row for row in records if row["status"] == "success")
    bad = next(row for row in records if row["status"] == "failed")
    assert good["input_kind"] == "evidence" and good["original_input_kind"] == "artifact"
    assert good["correction_count"] == 1 and good["tp"] == 8 and good["f1"] == 1
    assert bad["f1"] is bad["tp"] is bad["fn"] is None
    with closing(sqlite3.connect(output / "catalog.sqlite")) as db:
        document = json.loads(db.execute("SELECT document_json FROM runs WHERE status='success'").fetchone()[0])
    assert len(document["attribution_corrections"]) == 1
    assert [sha256(path / "run.json") for path in runs] == original_hashes
    assert main(["catalog-list", str(output), "--table", "runs", "--experiment-id", experiments[0].name]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    assert main(["catalog-summary", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["runs"] == 2


@pytest.mark.parametrize("location", [
    "missing", "file", "experiment-result", "empty-experiment-result", "runs", "reports",
    "project", "experiments",
])
def test_catalog_cli_rejects_explicit_invalid_results_roots(sources, tmp_path, capsys, location):
    experiments, results, runs = sources
    file_path = tmp_path / "plain-file"
    file_path.write_text("Synthetic file, not a results directory.", encoding="utf-8")
    empty_experiment_result = tmp_path / "no-attempts" / experiments[0].name
    empty_experiment_result.mkdir(parents=True)
    paths = {
        "missing": tmp_path / "missing-results",
        "empty-experiment-result": empty_experiment_result,
        "file": file_path,
        "experiment-result": results / experiments[0].name,
        "runs": runs[0].parent,
        "reports": results / experiments[0].name / "reports",
        "project": tmp_path,
        "experiments": experiments[0].parent,
    }
    output = tmp_path / "invalid-catalog"
    assert main(["catalog-build", str(experiments[0]), "--results-root", str(paths[location]),
                 "--output-dir", str(output)]) == 1
    diagnostic = capsys.readouterr().err.lower()
    assert "results root" in diagnostic
    if location == "project":
        assert str(results).lower() in diagnostic
    assert not output.exists()


def test_catalog_cli_accepts_genuinely_untested_experiment(tmp_path, monkeypatch, capsys):
    experiment = generate_experiment(recipe(), tmp_path / "experiments", severities=[0.2],
                                     experiment_id="EXP-UNTESTED")
    monkeypatch.chdir(tmp_path)
    empty_results = tmp_path / "custom-empty-results"
    empty_results.mkdir()
    for results, results_args in [
        (tmp_path / "results", []), (empty_results, ["--results-root", str(empty_results)]),
    ]:
        output = tmp_path / f"catalog-{results.name}"
        assert main(["catalog-build", str(experiment), "--output-dir", str(output), *results_args]) == 0
        cli = capsys.readouterr()
        assert Path(cli.out.strip()) == output
        assert "no results directory" in cli.err.lower() and experiment.name in cli.err
        summary = catalog.summarize_catalog(output)
        assert summary["counts"] == {"experiments": 1, "cases": 2, "runs": 0, "reports": 0}
        assert summary["source_coverage"] == {
            "results_root": str(results), "experiments_without_results_directory": [experiment.name],
        }
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["source_coverage"] == summary["source_coverage"]


def test_catalog_accepts_valid_results_next_to_a_renamed_input_folder(tmp_path):
    shared = tmp_path / "shared"
    created = generate_experiment(recipe(), shared, severities=[0.2], experiment_id="EXP-PORTABLE")
    experiment = created.rename(shared / "renamed-input")
    case = experiment / "cases/CASE-PORTABLE-CONTROL"
    record_tool_run(
        case, RunObservation(tool=ToolDetails(name="Synthetic reader"), status="failed",
                             error="Synthetic failed attempt"),
        output_dir=shared / created.name / "runs", run_id="RUN-SYNTHETIC",
    )
    snapshot = catalog.build_catalog([experiment], results_root=shared, output_dir=tmp_path / "catalog")
    summary = catalog.summarize_catalog(snapshot)
    assert summary["counts"] == {"experiments": 1, "cases": 2, "runs": 1, "reports": 0}
    assert summary["source_coverage"]["experiments_without_results_directory"] == []


def test_catalog_source_and_snapshot_tampering_are_rejected(sources, tmp_path):
    experiments, results, runs = sources
    output = catalog.build_catalog(experiments, results_root=results, output_dir=tmp_path / "catalog")
    with (output / "catalog.sqlite").open("ab") as stream:
        stream.write(b"changed snapshot")
    with pytest.raises(SynthDFBenchError, match="checksum"):
        catalog.summarize_catalog(output)
    export = next((runs[0] / "exports").iterdir())
    export.write_bytes(b"changed source")
    with pytest.raises(SynthDFBenchError):
        catalog.build_catalog(experiments, results_root=results, output_dir=tmp_path / "catalog-bad")
    assert not (tmp_path / "catalog-bad").exists()


def test_catalog_rejects_duplicate_ids_overlaps_and_existing_output(sources, tmp_path):
    experiments, results, runs = sources
    with pytest.raises(ValueError, match="unique"):
        catalog.build_catalog([experiments[0], experiments[0]], results_root=results, output_dir=tmp_path / "duplicate")
    with pytest.raises(ValueError, match="outside source"):
        catalog.build_catalog(experiments, results_root=results, output_dir=experiments[0] / "catalog")
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "keep.txt"
    sentinel.write_text("preserve", encoding="utf-8")
    with pytest.raises(SynthDFBenchError, match="already exists"):
        catalog.build_catalog(experiments, results_root=results, output_dir=output)
    assert sentinel.read_text(encoding="utf-8") == "preserve"


def test_catalog_refuses_source_changes_during_build(sources, tmp_path, monkeypatch):
    experiments, results, runs = sources
    original = catalog._create_database

    def add_attempt(path, data):
        original(path, data)
        case = Path(data["cases"][0]["directory"])
        record_tool_run(case, RunObservation(tool=ToolDetails(name="Synthetic additional attempt"),
            status="failed", error="Synthetic source-change fixture"), output_dir=runs[0].parent, run_id="RUN-ADDED")

    monkeypatch.setattr(catalog, "_create_database", add_attempt)
    with pytest.raises(SynthDFBenchError, match="sources changed"):
        catalog.build_catalog(experiments, results_root=results, output_dir=tmp_path / "changed")
    assert not (tmp_path / "changed").exists()
