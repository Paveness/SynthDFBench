"""Integrated WAL generation, mutation, packaging, preservation and byte audits."""
import csv
import json
import logging
import sqlite3
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from synthdfbench.config import Settings
from synthdfbench.dashboard_creation import CreationJobs
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_extraction import ExtractionJobs
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import ArtifactSet, EvaluationReport, GroundTruth, MutationLog, PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.member3_wal import FORMAT, GENERATOR, OPERATORS, WALHistoryOptions, WALPayloadOptions
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reproducibility import reproduce_case
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case
from synthdfbench.wal_acceptance import PLANS, audit_wal_case, run_acceptance, sqlite_pair_rows
from test_fat16_image import read_image
from test_member3_acceptance import reseal_mutation, requires_full_sqlite

pytestmark = requires_full_sqlite


def run_config(operator=OPERATORS[0], options=None, *, workload="mixed", severity=0.25, builder="zip-bundle"):
    return RunConfig(seed=12345, severity=severity,
        generator=PluginSelection(name=GENERATOR, options={"records": 80, "transactions": 8, "workload": workload}),
        mutator=PluginSelection(name=operator, options=options or {}),
        image_builder=PluginSelection(name=builder))


def create_case(root, operator=OPERATORS[0], options=None, *, workload="mixed", severity=.25, case_id="CASE-WAL"):
    return generate_case(Settings(output_dir=root, run=run_config(operator, options, workload=workload, severity=severity)), case_id=case_id)


