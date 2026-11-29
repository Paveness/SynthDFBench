"""Capture observed tool outcomes and preserve verifiable copies of their outputs."""

from __future__ import annotations

import logging
import hashlib
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter

from . import __version__
from .errors import SynthDFBenchError
from .export_normalization import normalize_export
from .evaluation import evaluate_case
from .experiments import validate_experiment
from .models import EvaluationReport, PluginSelection, relative_path
from .plugins.registry import Registry
from .storage import inventory, read_model, safe_file, sha256, staged_directory, write_json
from .tool_run_models import (
    CapturedFile, CaseReference, ExperimentReference, ResultProcessing,
    ResultProcessingChange, RunID, RunObservation, ToolRun,
)
from .validation import validate_case

PROCESSING_QUALIFICATION = (
    "Raw CSV required quote normalization; metrics apply to the derived CSV values."
)
PROCESSING_POLICY_SUFFIX = (
    " Result input: derived CSV using autopsy-sqlite-title-quotes-v1 1.0.0; "
    "raw CSV required quote normalization."
)


def new_run_id() -> str:
    return f"RUN-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8].upper()}"


def _experiment_reference(case_dir: Path, experiment_dir: Path | None) -> ExperimentReference | None:
    if experiment_dir is None:
        parent = case_dir.parent.parent
        if case_dir.parent.name != "cases" or not (parent / "experiment.json").is_file():
            return None
        experiment_dir = parent
    experiment_dir = experiment_dir.resolve()
    experiment = validate_experiment(experiment_dir)
    matches = [entry for entry in experiment.cases
               if (experiment_dir / entry.case_path).resolve() == case_dir]
    if len(matches) != 1:
        raise SynthDFBenchError("selected case does not belong to the supplied experiment")
    return ExperimentReference(
        experiment_id=experiment.experiment_id, directory=str(experiment_dir),
        manifest_sha256=sha256(experiment_dir / "experiment.json"),
    )


def _snapshot(path: Path, relative: str) -> CapturedFile:
    path = path.resolve(strict=True)
    if not path.is_file():
        raise SynthDFBenchError(f"expected an exported file: {path}")
    return CapturedFile(path=relative, original_name=path.name, source_path=str(path),
                        sha256=sha256(path), size_bytes=path.stat().st_size)


def _capture(root: Path, item: CapturedFile) -> None:
    source = Path(item.source_path)
    target = root / item.path
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as incoming, target.open("xb") as outgoing:
        while block := incoming.read(1024 * 1024):
            outgoing.write(block)
    if sha256(source) != item.sha256 or sha256(target) != item.sha256 or target.stat().st_size != item.size_bytes:
        raise SynthDFBenchError("output changed while recording; no run published")


def _check_evaluation(report: EvaluationReport, case: CaseReference, results: CapturedFile, case_dir: Path) -> None:
    if report.case_id != case.case_id:
        raise SynthDFBenchError("evaluation belongs to a different case")
    if report.ground_truth_sha256 != case.ground_truth_sha256:
        raise SynthDFBenchError("evaluation ground-truth hash does not match the selected case")
    from .wal_expectations import validate_evaluation_target
    validate_evaluation_target(report, case_dir, validate_case(case_dir))
    if report.results_sha256 != results.sha256 or report.results_name != results.original_name:
        raise SynthDFBenchError("evaluation export name or hash does not match the selected results")


