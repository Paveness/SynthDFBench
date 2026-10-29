"""Independent Chrome table extraction checks; all exports here are synthetic.

These checks create temporary cases only. They do not execute Autopsy or assert
that a particular Autopsy version can produce the required export.
"""

import csv
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from synthdfbench.config import load_config
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import EvaluationReport, GroundTruth, PluginSelection
from synthdfbench.storage import read_model, sha256


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLES = PROJECT / "examples"
EXPERIMENT_ID = "EXP-CHROME-EXTRACT-001"
CASE_ID = "CASE-CHROME-EXTRACT-001-CONTROL"
COLUMNS = ["id", "url", "title", "visit_count", "typed_count", "last_visit_time", "hidden"]
OPTIONS = {
    "column_map": {
        "record_id": "id", "url": "url", "title": "title",
        "visit_count": "visit_count", "timestamp": "last_visit_time",
    },
    "match_fields": ["record_id"],
    "compare_fields": ["url", "title", "visit_count", "timestamp"],
    "timestamp_fields": {
        "timestamp": {
            "truth_format": "iso8601", "result_format": "chrome_us", "naive_timezone": "UTC",
        },
    },
    "field_types": {"visit_count": "integer"},
    "duplicate_policy": "count-fp",
}


def independent_chrome_us(value):
    """Test oracle: integer calendar arithmetic, with naive truth explicitly UTC."""
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    delta = instant.astimezone(timezone.utc) - datetime(1601, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def snapshot(root):
    return {path.relative_to(root).as_posix(): sha256(path)
            for path in root.rglob("*") if path.is_file()}


def write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def helper():
    path = EXAMPLES / "prepare_chrome_extraction.py"
    spec = importlib.util.spec_from_file_location("chrome_extraction_test_helper", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def experiment(tmp_path):
    settings = load_config(EXAMPLES / "chrome-extraction.toml")
    return generate_experiment(
        settings.run, tmp_path / "experiments", experiment_id=EXPERIMENT_ID,
        severities=[], mode="extraction",
    )


def inputs(experiment):
    entry = validate_experiment(experiment).cases[0]
    case = experiment / entry.case_path
    return case, case / "ground_truth.json", experiment / entry.artifact_path


def rows_from_truth(experiment):
    """Pre-tool expected semantics; never derive expected rows from a CSV or DB."""
    _, truth_path, _ = inputs(experiment)
    truth = read_model(truth_path, GroundTruth)
    return [{
        "id": record.record_id,
        "url": record.fields["url"],
        "title": record.fields["title"],
        "visit_count": record.fields["visit_count"],
        "typed_count": 0,
        "last_visit_time": independent_chrome_us(record.fields["timestamp"]),
        "hidden": 0,
    } for record in truth.records]


def synthetic_csv(path, rows, columns=COLUMNS):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows([[row[name] for name in columns] for row in rows])
    return path


def evaluate_synthetic(experiment, export, output):
    case, _, _ = inputs(experiment)
    options = json.loads((EXAMPLES / "chrome-extraction-options.json").read_text(encoding="utf-8"))
    report = evaluate_case(case, export, evaluator=PluginSelection(name="generic-csv", options=options),
                           output=output)
    return read_model(report, EvaluationReport)


def refresh_test_inventory(experiment):
    """Deliberately rehash synthetic cases to distinguish semantics from checksums.

    This is adversarial test setup, never a repair to real evidence/provenance.
    Expected record values remain untouched unless a test explicitly changes them.
    """
    report_path = experiment / "experiment.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    case = experiment / report["cases"][0]["case_path"]
    manifest_path = case / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    mutated = case / manifest["mutated"]["primary"]
    with zipfile.ZipFile(case / manifest["evidence"]["primary"], "w") as archive:
        archive.write(mutated, "history.sqlite")
    mutation_path = case / "mutation.json"
    mutation = json.loads(mutation_path.read_text(encoding="utf-8"))
    for key, bundle, prefix in (("before", "clean", "artifacts/clean/"),
                                ("after", "mutated", "artifacts/mutated/")):
        mutation[key] = {name.removeprefix(prefix): sha256(case / name)
                         for name in manifest[bundle]["files"]}
    write_json(mutation_path, mutation)
    for entry in manifest["files"]:
        path = case / entry["path"]
        entry["sha256"], entry["size_bytes"] = sha256(path), path.stat().st_size
    write_json(manifest_path, manifest)
    checksums = {entry["path"]: entry["sha256"] for entry in manifest["files"]}
    checksums["manifest.json"] = sha256(manifest_path)
    (case / "checksums.sha256").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(checksums.items())), encoding="utf-8",
    )
    report["clean_sha256"] = {name: sha256(case / name) for name in manifest["clean"]["files"]}
    truth = json.loads((case / "ground_truth.json").read_text(encoding="utf-8"))
    truth.pop("case_id")
    truth["records"] = sorted(truth["records"], key=lambda record: record["record_id"])
    canonical = json.dumps(truth, sort_keys=True, ensure_ascii=False, allow_nan=False,
                           separators=(",", ":")).encode("utf-8")
    report["ground_truth_content_sha256"] = hashlib.sha256(canonical).hexdigest()
    report["cases"][0]["manifest_sha256"] = sha256(manifest_path)
    write_json(report_path, report)
    (experiment / "experiment.sha256").write_text(
        f"{sha256(report_path)}  experiment.json\n", encoding="utf-8",
    )
    # Essential assertion: rejection below must not be merely a stale hash failure.
    validate_experiment(experiment)


