"""Regression checks for independent, integrated Member 3 acceptance audits."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.member3_acceptance import OPERATORS, audit_case, run_acceptance
from synthdfbench.models import Manifest, PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.storage import checksum_text, read_model, sha256, write_json


def has_full_sqlite_runtime():
    try:
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE capability_check(id INTEGER)")
            connection.deserialize(connection.serialize())
            connection.execute("CREATE VIRTUAL TABLE temp.capability_pages USING dbstat(main)")
            connection.execute("SELECT count(*) FROM temp.capability_pages").fetchone()
        return True
    except (AttributeError, sqlite3.Error):
        return False


requires_full_sqlite = pytest.mark.skipif(not has_full_sqlite_runtime(),
    reason="independent Member 3 acceptance requires working SQLite DBSTAT and deserialize; run doctor --require-dbstat")
pytestmark = requires_full_sqlite


def create_case(root, operator, severity, name="CASE-AUDIT", generator="sqlite-chrome-history"):
    return generate_case(Settings(output_dir=root, run=RunConfig(
        seed=12345, severity=severity,
        generator=PluginSelection(name=generator, options={"records": 100}),
        mutator=PluginSelection(name=operator))), case_id=name)


@pytest.mark.parametrize("operator", OPERATORS)
@pytest.mark.parametrize("severity", [0.0, 0.000001, 0.25, 1.0])
def test_integrated_case_byte_audit_preserves_input_and_truth(tmp_path, operator, severity):
    case = create_case(tmp_path, operator, severity)
    before = {p.relative_to(case): sha256(p) for p in case.rglob("*") if p.is_file()}
    result = audit_case(case)
    assert result["all_checks_passed"]
    assert all(result["checks"].values())
    assert result["ground_truth_file_sha256_before"] == result["ground_truth_file_sha256_after"]
    assert before == {p.relative_to(case): sha256(p) for p in case.rglob("*") if p.is_file()}
    if severity in (0.0, 0.000001):
        assert result["selected_pages"] == 0
        assert result["clean_sha256"] == result["mutated_sha256"]


@pytest.mark.parametrize("operator", OPERATORS)
def test_visits_truth_is_checked_independently(tmp_path, operator):
    case = create_case(tmp_path, operator, 0.25, generator="sqlite-chrome-visits")
    result = audit_case(case)
    assert result["ground_truth_records"] > 100
    assert result["checks"]["clean_truth_matches_database"]


def reseal_mutation(case, change):
    """Make a checksum-consistent false log; the byte auditor must still reject it."""
    path = case / "mutation.json"
    value = json.loads(path.read_bytes())
    change(value)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    manifest = read_model(case / "manifest.json", Manifest)
    files = [item.model_copy(update={"sha256": sha256(path), "size_bytes": path.stat().st_size})
             if item.path == "mutation.json" else item for item in manifest.files]
    updated = manifest.model_copy(update={"files": files})
    write_json(case / "manifest.json", updated, overwrite=True)
    (case / "checksums.sha256").write_text(checksum_text(files, sha256(case / "manifest.json")), encoding="utf-8")


def test_audit_rejects_checksum_consistent_false_table_ownership(tmp_path):
    case = create_case(tmp_path, OPERATORS[1], 1.0)

    def falsify(value):
        value["changes"][0]["details"]["table"] = "sqlite_schema"
        raw = json.loads(value["notes"])
        raw["member3_report"]["changes"][0]["table"] = "sqlite_schema"
        value["notes"] = json.dumps(raw)

    reseal_mutation(case, falsify)
    with pytest.raises(SynthDFBenchError, match="ownership"):
        audit_case(case, reapply=False)


def test_audit_rejects_checksum_consistent_false_rounding(tmp_path):
    case = create_case(tmp_path, OPERATORS[0], 0.25)

    def falsify(value):
        raw = json.loads(value["notes"])
        raw["member3_report"]["pages_removed"] += 1
        value["notes"] = json.dumps(raw)

    reseal_mutation(case, falsify)
    with pytest.raises(SynthDFBenchError, match="rounding"):
        audit_case(case, reapply=False)


@pytest.mark.parametrize("operator", OPERATORS)
def test_paired_runner_rejects_positive_rounding_noop_and_preserves_destination(tmp_path, operator):
    run = RunConfig(generator=PluginSelection(name="sqlite-chrome-history", options={"records": 100}),
                    mutator=PluginSelection(name=operator))
    with pytest.raises(SynthDFBenchError, match="positive severity produced unchanged evidence"):
        generate_experiment(run, tmp_path, severities=[0.000001], experiment_id="EXP-TINY")
    assert not (tmp_path / "EXP-TINY").exists()


def test_acceptance_runner_uses_cli_and_preserves_command_evidence(tmp_path):
    output = tmp_path / "evidence"
    result = run_acceptance(output, records=100, seeds=(12345,), levels=(0.25,),
                            generators=("sqlite-chrome-history",), repeats=2)
    assert result["integrated_case_count"] == 8
    assert result["rounding_boundary_case_count"] == 2
    assert result["all_checks_passed"]
    assert not result["wal_in_final_claims"]
    assert len([r for r in result["cases"] if r["repeat_fingerprint_confirmed"]]) == 4
    assert all((output / item["stdout"]).exists() for item in result["commands"])
    assert all((output / item["stderr"]).exists() for item in result["commands"])
    assert len([item for item in result["commands"] if item["expected_failure"]]) == 2
    with pytest.raises(SynthDFBenchError, match="fresh"):
        run_acceptance(output)
