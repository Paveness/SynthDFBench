"""Attribution corrections preserve one synthetic observed attempt and its data."""

import json
from pathlib import Path

import pytest

from synthdfbench.config import Settings
from synthdfbench.corrections import correct_run_attribution, resolve_run_attribution
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.pipeline import generate_case
from synthdfbench.storage import sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case


@pytest.fixture
def attempt(tmp_path):
    case = generate_case(Settings(output_dir=tmp_path / "cases"), case_id="CASE-CORRECTION")
    # Explicit synthetic test output. No external forensic execution is claimed.
    export = tmp_path / "fixture.csv"
    export.write_text("record_id,url,title,visited_at\n", encoding="utf-8")
    observation = RunObservation(tool=ToolDetails(name="Synthetic correction fixture", version="1", settings={}),
                                 status="success", notes="Synthetic test fixture, no external execution.")
    run = record_tool_run(case, observation, results_path=export, output_dir=tmp_path / "runs", run_id="RUN-CORRECTION")
    proof = tmp_path / "source-observation.txt"
    proof.write_text("Synthetic supporting observation for correction-service tests only.\n", encoding="utf-8")
    return case, run, proof


def hashes(root):
    return {path.relative_to(root).as_posix(): sha256(path) for path in root.rglob("*") if path.is_file()}


def correct(attempt, **overrides):
    case, run, proof = attempt
    manifest = validate_case(case)
    options = {
        "input_kind": "evidence", "reason": "The original record selected the wrong input class.",
        "operator": "Fixture examiner", "basis": "Synthetic test source observation; not a real execution claim.",
        "observed_input_sha256": sha256(case / manifest.evidence.primary),
        "supporting_files": [proof], "same_attempt": True, "correction_id": "CORR-FIRST",
    }
    options.update(overrides)
    return correct_run_attribution(run, **options)


def test_correction_preserves_original_and_projects_one_attempt(attempt):
    case, run, proof = attempt
    before_run, before_case = hashes(run), hashes(case)
    original = validate_tool_run(run)
    folder = correct(attempt)
    resolved = resolve_run_attribution(run)
    assert folder == run.parent / ".corrections" / original.run_id / "CORR-FIRST"
    assert hashes(run) == before_run and hashes(case) == before_case
    assert validate_tool_run(run) == original == resolved.original
    assert resolved.original.input_kind == "artifact"
    assert resolved.effective.input_kind == "evidence"
    assert resolved.effective.run_id == original.run_id
    assert resolved.effective.results == original.results
    assert resolved.effective.metrics is original.metrics is None
    assert len(resolved.chain) == 1
    correction = resolved.chain[0].correction
    assert correction.original.run_sha256 == sha256(run / "run.json")
    assert correction.observed_input_sha256 == sha256(case / correction.after.input_bundle.primary)
    assert correction.supporting_files[0].sha256 == sha256(proof)
    # Hidden correction storage is outside the original run and is not a new RUN-* attempt.
    assert [path.name for path in run.parent.iterdir() if path.name.startswith("RUN-")] == [original.run_id]


@pytest.mark.parametrize("override,match", [
    ({"same_attempt": False}, "same execution"),
    ({"same_attempt": 1}, "same execution"),
    ({"supporting_files": []}, "supporting files"),
    ({"observed_input_sha256": "0" * 64}, "source SHA-256"),
    ({"basis": " "}, "basis"),
    ({"reason": " "}, "reason"),
    ({"operator": " "}, "operator"),
    ({"input_kind": "unknown"}, "input_kind"),
])
def test_correction_requires_explicit_supported_attribution(attempt, override, match):
    with pytest.raises(ValueError, match=match):
        correct(attempt, **override)
    assert resolve_run_attribution(attempt[1]).chain == []


