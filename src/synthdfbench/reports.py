"""Combine verified manual attempts without averaging or silently selecting reruns."""

from __future__ import annotations

import csv
import html
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter

from . import __version__
from .errors import SynthDFBenchError
from .experiments import validate_experiment
from .models import EvaluationReport
from .report_models import ExperimentReport, ReportGroup, ReportID, ReportRow, select_case_ids
from .storage import read_model, safe_file, sha256, staged_directory, write_json
from .tool_run_models import ToolRun
from .tool_runs import validate_tool_run
from .corrections import resolve_run_attribution


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _group_key(run: ToolRun) -> str:
    tool = run.tool.model_dump(mode="json")
    tool["name"] = tool["name"].casefold()
    processing = ({"profile": run.result_processing.profile,
                   "version": run.result_processing.profile_version}
                  if run.result_processing else None)
    return _canonical({"tool": tool, "input_kind": run.input_kind,
                       "result_processing": processing})


def _scoring_key(evaluation: EvaluationReport) -> str:
    return _canonical({"evaluator": evaluation.evaluator.model_dump(),
                       "parameters": evaluation.parameters, "matching_policy": evaluation.matching_policy,
                       "expected_task": evaluation.expected_results.task_id if evaluation.expected_results else None})


def collect_experiment_report(
    experiment_dir: Path, *, runs_dir: Path | None = None, tool: str | None = None,
    report_id: str | None = None, case_ids: list[str] | None = None,
) -> ExperimentReport:
    """Read and validate an experiment and every published run in its runs folder."""
    report_id = TypeAdapter(ReportID).validate_python(report_id if report_id is not None else
        f"REPORT-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8].upper()}")
    tool = tool.strip() if tool is not None else None
    if tool == "":
        raise ValueError("tool filter must not be empty")
    experiment_dir = experiment_dir.resolve()
    experiment = validate_experiment(experiment_dir)
    case_filter = select_case_ids(experiment, case_ids)
    included_cases = [case for case in experiment.cases
                      if case_filter is None or case.case_id in case_filter]
    experiment_hash = sha256(experiment_dir / "experiment.json")
    runs_dir = (runs_dir if runs_dir is not None else
                Path("results") / experiment.experiment_id / "runs").resolve()
    if not runs_dir.is_dir():
        raise SynthDFBenchError(f"runs directory does not exist: {runs_dir}; record tool attempts first")
    cases = {case.case_id: case for case in experiment.cases}
    seen_ids = set()
    selected = []
    for directory in sorted(runs_dir.iterdir()):
        if directory.name.startswith("."):
            continue  # Reservations and unpublished staging folders are not attempts.
        if not directory.is_dir() or not ((directory / "run.json").exists() or directory.name.startswith("RUN-")):
            continue
        if directory.is_symlink():
            raise SynthDFBenchError(f"run directory must not be a symlink: {directory}")
        record_path = safe_file(directory, "run.json")
        before_hash = sha256(record_path)
        preliminary = read_model(record_path, ToolRun)
        if (preliminary.experiment is None
                or preliminary.experiment.experiment_id != experiment.experiment_id
                or preliminary.case.case_id not in cases):
            raise SynthDFBenchError(f"run does not belong to selected experiment: {directory.name}")
        resolved = resolve_run_attribution(directory,
            case_dir=experiment_dir / cases[preliminary.case.case_id].case_path,
            experiment_dir=experiment_dir)
        run = resolved.effective
        if sha256(record_path) != before_hash:
            raise SynthDFBenchError("run changed while collecting report")
        if run.run_id in seen_ids:
            raise SynthDFBenchError(f"duplicate run ID in runs directory: {run.run_id}")
        seen_ids.add(run.run_id)
        if case_filter is not None and run.case.case_id not in case_filter:
            continue
        if tool is not None and run.tool.name.casefold() != tool.casefold():
            continue
        evaluation = read_model(safe_file(directory, run.evaluation.path), EvaluationReport) if run.evaluation else None
        selected.append((directory.resolve(), before_hash, run, evaluation, resolved.chain))
    if not selected:
        raise SynthDFBenchError("no matching recorded runs for the selected cases and tool; check --case-id/--tool/--runs-dir or record an attempt first")

    groups, rows = [], []
    for index, key in enumerate(sorted({_group_key(item[2]) for item in selected}), 1):
        items = [item for item in selected if _group_key(item[2]) == key]
        sample = items[0][2]
        processing = (f"{sample.result_processing.profile} {sample.result_processing.profile_version}"
                      if sample.result_processing else None)
        group = ReportGroup(group_id=f"GROUP-{index:03d}", tool=sample.tool,
                            input_kind=sample.input_kind, result_processing=processing)
        groups.append(group)
        controls = [item for item in items if cases[item[2].case.case_id].role == "control"
                    and item[2].status == "success" and item[3] is not None]
        for case in included_cases:
            attempts = sorted([item for item in items if item[2].case.case_id == case.case_id],
                              key=lambda item: (item[2].recorded_at, item[2].run_id))
            if not attempts:
                rows.append(ReportRow(group_id=group.group_id, case_id=case.case_id, role=case.role,
                                      severity=case.severity, status="not_recorded", comparison="not_recorded"))
            for directory, run_hash, run, evaluation, corrections in attempts:
                control_id, delta = None, None
                if evaluation is None:
                    comparison = "not_scored"
                elif experiment.mode == "extraction":
                    comparison = "extraction_only"
                elif run.tool.version is None or run.tool.settings is None:
                    comparison = "tool_metadata_unknown"
                else:
                    matching = [item for item in controls if _scoring_key(item[3]) == _scoring_key(evaluation)]
                    if len(matching) == 1:
                        control_id = matching[0][2].run_id
                        delta = round(evaluation.metrics.f1 - matching[0][3].metrics.f1, 12)
                        comparison = "matched_control"
                    else:
                        comparison = "multiple_matching_controls" if matching else "no_matching_scored_control"
                rows.append(ReportRow(group_id=group.group_id, case_id=case.case_id, role=case.role,
                    severity=case.severity, status=run.status, run_directory=str(directory), run_sha256=run_hash,
                    run=run, evaluation=evaluation, attribution_corrections=corrections, control_run_id=control_id,
                    f1_change_from_control=delta, comparison=comparison))

    interpretation = [
        "Every matching recorded attempt within the selected cases and tool filter is shown. Repeated attempts are neither averaged nor replaced by the latest or best score.",
        "Excluded cases are outside this report's scope, not missing attempts. The full experiment manifest is retained as provenance.",
        "Status describes the observed tool attempt; success does not imply perfect accuracy. Failed, unscored and unrecorded results have no numeric score.",
        "Run metadata is manually reported. File validation checks integrity and linkage, not which evidence an external GUI actually examined. Unknown execution times remain unknown.",
        "This is a snapshot of the supplied runs directory, not a claim that all possible tool attempts have been recorded.",
    ]
    if experiment.mode == "corruption":
        interpretation.append("F1 change is run F1 minus control F1 (score units). It requires known matching tool version/settings/input kind and exactly one successful scored control using the same evaluator version, parameters and matching policy.")
        if not any(case.role == "control" for case in included_cases):
            interpretation.append("CONTROL was not selected. Scores are retained, but change from control is unavailable; no control outside this report is used.")
    if (experiment.plugins.generator.name == "sqlite-demo"
            and experiment.plugins.mutator.name == "sqlite-demo-title-bitflip"):
        interpretation.append(
            "This demo deliberately changes title values while keeping the records readable. Lower F1 against original ground truth reflects field differences; false negatives here do not by themselves mean rows were not exported. This is a field-fidelity exercise, not a measure of general forensic recovery ability.")
    if experiment.mode == "extraction":
        interpretation.append("Clean extraction experiment: expected values describe the unchanged supplied database. No corruption comparison or F1 change applies. This does not test deleted-record recovery.")
    if any(row.run and row.run.result_processing for row in rows):
        interpretation.append(
            "Processed-result qualification: raw tool exports remain archived unchanged. "
            "Scores in processed rows apply to explicitly derived CSV values after the recorded "
            "quote-only transformation; they are not CSV-conformance passes for the raw export."
        )
    if any(row.attribution_corrections for row in rows):
        interpretation.append("Input-attribution corrections describe the same original attempts, counted once under their original run IDs. Original records, exports and scores remain preserved; correction evidence and reasons are retained with each row.")
    return ExperimentReport(report_id=report_id, created_at=datetime.now(timezone.utc),
        framework_version=__version__, experiment_directory=str(experiment_dir), experiment_sha256=experiment_hash,
        experiment=experiment, runs_directory=str(runs_dir), tool_filter=tool, case_filter=case_filter,
        groups=groups, rows=rows,
        interpretation=interpretation)