def _check_wal_score(report: EvaluationReport, case_dir: Path, manifest, results: CapturedFile, path: Path) -> None:
    """Recompute the fixed WAL task against the archived export before trusting a score."""
    from .ids import stage_seed
    from .models import EmptyOptions, GroundTruth
    from .plugins.base import PluginContext
    from .plugins.sqlite_wal import SQLiteWALURLsCSVEvaluator, records_for_truth
    from .wal_models import WalExpectedResults

    expected = read_model(safe_file(case_dir, "expected_results.json"), WalExpectedResults)
    truth = read_model(safe_file(case_dir, "ground_truth.json"), GroundTruth)
    truth = truth.model_copy(update={"records": records_for_truth(expected.expected_records)})
    with tempfile.TemporaryDirectory(prefix="synthdfbench-wal-score-check-") as scratch:
        context = PluginContext(manifest.case_id, stage_seed(manifest.config.seed, "evaluator"),
                                Path(scratch), logging.getLogger("synthdfbench.tool_runs"))
        computed = SQLiteWALURLsCSVEvaluator().evaluate(context, truth, path, EmptyOptions())
    if sha256(path) != results.sha256:
        raise SynthDFBenchError("WAL export changed while verifying its evaluation")
    diagnostics = dict(computed.diagnostics or {})
    diagnostics["wal_task"].update(retained_commits=expected.retained_commits,
        total_commits=expected.total_commits, expected_sha256=sha256(case_dir / "expected_results.json"))
    recorded = dict(report.diagnostics or {})
    recorded.pop("result_processing", None)  # Independently checked by _check_processing_evaluation.
    canonical = lambda value: json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    policy = report.matching_policy.removesuffix(PROCESSING_POLICY_SUFFIX)
    if (report.metrics != computed.metrics or policy != computed.matching_policy
            or canonical(recorded) != canonical(diagnostics)):
        raise SynthDFBenchError("WAL evaluation does not reproduce from the captured export and expected results")


def _check_processing_evaluation(report: EvaluationReport, record: ToolRun) -> None:
    processing = record.result_processing
    declared = (report.diagnostics or {}).get("result_processing")
    if processing is None:
        if declared is not None or report.matching_policy.endswith(PROCESSING_POLICY_SUFFIX):
            raise SynthDFBenchError("evaluation declares result processing absent from the run")
        return
    assert record.results is not None
    expected = {
        "profile": processing.profile,
        "profile_version": processing.profile_version,
        "raw_name": record.results.original_name,
        "raw_sha256": record.results.sha256,
        "derived_name": processing.derived.original_name,
        "derived_sha256": processing.derived.sha256,
        "changed_record_ids": [item.record_id for item in processing.changes],
        "inserted_quotes": sum(item.inserted_quotes for item in processing.changes),
        "qualification": PROCESSING_QUALIFICATION,
    }
    if declared != expected or not report.matching_policy.endswith(PROCESSING_POLICY_SUFFIX):
        raise SynthDFBenchError(
            "evaluation result-processing qualification disagrees with the recorded derivation"
        )