def file_hashes(root):
    return {path.relative_to(root).as_posix(): sha256(path) for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("workload", ["title-updates", "mixed"])
@pytest.mark.parametrize("operator,options", PLANS)
@pytest.mark.parametrize("severity", [0.0, .000001, .25, 1.0])
def test_every_wal_variant_has_independent_physical_truth_and_preservation_audit(tmp_path, workload, operator, options, severity):
    case = create_case(tmp_path, operator, options, workload=workload, severity=severity)
    before = file_hashes(case)
    row = audit_wal_case(case)
    assert row["all_checks_passed"] and all(row["checks"].values())
    assert row["case_inventory_before"] == row["case_inventory_after"] == before == file_hashes(case)
    assert row["ground_truth_records"] == 80
    assert row["checks"]["truth_differs_from_checkpointed_baseline"]
    if severity <= .000001:
        assert row["selected_units"] == 0 and row["clean_sha256"] == row["mutated_sha256"]
    if severity == 1.0 and operator == OPERATORS[0]:
        assert row["mutated_wal_bytes"] == 32
        assert row["wal_scan"]["reader_frame_count"] == 0
    if severity == 1.0 and operator == OPERATORS[1]:
        assert row["wal_scan"]["trailing_bytes"] == 1
    if severity > .000001 and operator == OPERATORS[2]:
        assert row["checksum_bytes_overwritten"] > 0 if options["checksum_policy"] == "recompute" else row["checksum_bytes_overwritten"] == 0


@pytest.mark.parametrize("operator,options", PLANS)
def test_wal_experiments_reproduce_both_files_and_final_truth(tmp_path, operator, options):
    experiment = generate_experiment(run_config(operator, options), tmp_path / "experiments", severities=[.25, 1.0], experiment_id="EXP-WAL")
    manifest = validate_experiment(experiment)
    assert len(manifest.clean.files) == 2 and len(manifest.clean_sha256) == 2
    source = experiment / manifest.cases[1].case_path
    before = file_hashes(experiment)
    replay = reproduce_case(source, tmp_path / "replays", case_id="CASE-WAL-REPLAY")
    assert audit_wal_case(replay)["all_checks_passed"]
    assert before == file_hashes(experiment)


@pytest.mark.parametrize("operator,options", PLANS)
def test_dashboard_creates_and_loads_wal_cases_and_explains_reader_boundary(tmp_path, operator, options):
    store = DashboardStore(tmp_path)
    jobs = CreationJobs(store)
    run = run_config(operator, options)
    catalog = jobs.options()["plugins"]
    assert GENERATOR in [row["name"] for row in catalog["generator"]]
    assert set(OPERATORS) <= {row["name"] for row in catalog["mutator"]}
    jobs.start({"request_id": str(uuid4()), "experiment_id": "EXP-WAL-GUI", "seed": "12345",
                "generator": run.generator.model_dump(), "mutator": run.mutator.model_dump(),
                "image_builder": run.image_builder.model_dump(), "severities": [.25]})
    jobs.close()
    job = jobs.latest()
    assert job["status"] == "succeeded", job["message"]
    before = file_hashes(tmp_path)
    data = store.load(job["key"])
    assert data["integrity"] == "verified"
    assert all(row["artifact_format"] == FORMAT for row in data["cases"])
    assert all(len(row["artifact_files"]) == 2 and any(name.endswith("-wal") for name in row["artifact_files"]) for row in data["cases"])
    extraction = ExtractionJobs(store)
    try:
        choice = extraction.options(job["key"], data["cases"][0]["case_id"])
        assert not choice["eligible"] and "WAL" in choice["reason"]
    finally:
        extraction.close()
    assert file_hashes(tmp_path) == before


@pytest.mark.parametrize("values", [{"records": 0}, {"transactions": 0}, {"transactions": True},
    {"records": 20, "transactions": 8}, {"workload": "unknown"}, {"updates_per_transaction": 9}, {"unexpected": 1}])
def test_wal_generator_rejects_invalid_and_insufficient_plans(values):
    with pytest.raises(ValidationError):
        WALHistoryOptions(**values)


def test_wal_guards_preserve_source_and_existing_outputs(tmp_path):
    case = create_case(tmp_path / "cases")
    original = case / "artifacts/clean"
    source = ArtifactSet(format=FORMAT, primary="history.sqlite", files=["history.sqlite", "history.sqlite-wal"])
    before = file_hashes(case)
    output = tmp_path / "output"
    output.mkdir()
    context = PluginContext("CASE-DIRECT", 12345, output, logging.getLogger(__name__))
    for operator, settings in PLANS:
        plugin, options = default_registry().resolve("mutator", PluginSelection(name=operator, options=settings))
        for invalid in (ArtifactSet(format="sqlite", primary=source.primary, files=source.files),
                        ArtifactSet(format=FORMAT, primary=source.primary, files=[source.primary])):
            with pytest.raises(SynthDFBenchError, match="exactly"):
                plugin.mutate(context, invalid, original, .25, options)
        for suffix in ("-shm", "-journal"):
            sidecar = original / (source.primary + suffix)
            sidecar.write_bytes(b"unaccepted sidecar")
            try:
                with pytest.raises(SynthDFBenchError, match="offline"):
                    plugin.mutate(context, source, original, .25, options)
            finally:
                sidecar.unlink()
        for level in (-.1, 1.1, True, float("nan")):
            with pytest.raises(ValidationError):
                plugin.mutate(context, source, original, level, options)
        sentinel = output / "history.sqlite-wal"
        sentinel.write_bytes(b"preserve existing output")
        try:
            with pytest.raises(FileExistsError):
                plugin.mutate(context, source, original, .25, options)
            assert not (output / "history.sqlite").exists()
            assert sentinel.read_bytes() == b"preserve existing output"
        finally:
            sentinel.unlink()
    assert file_hashes(case) == before and not list(output.iterdir())


def test_zero_wal_controls_bypass_payload_discovery_and_bad_clean_wal_is_rejected(tmp_path):
    case = create_case(tmp_path / "cases", severity=0.0)
    source_dir = case / "artifacts/clean"
    source = ArtifactSet(format=FORMAT, primary="history.sqlite", files=["history.sqlite", "history.sqlite-wal"])
    plugin, options = default_registry().resolve("mutator", PluginSelection(name=OPERATORS[2]))
    output = tmp_path / "direct"
    output.mkdir()
    context = PluginContext("CASE-ZERO", 12345, output, logging.getLogger(__name__))
    with patch("synthdfbench.contrib.member3.mutations.wal_payload_overwrite.discover_frame_targets", side_effect=AssertionError("must bypass")):
        result = plugin.mutate(context, source, source_dir, 0.0, options)
    assert not result.changes
    wal = source_dir / "history.sqlite-wal"
    pristine = wal.read_bytes()
    corrupt = bytearray(pristine)
    corrupt[-1] ^= 1
    wal.write_bytes(corrupt)
    rejected = tmp_path / "rejected"
    rejected.mkdir()
    try:
        with pytest.raises(SynthDFBenchError, match="checksum"):
            plugin.mutate(PluginContext("CASE-BAD", 1, rejected, context.logger), source, source_dir, 0.0, options)
        assert not list(rejected.iterdir())
    finally:
        wal.write_bytes(pristine)
    validate_case(case)


@pytest.mark.parametrize("kind", ["ownership", "rounding", "checksum", "duplicate-range"])
def test_independent_auditor_rejects_checksum_consistent_false_wal_logs(tmp_path, kind):
    operator = OPERATORS[0] if kind == "rounding" else OPERATORS[2]
    case = create_case(tmp_path, operator, {"checksum_policy": "recompute"} if operator == OPERATORS[2] else {}, severity=1.0)

    def falsify(value):
        raw = json.loads(value["notes"])
        report = raw["wal_report"]
        if kind == "rounding":
            report["transactions_removed"] -= 1
        else:
            index = next(i for i, item in enumerate(value["changes"]) if item["operation"] ==
                         ("recompute_checksum" if kind == "checksum" else "overwrite_payload"))
            if kind == "ownership":
                value["changes"][index]["details"]["table"] = report["changes"][index]["table"] = "sqlite_schema"
            elif kind == "checksum":
                value["changes"][index]["details"]["after_hex"] = report["changes"][index]["after_hex"] = "00" * 8
            else:
                other = next(i for i in range(len(value["changes"])) if i != index)
                value["changes"][other] = value["changes"][index]
                report["changes"][other] = report["changes"][index]
        value["notes"] = json.dumps(raw)

    reseal_mutation(case, falsify)
    with pytest.raises(SynthDFBenchError):
        audit_wal_case(case, reapply=False)


def test_payload_capability_and_policy_errors_do_not_write_outputs(tmp_path):
    with pytest.raises(ValidationError):
        WALPayloadOptions(checksum_policy="unknown")
    case = create_case(tmp_path / "cases")
    source = ArtifactSet(format=FORMAT, primary="history.sqlite", files=["history.sqlite", "history.sqlite-wal"])
    output = tmp_path / "output"
    output.mkdir()
    before = file_hashes(case)
    plugin, options = default_registry().resolve("mutator", PluginSelection(name=OPERATORS[2]))
    with patch("synthdfbench.plugins.member3_wal.sqlite3.connect", side_effect=sqlite3.OperationalError("no such module: dbstat")):
        with pytest.raises(SynthDFBenchError, match="DBSTAT"):
            plugin.mutate(PluginContext("CASE-NO-DBSTAT", 12345, output, logging.getLogger(__name__)),
                          source, case / "artifacts/clean", .25, options)
    assert not list(output.iterdir()) and file_hashes(case) == before


def test_wal_fat16_package_keeps_exact_pair_names_and_bytes(tmp_path):
    case = generate_case(Settings(output_dir=tmp_path, run=run_config(builder="fat16-image")), case_id="CASE-WAL-FAT16")
    manifest = validate_case(case)
    expected = {Path(name).name: (case / name).read_bytes() for name in manifest.mutated.files}
    assert read_image(case / manifest.evidence.primary) == expected
    assert set(expected) == {"history.sqlite", "history.sqlite-wal"}


def test_final_pair_truth_scores_clean_sqlite_rows_and_manual_run_inventories_both_files(tmp_path):
    case = create_case(tmp_path / "cases", severity=0.0)
    before = file_hashes(case)
    manifest = validate_case(case)
    visible = sqlite_pair_rows((case / manifest.mutated.primary).read_bytes(),
                              (case / (manifest.mutated.primary + "-wal")).read_bytes())
    exported = tmp_path / "ordinary-sqlite-clean-export.csv"
    with exported.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=["record_id", "url", "title", "visit_count", "timestamp"])
        writer.writeheader()
        writer.writerows({"record_id": record_id, **fields} for record_id, fields in visible["rows"].items())
    report = read_model(evaluate_case(case, exported, evaluator=PluginSelection(name="demo-csv"), output=tmp_path / "evaluation.json"), EvaluationReport)
    assert report.metrics.true_positives == 80 and report.metrics.false_positives == report.metrics.false_negatives == 0
    observation = RunObservation(tool=ToolDetails(name="Unit-test-only recording fixture"), status="success",
        notes="Ordinary SQLite on a disposable clean pair; not forensic recovery evidence.")
    recorded = record_tool_run(case, observation, results_path=exported, output_dir=tmp_path / "runs", run_id="RUN-WAL")
    run = validate_tool_run(recorded, case_dir=case)
    assert run.input_bundle.format == FORMAT and len(run.input_files) == 2
    assert file_hashes(case) == before


def test_wal_acceptance_runner_records_cli_repeats_and_tiny_boundaries(tmp_path):
    output = tmp_path / "acceptance"
    result = run_acceptance(output, records=80, transactions=8, seeds=(12345,), levels=(.5,), workloads=("mixed",), repeats=2)
    assert result["all_checks_passed"] and result["wal_in_final_claims"]
    assert result["integrated_case_count"] == 16 and result["rounding_boundary_case_count"] == 4
    assert sum(row["repeat_fingerprint_confirmed"] for row in result["cases"]) == 8
    assert len(result["commands"]) == 16 and sum(row["expected_failure"] for row in result["commands"]) == 4
    assert all((output / row["stdout"]).is_file() and (output / row["stderr"]).is_file() for row in result["commands"])
    with pytest.raises(SynthDFBenchError, match="fresh"):
        run_acceptance(output)