def _cell(value) -> str:
    if value is None:
        return "N/A"
    text = html.escape(str(value), quote=False).replace("\r", " ").replace("\n", " ")
    return re.sub(r"([\\`*_{}\[\]()|])", r"\\\1", text)


def _score(value) -> str:
    return "N/A" if value is None else f"{value:.3f}"


def render_markdown(report: ExperimentReport) -> str:
    rows = report.rows
    counts = {status: sum(row.status == status for row in rows)
              for status in ("success", "partial", "failed", "not_recorded")}
    scored = sum(row.evaluation is not None for row in rows)
    selected_ids = report.case_filter if report.case_filter is not None else [case.case_id for case in report.experiment.cases]
    lines = [f"# Combined experiment report: {report.experiment.experiment_id}", "",
        f"Report: {report.report_id} | Created (UTC): {report.created_at.isoformat()}", "",
        f"Generator: {_cell(report.experiment.plugins.generator.name)} | Mutator: {_cell(report.experiment.plugins.mutator.name)} | Seed: {report.experiment.baseline_config.seed}", "",
        f"Selected cases: {len(selected_ids)} of {len(report.experiment.cases)}. Tool filter: {_cell(report.tool_filter or 'all recorded tools')}.", "",
        f"Case IDs: {_cell(', '.join(selected_ids))}", "",
        "Excluded cases are outside this report's scope. All matching attempts of the selected cases are retained.", "",
        f"Recorded attempts: {sum(row.run is not None for row in rows)}; scored: {scored}; "
        f"success: {counts['success']}; partial: {counts['partial']}; failed: {counts['failed']}; "
        f"case/group combinations without a recorded attempt: {counts['not_recorded']}.", ""]
    for group in report.groups:
        lines += [f"## {group.group_id}: {_cell(group.tool.name)} {_cell(group.tool.version)}", "",
            f"Settings: {_cell(_canonical(group.tool.settings) if group.tool.settings is not None else 'not recorded')}. Input: {group.input_kind}. Result processing: {_cell(group.result_processing or 'none')}.", "",
            "| Case | Severity | Run | Status | TP | FP | FN | Precision | Recall | F1 | F1 change |",
            "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|"]
        for row in rows:
            if row.group_id != group.group_id:
                continue
            m = row.evaluation.metrics if row.evaluation else None
            values = [row.case_id, f"{row.severity:.3f}", row.run.run_id if row.run else None, row.status,
                      m.true_positives if m else None, m.false_positives if m else None, m.false_negatives if m else None,
                      _score(m.precision if m else None), _score(m.recall if m else None),
                      _score(m.f1 if m else None), _score(row.f1_change_from_control)]
            lines.append("| " + " | ".join(_cell(value) for value in values) + " |")
        lines.append("")
    lines += ["## Interpretation", "", *[f"- {item}" for item in report.interpretation], "", "## Recorded attempts and sources", ""]
    for row in rows:
        if row.run is None:
            lines += [f"- {row.group_id} / {row.case_id}: no recorded attempt.", ""]
            continue
        run = row.run
        lines += [f"### {run.run_id}", "", f"Case: {row.case_id}. Status: {run.status}.", "",
            f"Actual test time: {_cell(run.performed_at or 'not recorded')}. Recorded (UTC): {run.recorded_at.isoformat()}.", "",
            f"Comparison: {row.comparison}. Control run: {_cell(row.control_run_id)}.", "",
            f"Error/limitation: {_cell(run.error)}. Notes: {_cell(run.notes)}.", "",
            f"Source directory: {_cell(row.run_directory)}", "",
            f"run.json SHA-256: {row.run_sha256}", ""]
        for snapshot in row.attribution_corrections:
            correction = snapshot.correction
            lines += [f"Input attribution correction: {_cell(correction.correction_id)}. Same original attempt; not another execution.", "",
                f"Original input: {correction.before.input_kind}; effective input: {correction.after.input_kind}. Operator: {_cell(correction.operator)}.", "",
                f"Reason: {_cell(correction.reason)}. Basis: {_cell(correction.basis)}.", "",
                f"Correction SHA-256: {snapshot.sha256}. Observed source SHA-256: {correction.observed_input_sha256}.", ""]
        if run.results:
            lines += [f"Raw export: {_cell(run.results.original_name)}. SHA-256: {run.results.sha256}.", ""]
        if run.result_processing:
            processing = run.result_processing
            changed = ", ".join(item.record_id for item in processing.changes)
            lines += [
                "Raw CSV required quote normalization; metrics apply to the derived CSV values.", "",
                f"Derived export: {_cell(processing.derived.original_name)}. SHA-256: {processing.derived.sha256}.", "",
                f"Processing: {processing.profile} {processing.profile_version}. Changed records: {_cell(changed)}.", "",
            ]
        if row.evaluation:
            task = (row.evaluation.diagnostics or {}).get("extraction_test")
            if task:
                lines += [f"Extraction task: {_cell(task['task_id'])}. Result: {_cell(task['outcome'].upper())}.", ""]
            if row.evaluation.expected_results:
                ref = row.evaluation.expected_results
                task = (row.evaluation.diagnostics or {}).get("wal_task", {})
                lines += [f"WAL task: {_cell(ref.task_id)}. Result: {_cell(str(task.get('outcome', 'unknown')).upper())}.", "",
                          f"Expected results SHA-256: {ref.sha256}.", ""]
            lines += [f"Evaluator: {_cell(row.evaluation.evaluator.name)} {_cell(row.evaluation.evaluator.version)}. "
                      f"Parameters: {_cell(_canonical(row.evaluation.parameters))}.", "",
                      f"Matching policy: {_cell(row.evaluation.matching_policy)}", ""]
    lines += ["## Provenance", "", f"Experiment directory: {_cell(report.experiment_directory)}", "",
              f"Experiment manifest SHA-256: {report.experiment_sha256}", "",
              "report.json contains the full experiment and selected run/evaluation snapshots. report.csv contains the same comparison rows. checksums.sha256 covers all three report files.", ""]
    return "\n".join(lines)