def test_default_recipe_identity_clean_rows_and_evidence_scope(experiment):
    settings = load_config(EXAMPLES / "chrome-extraction.toml")
    assert settings.run.seed == 12345
    assert settings.run.severity == 0
    assert settings.run.generator.name == "sqlite-chrome-history"
    assert settings.run.generator.options == {"records": 100}
    assert settings.run.mutator.name == "noop"
    assert settings.run.image_builder.name == "zip-bundle"
    report = validate_experiment(experiment)
    assert report.experiment_id == EXPERIMENT_ID
    assert report.mode == "extraction"
    assert len(report.cases) == 1
    assert (report.cases[0].case_id, report.cases[0].role, report.cases[0].severity,
            report.cases[0].tool_status) == (CASE_ID, "control", 0, "not_run")
    case, truth_path, database = inputs(experiment)
    truth = read_model(truth_path, GroundTruth)
    assert truth.profile == "chrome-history"
    assert len(truth.records) == 100
    assert len({record.record_id for record in truth.records}) == 100
    assert database.name == "history.sqlite"
    assert database.read_bytes() == (case / "artifacts/clean/history.sqlite").read_bytes()
    mutation = json.loads((case / "mutation.json").read_text(encoding="utf-8"))
    assert mutation["changes"] == []
    assert mutation["before"] == mutation["after"]
    with zipfile.ZipFile(experiment / report.cases[0].evidence_path) as archive:
        assert archive.namelist() == ["history.sqlite"]
        assert archive.read("history.sqlite") == database.read_bytes()
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        database_rows = connection.execute(
            "SELECT id,url,title,visit_count,last_visit_time FROM urls ORDER BY id").fetchall()
    expected = {row["id"]: (row["url"], row["title"], row["visit_count"], row["last_visit_time"])
                for row in rows_from_truth(experiment)}
    assert {str(row[0]): tuple(row[1:]) for row in database_rows} == expected


def test_options_declare_full_exact_mapping_without_text_normalization():
    options = json.loads((EXAMPLES / "chrome-extraction-options.json").read_text(encoding="utf-8"))
    assert {key: options[key] for key in OPTIONS} == OPTIONS
    assert options.get("strip_fields", []) == []
    assert options.get("null_values", [""]) == [""]


