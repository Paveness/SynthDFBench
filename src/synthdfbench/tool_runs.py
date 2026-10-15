"""Capture observed tool outcomes and preserve verifiable copies of their outputs."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter

from . import __version__
from .errors import SynthDFBenchError
from .evaluation import evaluate_case
from .experiments import validate_experiment
from .models import EvaluationReport, PluginSelection, relative_path
from .plugins.registry import Registry
from .storage import inventory, read_model, safe_file, sha256, staged_directory, write_json
from .tool_run_models import (
    CapturedFile, CaseReference, ExperimentReference, RunID, RunObservation, ToolRun,
)
from .validation import validate_case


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


def _check_evaluation(report: EvaluationReport, case: CaseReference, results: CapturedFile) -> None:
    if report.case_id != case.case_id:
        raise SynthDFBenchError("evaluation belongs to a different case")
    if report.ground_truth_sha256 != case.ground_truth_sha256:
        raise SynthDFBenchError("evaluation ground-truth hash does not match the selected case")
    if report.results_sha256 != results.sha256 or report.results_name != results.original_name:
        raise SynthDFBenchError("evaluation export name or hash does not match the selected results")


def record_tool_run(
    case_dir: Path, observation: RunObservation, *, results_path: Path | None = None,
    evaluation_path: Path | None = None, evaluate: bool = False,
    evaluator: PluginSelection | None = None, input_kind: str = "artifact",
    attachments: list[Path] | None = None, output_dir: Path | None = None,
    run_id: str | None = None, experiment_dir: Path | None = None,
    registry: Registry | None = None,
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
    if evaluator is not None and not evaluate:
        raise ValueError("an evaluator selection requires evaluate=True")
    if observation.status == "failed":
        if results_path is not None or evaluation_path is not None or evaluate:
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
        _check_evaluation(report, case, results)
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
        if evaluate:
            assert results is not None
            report_path = evaluate_case(case_dir, root / results.path, evaluator=evaluator,
                                        output=root / "evaluation.json", registry=registry)
            report = read_model(report_path, EvaluationReport)
            _check_evaluation(report, case, results)
            # This report is created by this recording operation, not copied from a prior file.
            evaluation = CapturedFile(path="evaluation.json", original_name="evaluation.json",
                                      source_path=str(destination / "evaluation.json"),
                                      sha256=sha256(report_path), size_bytes=report_path.stat().st_size)
            metrics = report.metrics
        record = ToolRun(
            **observation.model_dump(), run_id=run_id, recorded_at=recorded_at,
            framework_version=__version__, case=case, experiment=experiment,
            input_kind=input_kind, input_bundle=bundle, input_files=input_files,
            results=results, evaluation=evaluation, metrics=metrics, attachments=captured_attachments,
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
    for item in [record.results, record.evaluation, *record.attachments]:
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
        assert record.results is not None
        _check_evaluation(report, record.case, record.results)
        if report.metrics != record.metrics:
            raise SynthDFBenchError("run metrics disagree with evaluation report")
    return record