def write_csv(path: Path, report: ExperimentReport) -> None:
    fields = ["experiment_id", "case_filter_json", "selected_case_count", "total_case_count", "group_id", "tool", "tool_version", "settings_json", "input_kind",
              "case_id", "role", "severity", "run_id", "status", "scored", "true_positives",
              "false_positives", "false_negatives", "precision", "recall", "f1", "control_run_id",
              "f1_change_from_control", "comparison", "error", "notes", "performed_at", "recorded_at",
              "run_directory", "run_sha256", "raw_export", "raw_export_sha256",
              "result_processing", "derived_export", "derived_export_sha256",
              "changed_record_ids", "evaluator", "evaluator_version", "matching_policy", "attribution_corrections_json"]
    groups = {group.group_id: group for group in report.groups}
    selected_ids = report.case_filter if report.case_filter is not None else [case.case_id for case in report.experiment.cases]
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in report.rows:
            group, run, evaluation = groups[row.group_id], row.run, row.evaluation
            values = dict(experiment_id=report.experiment.experiment_id, group_id=row.group_id,
                attribution_corrections_json=_canonical([item.model_dump(mode="json") for item in row.attribution_corrections]),
                case_filter_json=_canonical(selected_ids), selected_case_count=len(selected_ids),
                total_case_count=len(report.experiment.cases),
                tool=group.tool.name, tool_version=group.tool.version,
                settings_json=_canonical(group.tool.settings), input_kind=group.input_kind,
                case_id=row.case_id, role=row.role, severity=row.severity,
                run_id=run.run_id if run else None, status=row.status, scored=evaluation is not None,
                control_run_id=row.control_run_id, f1_change_from_control=row.f1_change_from_control,
                comparison=row.comparison, error=run.error if run else None, notes=run.notes if run else None,
                performed_at=run.performed_at.isoformat() if run and run.performed_at else None,
                recorded_at=run.recorded_at.isoformat() if run else None,
                run_directory=row.run_directory, run_sha256=row.run_sha256,
                raw_export=run.results.original_name if run and run.results else None,
                raw_export_sha256=run.results.sha256 if run and run.results else None,
                result_processing=(run.result_processing.profile if run and run.result_processing else None),
                derived_export=(run.result_processing.derived.original_name
                                if run and run.result_processing else None),
                derived_export_sha256=(run.result_processing.derived.sha256
                                       if run and run.result_processing else None),
                changed_record_ids=(",".join(item.record_id for item in run.result_processing.changes)
                                    if run and run.result_processing else None),
                evaluator=evaluation.evaluator.name if evaluation else None,
                evaluator_version=evaluation.evaluator.version if evaluation else None,
                matching_policy=evaluation.matching_policy if evaluation else None)
            if evaluation:
                values.update(evaluation.metrics.model_dump())
            # Keep text cells literal when opened in spreadsheet software; JSON preserves exact text.
            values = {key: "'" + value if isinstance(value, str) and
                      (value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")))
                      else value for key, value in values.items()}
            writer.writerow(values)


def generate_experiment_report(
    experiment_dir: Path, *, runs_dir: Path | None = None, tool: str | None = None,
    output_dir: Path | None = None, report_id: str | None = None,
    case_ids: list[str] | None = None,
) -> Path:
    report = collect_experiment_report(experiment_dir, runs_dir=runs_dir, tool=tool,
                                       report_id=report_id, case_ids=case_ids)
    output_dir = (output_dir if output_dir is not None else
                  Path("results") / report.experiment.experiment_id / "reports").resolve()
    if (output_dir.is_relative_to(Path(report.experiment_directory))
            or output_dir.is_relative_to(Path(report.runs_directory))):
        raise SynthDFBenchError("store reports outside generated experiments and recorded runs")
    with staged_directory(output_dir, report.report_id, kind="report") as (root, destination):
        write_json(root / "report.json", report)
        (root / "report.md").write_text(render_markdown(report), encoding="utf-8")
        write_csv(root / "report.csv", report)
        (root / "checksums.sha256").write_text(
            "".join(f"{sha256(root / name)}  {name}\n" for name in ("report.csv", "report.json", "report.md")),
            encoding="utf-8")
        # Detect source changes between collection and publication.
        validate_experiment(Path(report.experiment_directory))
        if sha256(Path(report.experiment_directory) / "experiment.json") != report.experiment_sha256:
            raise SynthDFBenchError("experiment changed while building report")
        cases = {case.case_id: case for case in report.experiment.cases}
        for row in report.rows:
            if row.run is not None:
                current = resolve_run_attribution(Path(row.run_directory),
                    case_dir=Path(report.experiment_directory) / cases[row.case_id].case_path,
                    experiment_dir=Path(report.experiment_directory))
                if (current.effective != row.run or current.chain != row.attribution_corrections
                        or sha256(Path(row.run_directory) / "run.json") != row.run_sha256):
                    raise SynthDFBenchError("source run changed while building report")
    logging.getLogger("synthdfbench.reports").info("published %s from verified manual run records", report.report_id)
    return destination