def record_tool_run(
    case_dir: Path, observation: RunObservation, *, results_path: Path | None = None,
    evaluation_path: Path | None = None, evaluate: bool = False,
    evaluator: PluginSelection | None = None, input_kind: str = "artifact",
    attachments: list[Path] | None = None, output_dir: Path | None = None,
    run_id: str | None = None, experiment_dir: Path | None = None,
    registry: Registry | None = None, normalization: str | None = None,
) -> Path:
    """Record one manual attempt, without launching a tool or modifying evidence.

    Export-to-input attribution is supplied by the operator. Hash checks verify
    linkage and file integrity, not which input an external GUI actually used.
    """
    run_id = TypeAdapter(RunID).validate_python(run_id if run_id is not None else new_run_id())
    observation = RunObservation.model_validate(observation.model_dump())
    if input_kind not in {"artifact", "evidence"}:
        raise ValueError("input_kind must be artifact or evidence")
    if evaluation_path is not None and evaluate:
        raise ValueError("choose an existing evaluation or request a new one, not both")
    if evaluation_path is not None and normalization is not None:
        raise ValueError("normalization requires a fresh evaluation or an unscored run")
    if evaluator is not None and not evaluate:
        raise ValueError("an evaluator selection requires evaluate=True")
    if observation.status == "failed":
        if results_path is not None or evaluation_path is not None or evaluate or normalization is not None:
            raise ValueError("failed attempts cannot have usable results or evaluation; attach diagnostics instead")
    elif results_path is None:
        raise ValueError("success and partial attempts require results")
    recorded_at = datetime.now(timezone.utc)
    if observation.performed_at is not None and observation.performed_at > recorded_at:
        raise ValueError("performed_at cannot be in the future")
    case_dir = case_dir.resolve()
    manifest = validate_case(case_dir)
    case = CaseReference(
        case_id=manifest.case_id, directory=str(case_dir),
        manifest_sha256=sha256(case_dir / "manifest.json"),
        ground_truth_sha256=sha256(case_dir / "ground_truth.json"),
    )
    experiment = _experiment_reference(case_dir, experiment_dir)
    bundle = manifest.mutated if input_kind == "artifact" else manifest.evidence
    input_files = inventory(case_dir, bundle.files)
    results = None
    if results_path is not None:
        name = relative_path(results_path.name)
        results = _snapshot(results_path, f"exports/{name}")
    evaluation = _snapshot(evaluation_path, "evaluation.json") if evaluation_path is not None else None
    metrics = None
    if evaluation is not None:
        report = read_model(Path(evaluation.source_path), EvaluationReport)
        assert results is not None
        _check_evaluation(report, case, results, case_dir)
        metrics = report.metrics
    captured_attachments = [_snapshot(path, f"attachments/{index:03d}-{relative_path(path.name)}")
                            for index, path in enumerate(attachments or [], 1)]
    group = experiment.experiment_id if experiment is not None else manifest.case_id
    output_dir = (output_dir if output_dir is not None else Path("results") / group / "runs").resolve()
    if output_dir.is_relative_to(case_dir) or (experiment and output_dir.is_relative_to(Path(experiment.directory))):
        raise SynthDFBenchError("store tool runs outside generated case and experiment directories")

    logger = logging.getLogger("synthdfbench.tool_runs")
    with staged_directory(output_dir, run_id, kind="tool run") as (root, destination):
        for item in [results, evaluation, *captured_attachments]:
            if item is not None:
                _capture(root, item)
        if evaluation is not None:
            from .adapters.csv_adapter import validate_csv_quotes
            from .plugins.sqlite_extraction import EVALUATOR as EXTRACTION_EVALUATOR
            captured_report = read_model(root / evaluation.path, EvaluationReport)
            if captured_report.evaluator.name == EXTRACTION_EVALUATOR:
                assert results is not None
                validate_csv_quotes(root / results.path)
        processing = None
        evaluation_results = results
        if normalization is not None:
            assert results is not None
            normalized = normalize_export(normalization, (root / results.path).read_bytes())
            derived_name = relative_path(f"{Path(results.original_name).stem}.normalized.csv")
            derived_path = f"derived/{derived_name}"
            (root / "derived").mkdir()
            (root / derived_path).write_bytes(normalized.derived)
            derived = CapturedFile(
                path=derived_path, original_name=derived_name,
                source_path=str(destination / derived_path),
                sha256=hashlib.sha256(normalized.derived).hexdigest(),
                size_bytes=len(normalized.derived),
            )
            processing = ResultProcessing(
                profile=normalized.profile, profile_version=normalized.profile_version,
                description=normalized.description, source_sha256=results.sha256,
                derived=derived,
                changes=[ResultProcessingChange(
                    line=change.line, record_id=change.record_id, field=change.field,
                    inserted_quotes=change.inserted_quotes,
                    source_byte_offsets=list(change.source_byte_offsets),
                ) for change in normalized.changes],
            )
            evaluation_results = derived
        if evaluate:
            assert evaluation_results is not None
            report_path = evaluate_case(case_dir, root / evaluation_results.path, evaluator=evaluator,
                                        output=root / "evaluation.json", registry=registry)
            report = read_model(report_path, EvaluationReport)
            if processing is not None:
                diagnostics = dict(report.diagnostics)
                diagnostics["result_processing"] = {
                    "profile": processing.profile,
                    "profile_version": processing.profile_version,
                    "raw_name": results.original_name,
                    "raw_sha256": results.sha256,
                    "derived_name": processing.derived.original_name,
                    "derived_sha256": processing.derived.sha256,
                    "changed_record_ids": [item.record_id for item in processing.changes],
                    "inserted_quotes": sum(item.inserted_quotes for item in processing.changes),
                    "qualification": PROCESSING_QUALIFICATION,
                }
                report = report.model_copy(update={
                    "matching_policy": report.matching_policy + PROCESSING_POLICY_SUFFIX,
                    "diagnostics": diagnostics,
                })
                write_json(report_path, report, overwrite=True)
            _check_evaluation(report, case, evaluation_results, case_dir)
            # This report is created by this recording operation, not copied from a prior file.
            evaluation = CapturedFile(path="evaluation.json", original_name="evaluation.json",
                                      source_path=str(destination / "evaluation.json"),
                                      sha256=sha256(report_path), size_bytes=report_path.stat().st_size)
            metrics = report.metrics
        record = ToolRun(
            **observation.model_dump(), run_id=run_id, recorded_at=recorded_at,
            framework_version=__version__, case=case, experiment=experiment,
            input_kind=input_kind, input_bundle=bundle, input_files=input_files,
            results=results, result_processing=processing, evaluation=evaluation,
            metrics=metrics, attachments=captured_attachments,
        )
        write_json(root / "run.json", record)
        (root / "run.sha256").write_text(f"{sha256(root / 'run.json')}  run.json\n", encoding="utf-8")
        validate_tool_run(root, case_dir=case_dir, experiment_dir=experiment_dir)
    logger.info("recorded %s: case=%s tool=%s status=%s (manual observation)",
                run_id, case.case_id, observation.tool.name, observation.status)
    return destination