@pytest.mark.parametrize("value, expected", [
    ("1601-01-01T00:00:00", 0),
    ("1970-01-01T00:00:00", 11644473600000000),
    ("2000-01-01T00:00:00", 12591158400000000),
    ("2026-01-01T00:00:00", 13411699200000000),
    ("2026-01-01T00:00:00.000001", 13411699200000001),
    ("2026-01-01T08:00:00.000001+08:00", 13411699200000001),
])
def test_integer_epoch_converter_uses_known_anchors(helper, value, expected):
    assert independent_chrome_us(value) == expected
    assert helper.iso_to_chrome_us(value) == expected
    assert isinstance(helper.iso_to_chrome_us(value), int)


def test_reference_is_complete_truth_linked_read_only_and_has_no_tool_run(helper, experiment, tmp_path):
    case, truth_path, database = inputs(experiment)
    before = snapshot(experiment)
    expected_path = helper.prepare_reference(experiment, tmp_path / "results")
    assert expected_path == tmp_path / "results" / EXPERIMENT_ID / "reference/expected.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    assert expected["reference_only"] is True
    assert expected["task_id"] == "CHROME-URLS-EXTRACTION-001"
    assert expected["description"]
    assert (expected["experiment_id"], expected["case_id"], expected["table"]) == (
        EXPERIMENT_ID, CASE_ID, "urls")
    assert expected["evaluator"] == "generic-csv"
    assert {key: expected["evaluator_options"][key] for key in OPTIONS} == OPTIONS
    truth = read_model(truth_path, GroundTruth)
    assert expected["record_count"] == len(expected["records"]) == len(truth.records) == 100
    assert {record["record_id"]: record["fields"] for record in expected["records"]} == {
        record.record_id: record.fields for record in truth.records}
    assert {record["record_id"]: record["last_visit_time"] for record in expected["records"]} == {
        record.record_id: independent_chrome_us(record.fields["timestamp"]) for record in truth.records}
    for key, path in (("ground_truth", truth_path), ("submitted_database", database)):
        assert expected["sources"][key]["sha256"] == sha256(path)
        assert (experiment / expected["sources"][key]["path"]).resolve() == path.resolve()
    assert expected["sources"]["experiment_manifest_sha256"] == sha256(experiment / "experiment.json")
    assert expected["expected_metrics"] == {
        "true_positives": 100, "false_positives": 0, "false_negatives": 0,
        "precision": 1.0, "recall": 1.0, "f1": 1.0,
    }
    destination = tmp_path / "results" / EXPERIMENT_ID
    assert (destination / "autopsy/csv").is_dir()
    assert list((destination / "autopsy/csv").iterdir()) == []
    assert snapshot(destination) == {"reference/expected.json": sha256(expected_path)}
    assert snapshot(experiment) == before
    assert not (case / "evaluations").exists()


