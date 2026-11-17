"""Synthetic native-database fixtures; these tests never claim a GUI execution."""

import csv
import importlib.util
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import EvaluationReport, PluginSelection, RunConfig
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_runs import validate_tool_run
from synthdfbench.validation import validate_case


@pytest.fixture(scope="module")
def script():
    path = Path(__file__).resolve().parents[1] / "scripts/record_member5_autopsy.py"
    spec = importlib.util.spec_from_file_location("member5_autopsy_recording_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def source(tmp_path, script, request):
    generator = getattr(request, "param", "sqlite-chrome-history")
    wal = generator == "sqlite-chrome-wal"
    experiment = generate_experiment(
        RunConfig(generator=PluginSelection(name=generator, options={"records": 25, **({"transactions": 5} if wal else {})}),
                  mutator=PluginSelection(name="sqlite-wal-tail-truncate" if wal else "noop"),
                  image_builder=PluginSelection(name="fat16-image")),
        tmp_path / "experiments", severities=[0.25] if wal else [],
        mode="corruption" if wal else "extraction", experiment_id="EXP-AUTOPSY-FIXTURE",
    )
    entry = validate_experiment(experiment).cases[0]
    case = experiment / entry.case_path
    manifest = validate_case(case)
    image = case / manifest.evidence.primary
    alias = tmp_path / f"{entry.case_id}.dd"
    shutil.copyfile(image, alias)
    native = tmp_path / "synthetic-native.db"
    with closing(sqlite3.connect(native)) as db:
        db.execute("CREATE TABLE tsk_image_names(obj_id INTEGER, name TEXT)")
        db.execute("CREATE TABLE tsk_files(obj_id INTEGER,name TEXT,parent_path TEXT,data_source_obj_id INTEGER)")
        db.execute("INSERT INTO tsk_image_names VALUES (?,?)", (10, str(alias)))
        db.execute("INSERT INTO tsk_files VALUES (11,'history.sqlite','/',10)")
        db.commit()
    preparation = tmp_path / "results" / script.STUDY_ID / "preparation.json"
    preparation.parent.mkdir(parents=True)
    preparation.write_text(json.dumps({"cases": [{
        "case_id": entry.case_id, "case_directory": str(case), "experiment_id": experiment.name,
        "image": str(image), "image_sha256": sha256(image), "manifest_sha256": sha256(case / "manifest.json"),
    }]}), encoding="utf-8")
    provenance = tmp_path / "synthetic-provenance.json"
    provenance.write_text(json.dumps({"autopsy_db": str(native), "image_path": str(alias),
                                     "data_source_obj_id": 10, "file_obj_id": 11}), encoding="utf-8")
    export = tmp_path / "synthetic-urls.csv"
    private = tmp_path / "private-fixture-query"
    private.mkdir()
    for name in manifest.mutated.files:
        shutil.copyfile(case / name, private / Path(name).name)
    with closing(sqlite3.connect(private / Path(manifest.mutated.primary).name)) as db:
        cursor = db.execute("SELECT id,url,title,visit_count,typed_count,last_visit_time,hidden FROM urls ORDER BY id")
        with export.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow([column[0] for column in cursor.description])
            writer.writerows(cursor)
    return tmp_path, entry.case_id, provenance, export, alias


def record(script, source, **overrides):
    root, case_id, provenance, export, alias = source
    options = {"provenance": provenance, "observed_gui": True, "csv_path": export,
               "observation": "Synthetic recording test only; no native GUI was executed."}
    options.update(overrides)
    return script.record_autopsy(root, case_id, **options)


@pytest.mark.parametrize("source", ["sqlite-chrome-history", "sqlite-chrome-wal"], indirect=True)
def test_preserves_native_export_and_verifies_alias_source_provenance(script, source):
    original = source[3].read_bytes()
    run_dir = record(script, source)
    run = validate_tool_run(run_dir)
    assert run.input_kind == "evidence"
    assert run.tool.name == "Autopsy SQLite viewer" and run.tool.version == "4.23.1"
    assert run.performed_at is None
    assert run.status == "success" and run.metrics.true_positives == 25
    assert (run_dir / run.results.path).read_bytes() == original == source[3].read_bytes()
    snapshot = next(item for item in run.attachments if item.original_name == "verified-autopsy-source.json")
    trace = json.loads((run_dir / snapshot.path).read_text(encoding="utf-8"))
    assert trace["observed_native_image_path"] == str(source[4])
    assert trace["image_sha256"] == sha256(source[4])
    assert trace["native_history_file"]["obj_id"] == 11
    report = read_model(run_dir / run.evaluation.path, EvaluationReport)
    case = Path(run.case.directory)
    if validate_case(case).plugins.generator.name == "sqlite-chrome-wal":
        assert report.evaluator.name == "sqlite-wal-urls-csv" and report.parameters == {}
        assert report.expected_results.sha256 == sha256(case / "expected_results.json")
    else:
        assert report.evaluator.name == "generic-csv" and report.expected_results is None


def test_malformed_native_export_stays_observed_and_unscored(script, source):
    source[3].write_bytes(b'"id","url","title","visit_count","last_visit_time"\n"1","https://x","bad"quote",1,2\n')
    raw = source[3].read_bytes()
    run_dir = record(script, source)
    run = validate_tool_run(run_dir)
    assert run.status == "success" and run.results is not None
    assert run.evaluation is run.metrics is None
    assert "preserved observed export remains unscored" in run.notes
    assert (run_dir / run.results.path).read_bytes() == raw


def test_inapplicable_narrow_normalization_does_not_rewrite_native_export(script, source):
    raw = source[3].read_bytes()
    run_dir = record(script, source, normalization="autopsy-sqlite-title-quotes-v1")
    run = validate_tool_run(run_dir)
    assert run.status == "success" and run.evaluation is run.metrics is None
    assert run.result_processing is None
    assert "normalization is inapplicable" in run.notes
    assert (run_dir / run.results.path).read_bytes() == raw


def test_failed_viewer_is_unscored_with_actual_supplied_error(script, source):
    run_dir = record(script, source, csv_path=None, failed=True, error="Synthetic viewer error fixture")
    run = validate_tool_run(run_dir)
    assert run.status == "failed" and run.error == "Synthetic viewer error fixture"
    assert run.results is run.evaluation is run.metrics is None
    assert run.attachments


@pytest.mark.parametrize("change,match", [
    ({"data_source_obj_id": 99}, "exact image path"),
    ({"file_obj_id": 99}, "file_obj_id"),
])
def test_incorrect_native_source_trace_is_rejected(script, source, change, match):
    document = json.loads(source[2].read_text(encoding="utf-8"))
    document.update(change)
    source[2].write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        record(script, source)


def test_changed_image_alias_is_rejected_and_gui_confirmation_is_required(script, source):
    with pytest.raises(ValueError, match="explicitly confirm"):
        record(script, source, observed_gui=False)
    source[4].write_bytes(b"wrong source")
    with pytest.raises(ValueError, match="byte-identical"):
        record(script, source)