def test_noop_attribution_and_missing_support_are_rejected(attempt):
    case, run, proof = attempt
    manifest = validate_case(case)
    with pytest.raises(ValueError, match="must change"):
        correct(attempt, input_kind="artifact", observed_input_sha256=sha256(case / manifest.mutated.primary))
    with pytest.raises(ValueError, match="regular file"):
        correct(attempt, supporting_files=[proof.parent / "missing.txt"])
    assert resolve_run_attribution(run).chain == []


def test_explicit_linear_chain_retains_each_correction_without_latest_selection(attempt):
    case, run, proof = attempt
    first = correct(attempt)
    first_hashes = hashes(first)
    artifact_hash = sha256(case / validate_case(case).mutated.primary)
    with pytest.raises(SynthDFBenchError, match="predecessor"):
        correct(attempt, correction_id="CORR-SECOND", input_kind="artifact", observed_input_sha256=artifact_hash)
    second = correct(attempt, correction_id="CORR-SECOND", previous_correction_id="CORR-FIRST",
                     input_kind="artifact", observed_input_sha256=artifact_hash,
                     reason="A second explicit observation corrects the first statement.")
    resolved = resolve_run_attribution(run)
    assert [item.correction.correction_id for item in resolved.chain] == ["CORR-FIRST", "CORR-SECOND"]
    assert resolved.chain[1].correction.previous.correction_sha256 == sha256(first / "correction.json")
    assert resolved.effective == resolved.original
    assert second.exists() and hashes(first) == first_hashes


def rewrite_correction(folder, update):
    path = folder / "correction.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    update(value)
    path.write_text(json.dumps(value), encoding="utf-8")
    payloads = {path.name: sha256(path)}
    payloads.update({item["path"]: sha256(folder / item["path"]) for item in value["supporting_files"]})
    (folder / "checksums.sha256").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(payloads.items())), encoding="utf-8",
    )


def test_support_tampering_blocks_resolved_analysis(attempt):
    folder = correct(attempt)
    support = next((folder / "support").iterdir())
    support.write_bytes(b"changed observation")
    with pytest.raises(SynthDFBenchError, match="supporting file changed"):
        resolve_run_attribution(attempt[1])


def test_original_attempt_mutation_is_not_hidden_by_correction(attempt):
    correct(attempt)
    run = attempt[1]
    (run / "run.json").write_text((run / "run.json").read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(SynthDFBenchError, match="run.sha256"):
        resolve_run_attribution(run)


def test_rehashed_original_still_breaks_correction_provenance(attempt):
    correct(attempt)
    run = attempt[1]
    path = run / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["notes"] += " changed after the correction"
    path.write_text(json.dumps(document), encoding="utf-8")
    (run / "run.sha256").write_text(f"{sha256(path)}  run.json\n", encoding="utf-8")
    validate_tool_run(run)  # Its own inventory agrees, but the earlier reference does not.
    with pytest.raises(SynthDFBenchError, match="original run and its hash"):
        resolve_run_attribution(run)


def test_missing_predecessor_and_fork_fail_closed(attempt):
    import shutil

    first = correct(attempt)
    fork = first.parent / "CORR-FORK"
    shutil.copytree(first, fork)
    rewrite_correction(fork, lambda value: value.update(correction_id="CORR-FORK"))
    with pytest.raises(SynthDFBenchError, match="forked"):
        resolve_run_attribution(attempt[1])
    rewrite_correction(fork, lambda value: value.update(previous={
        "correction_id": "CORR-MISSING", "correction_sha256": "0" * 64,
    }))
    with pytest.raises(SynthDFBenchError, match="predecessor is missing"):
        resolve_run_attribution(attempt[1])


def test_source_case_relocation_accepts_explicit_override(attempt, tmp_path):
    case, run, proof = attempt
    correct(attempt)
    relocated = tmp_path / "relocated" / case.name
    relocated.parent.mkdir()
    case.rename(relocated)
    resolved = resolve_run_attribution(run, case_dir=relocated)
    assert resolved.effective.input_kind == "evidence"
    assert len(resolved.chain) == 1