def test_preparation_opens_read_only_sqlite_and_performs_integrity_and_full_query(
        helper, experiment, tmp_path, monkeypatch):
    original_connect = sqlite3.connect
    calls, statements = [], []

    def audited_connect(database, *args, **kwargs):
        calls.append((str(database), kwargs.get("uri")))
        connection = original_connect(database, *args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(sqlite3, "connect", audited_connect)
    helper.prepare_reference(experiment, tmp_path / "results")
    assert calls
    assert all("mode=ro" in database and uri is True for database, uri in calls)
    statements = [statement.lower().replace('"', "") for statement in statements]
    assert any("integrity_check" in statement for statement in statements)
    assert any("from urls" in statement and ("select *" in statement or all(
        column in statement for column in ("id", "url", "title", "visit_count", "last_visit_time")))
        for statement in statements)


@pytest.mark.parametrize("change, expected", [
    ("correct", (100, 0, 0)), ("reordered", (100, 0, 0)), ("missing", (99, 0, 1)),
    ("title", (99, 1, 1)), ("count", (99, 1, 1)), ("time", (99, 1, 1)),
    ("duplicate", (100, 1, 0)), ("unknown", (100, 1, 0)),
    ("id_whitespace", (99, 1, 1)), ("title_whitespace", (99, 1, 1)),
    ("url_case", (99, 1, 1)),
])
def test_full_seven_column_synthetic_csv_scoring(experiment, tmp_path, change, expected):
    rows = rows_from_truth(experiment)
    columns = list(COLUMNS)
    if change == "reordered":
        rows.reverse()
        columns.reverse()
    elif change == "missing":
        rows.pop()
    elif change == "title":
        rows[0]["title"] = "Wrong synthetic title"
    elif change == "count":
        rows[0]["visit_count"] += 1
    elif change == "time":
        rows[0]["last_visit_time"] += 1_000_000
    elif change == "duplicate":
        rows.append(dict(rows[0]))
    elif change == "unknown":
        rows.append({**rows[0], "id": "unexpected-synthetic-id"})
    elif change == "id_whitespace":
        rows[0]["id"] += " "
    elif change == "title_whitespace":
        rows[0]["title"] = " " + rows[0]["title"]
    elif change == "url_case":
        rows[0]["url"] = rows[0]["url"].upper()
    # These two real urls columns are explicitly outside this task's comparison.
    rows[0]["typed_count"], rows[0]["hidden"] = 999, 1
    export = synthetic_csv(tmp_path / "synthetic-viewer.csv", rows, columns)
    before, export_bytes = snapshot(experiment), export.read_bytes()
    report = evaluate_synthetic(experiment, export, tmp_path / "synthetic-evaluation.json")
    metrics = report.metrics
    assert (metrics.true_positives, metrics.false_positives, metrics.false_negatives) == expected
    assert report.diagnostics["ignored_result_columns"] == sorted(["typed_count", "hidden"])
    assert report.diagnostics["partial_field_comparison"] is False
    if change in {"correct", "reordered"}:
        assert (metrics.precision, metrics.recall, metrics.f1) == (1.0, 1.0, 1.0)
    assert snapshot(experiment) == before
    assert export.read_bytes() == export_bytes


@pytest.mark.parametrize("malformation", ["missing_title", "duplicate_header", "time", "row_width"])
def test_malformed_export_rejects_without_an_evaluation(experiment, tmp_path, malformation):
    rows = rows_from_truth(experiment)
    columns = [name for name in COLUMNS if name != "title"] if malformation == "missing_title" else COLUMNS
    if malformation == "time":
        rows[0]["last_visit_time"] = "not-a-Chrome-integer"
    export = synthetic_csv(tmp_path / "synthetic-invalid.csv", rows, columns)
    if malformation == "duplicate_header":
        text = export.read_text(encoding="utf-8")
        export.write_text(text.replace("typed_count", "title", 1), encoding="utf-8")
    elif malformation == "row_width":
        with export.open("a", encoding="utf-8") as stream:
            stream.write("too,few,columns\n")
    output = tmp_path / "must-not-exist.json"
    with pytest.raises(SynthDFBenchError):
        evaluate_synthetic(experiment, export, output)
    assert not output.exists()


@pytest.mark.parametrize("statement", [
    "UPDATE urls SET title='Falsified but rehashed title' WHERE id=1",
    "UPDATE urls SET visit_count=visit_count+1 WHERE id=1",
    "UPDATE urls SET last_visit_time=last_visit_time+1 WHERE id=1",
    "DELETE FROM urls WHERE id=1",
    "INSERT INTO urls SELECT 9999,url,title,visit_count,typed_count,last_visit_time,hidden FROM urls WHERE id=1",
])
def test_semantic_mismatch_rejects_even_with_consistent_rehashed_inventories(
        helper, experiment, tmp_path, statement):
    case, _, database = inputs(experiment)
    for path in (database, case / "artifacts/clean/history.sqlite"):
        with closing(sqlite3.connect(path)) as connection:
            connection.execute(statement)
            connection.commit()
    refresh_test_inventory(experiment)
    before = snapshot(experiment)
    with pytest.raises((SynthDFBenchError, ValueError)):
        helper.prepare_reference(experiment, tmp_path / "results")
    assert snapshot(experiment) == before
    assert not (tmp_path / "results" / EXPERIMENT_ID).exists()


def test_reference_follows_validated_semantic_truth_instead_of_regenerating_seed(
        helper, experiment, tmp_path):
    case, truth_path, database = inputs(experiment)
    truth = json.loads(truth_path.read_text(encoding="utf-8"))
    record = truth["records"][0]
    record["fields"]["title"] = '  Independent "truth" — 中文  '
    record["fields"]["timestamp"] = "2026-01-01T00:00:00.000001"
    write_json(truth_path, truth)
    for path in (database, case / "artifacts/clean/history.sqlite"):
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("UPDATE urls SET title=?,last_visit_time=? WHERE id=?", (
                record["fields"]["title"], 13411699200000001, int(record["record_id"])))
            connection.commit()
    refresh_test_inventory(experiment)
    expected_path = helper.prepare_reference(experiment, tmp_path / "results")
    records = json.loads(expected_path.read_text(encoding="utf-8"))["records"]
    prepared = next(value for value in records if value["record_id"] == record["record_id"])
    assert prepared["fields"] == record["fields"]
    assert prepared["last_visit_time"] == 13411699200000001


def test_explicit_record_count_is_reported_from_validated_truth(helper, tmp_path):
    settings = load_config(EXAMPLES / "chrome-extraction.toml", {"records": 3})
    experiment = generate_experiment(settings.run, tmp_path / "experiments",
                                     experiment_id="EXP-THREE", severities=[], mode="extraction")
    path = helper.prepare_reference(experiment, tmp_path / "results")
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert expected["record_count"] == len(expected["records"]) == 3
    assert expected["expected_metrics"]["true_positives"] == 3


@pytest.mark.parametrize("field, value", [
    ("experiment_id", "../ESCAPE"), ("case_path", "../outside"),
    ("artifact_path", "../outside.sqlite"),
])
def test_unsafe_manifest_ids_and_paths_cannot_publish(helper, experiment, tmp_path, field, value):
    path = experiment / "experiment.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    if field == "experiment_id":
        report[field] = value
    else:
        report["cases"][0][field] = value
    write_json(path, report)
    (experiment / "experiment.sha256").write_text(
        f"{sha256(path)}  experiment.json\n", encoding="utf-8")
    before = snapshot(experiment)
    with pytest.raises((SynthDFBenchError, ValueError)):
        helper.prepare_reference(experiment, tmp_path / "results")
    assert snapshot(experiment) == before
    assert not (tmp_path / "results").exists()


def test_publication_failure_leaves_no_partial_reference(helper, experiment, tmp_path, monkeypatch):
    before = snapshot(experiment)
    attempted = []

    def fail_publication(source, destination):
        attempted.append((source, destination))
        raise OSError("synthetic publication failure")

    monkeypatch.setattr(Path, "rename", fail_publication)
    with pytest.raises(OSError, match="synthetic publication failure"):
        helper.prepare_reference(experiment, tmp_path / "results")
    assert attempted
    assert not (tmp_path / "results" / EXPERIMENT_ID).exists()
    assert snapshot(tmp_path / "results") == {}
    assert snapshot(experiment) == before


@pytest.mark.parametrize("collision", ["reference", "autopsy", "file"])
def test_existing_output_is_never_overwritten(helper, experiment, tmp_path, collision):
    results = tmp_path / "results"
    destination = results / EXPERIMENT_ID
    if collision == "file":
        results.mkdir()
        destination.write_text("existing result file", encoding="utf-8")
    else:
        (destination / collision).mkdir(parents=True)
        (destination / collision / "keep.txt").write_text("existing evidence", encoding="utf-8")
    before = snapshot(results)
    evidence_before = snapshot(experiment)
    with pytest.raises((SynthDFBenchError, ValueError, FileExistsError)):
        helper.prepare_reference(experiment, results)
    assert snapshot(results) == before
    assert snapshot(experiment) == evidence_before


@pytest.mark.parametrize("location", ["experiment", "evidence", "artifact", "ancestor"])
def test_evidence_output_overlap_is_rejected(helper, experiment, tmp_path, location):
    case, _, database = inputs(experiment)
    results = {
        "experiment": experiment,
        "evidence": case / "evidence",
        "artifact": database.parent,
        "ancestor": experiment.parent,
    }[location]
    before = snapshot(experiment)
    with pytest.raises((SynthDFBenchError, ValueError)):
        helper.prepare_reference(experiment, results)
    assert snapshot(experiment) == before
    assert not (results / EXPERIMENT_ID / "reference/expected.json").exists()


@pytest.mark.parametrize("target", ["experiment", "results", "truth", "database"])
def test_symlink_inputs_and_output_roots_are_rejected(helper, experiment, tmp_path, target):
    case, truth_path, database = inputs(experiment)
    input_path, results = experiment, tmp_path / "results"
    if target == "experiment":
        link, original = tmp_path / "experiment-link", experiment
    elif target == "results":
        original = tmp_path / "real-results"
        original.mkdir()
        link, results = tmp_path / "results-link", tmp_path / "results-link"
    else:
        link = truth_path if target == "truth" else database
        original = tmp_path / ("saved-" + link.name)
        original.write_bytes(link.read_bytes())
        link.unlink()
    try:
        link.symlink_to(original, target_is_directory=original.is_dir())
    except OSError as exc:
        pytest.skip(f"This Windows session cannot create symbolic links: {exc}")
    if target == "experiment":
        input_path = link
    before = snapshot(experiment)
    with pytest.raises((SynthDFBenchError, ValueError)):
        helper.prepare_reference(input_path, results)
    assert snapshot(experiment) == before
    assert not (results / EXPERIMENT_ID).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction check")
@pytest.mark.parametrize("target", ["experiment", "results", "results_ancestor"])
def test_windows_junction_aliases_cannot_hide_input_output_paths(
        helper, experiment, tmp_path, target):
    # Junctions exercise Windows directory-alias rejection without requiring
    # symbolic-link privileges; all endpoints remain inside this temporary root.
    import _winapi

    link = tmp_path / "junction"
    actual = experiment if target == "experiment" else tmp_path / "actual-results"
    if target != "experiment":
        actual.mkdir()
    _winapi.CreateJunction(str(actual), str(link))
    input_path = link if target == "experiment" else experiment
    results = tmp_path / "results" if target == "experiment" else link
    if target == "results_ancestor":
        results /= "nested"
    before = snapshot(experiment)
    try:
        with pytest.raises((SynthDFBenchError, ValueError)):
            helper.prepare_reference(input_path, results)
        assert snapshot(experiment) == before
        assert not (results / EXPERIMENT_ID).exists()
    finally:
        link.rmdir()


def test_cli_uses_this_checkout_and_prepares_no_export_or_observation(tmp_path):
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(PROJECT / "src")
    generated = subprocess.run([
        sys.executable, "-m", "synthdfbench", "experiment", "--config",
        str(EXAMPLES / "chrome-extraction.toml"), "--clean-only", "--experiment-id", EXPERIMENT_ID,
        "--output-dir", str(tmp_path / "experiments"),
    ], cwd=tmp_path, env=environment, capture_output=True, text=True)
    assert generated.returncode == 0, generated.stderr
    experiment = Path(generated.stdout.strip())
    assert experiment.resolve() == (tmp_path / "experiments" / EXPERIMENT_ID).resolve()
    prepared = subprocess.run([
        sys.executable, str(EXAMPLES / "prepare_chrome_extraction.py"), str(experiment),
        "--results-root", str(tmp_path / "results"),
    ], cwd=tmp_path, env=environment, capture_output=True, text=True)
    assert prepared.returncode == 0, prepared.stderr
    destination = tmp_path / "results" / EXPERIMENT_ID
    expected = destination / "reference/expected.json"
    assert expected.is_file()
    assert snapshot(destination) == {"reference/expected.json": sha256(expected)}
    assert list((destination / "autopsy/csv").iterdir()) == []