def validate_tool_run(
    root: Path, *, case_dir: Path | None = None, experiment_dir: Path | None = None,
) -> ToolRun:
    """Check archived outputs and their original case; relocated cases accept an override."""
    root = root.resolve()
    record_path = safe_file(root, "run.json")
    record = read_model(record_path, ToolRun)
    if safe_file(root, "run.sha256").read_text(encoding="utf-8") != f"{sha256(record_path)}  run.json\n":
        raise SynthDFBenchError("run.sha256 disagrees with run.json")
    for item in [record.results,
                 record.result_processing.derived if record.result_processing else None,
                 record.evaluation, *record.attachments]:
        if item is not None:
            path = safe_file(root, item.path)
            if sha256(path) != item.sha256 or path.stat().st_size != item.size_bytes:
                raise SynthDFBenchError(f"captured file integrity check failed: {item.path}")
    case_dir = (case_dir if case_dir is not None else Path(record.case.directory)).resolve()
    manifest = validate_case(case_dir)
    if (manifest.case_id != record.case.case_id
            or sha256(case_dir / "manifest.json") != record.case.manifest_sha256
            or sha256(case_dir / "ground_truth.json") != record.case.ground_truth_sha256):
        raise SynthDFBenchError("recorded case identity or hashes disagree with the case")
    bundle = manifest.mutated if record.input_kind == "artifact" else manifest.evidence
    if bundle != record.input_bundle or inventory(case_dir, bundle.files) != record.input_files:
        raise SynthDFBenchError("recorded input bundle or hashes disagree with the case")
    experiment = _experiment_reference(case_dir, experiment_dir)
    if (experiment is None) != (record.experiment is None):
        raise SynthDFBenchError("recorded experiment association disagrees with the case location")
    if experiment is not None and record.experiment is not None:
        if (experiment.experiment_id != record.experiment.experiment_id
                or experiment.manifest_sha256 != record.experiment.manifest_sha256):
            raise SynthDFBenchError("recorded experiment identity or hash does not match")
    if record.evaluation is not None:
        report = read_model(safe_file(root, record.evaluation.path), EvaluationReport)
        expected_results = (record.result_processing.derived
                            if record.result_processing else record.results)
        assert expected_results is not None
        _check_evaluation(report, record.case, expected_results, case_dir)
        _check_processing_evaluation(report, record)
        if manifest.plugins.generator.name == "sqlite-chrome-wal":
            _check_wal_score(report, case_dir, manifest, expected_results,
                             safe_file(root, expected_results.path))
        if report.metrics != record.metrics:
            raise SynthDFBenchError("run metrics disagree with evaluation report")
    if record.result_processing is not None:
        assert record.results is not None
        raw = safe_file(root, record.results.path).read_bytes()
        replay = normalize_export(record.result_processing.profile, raw)
        derived_path = safe_file(root, record.result_processing.derived.path)
        replay_changes = [ResultProcessingChange(
            line=item.line, record_id=item.record_id, field=item.field,
            inserted_quotes=item.inserted_quotes,
            source_byte_offsets=list(item.source_byte_offsets),
        ) for item in replay.changes]
        if (replay.profile_version != record.result_processing.profile_version
                or replay.description != record.result_processing.description
                or replay.derived != derived_path.read_bytes()
                or replay_changes != record.result_processing.changes):
            raise SynthDFBenchError("derived export or processing provenance does not replay from the raw export")
    return record
