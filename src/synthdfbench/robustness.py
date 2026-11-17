"""Pool verified manual attempts only when their benchmark conditions agree."""

from __future__ import annotations

import csv
import hashlib
import html
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, Field, TypeAdapter, model_validator

from . import __version__
from .errors import SynthDFBenchError
from .models import Contract, JsonValue, Metrics, Severity, Sha256
from .report_models import ExperimentReport, ReportGroup, ReportID, ReportRow
from .reports import collect_experiment_report
from .storage import sha256, staged_directory, write_json
from .tool_runs import PROCESSING_QUALIFICATION


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"))


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


class Distribution(Contract):
    """Observed attempt statistics, without a claim of independent sampling."""

    count: int = Field(ge=1)
    mean: float
    minimum: float
    maximum: float
    sample_standard_deviation: float | None = None


def _distribution(values: list[float]) -> Distribution | None:
    if not values:
        return None
    return Distribution(count=len(values), mean=statistics.mean(values), minimum=min(values),
                        maximum=max(values), sample_standard_deviation=(
                            statistics.stdev(values) if len(values) > 1 else None))


class RobustnessSummary(Contract):
    group_id: str
    conditions_sha256: Sha256
    conditions: dict[str, JsonValue]
    severity: Severity
    role: Literal["control", "corrupted"]
    experiment_ids: list[str]
    seeds: list[int]
    unique_cases: int = Field(ge=0)
    recorded_attempts: int = Field(ge=0)
    scored_attempts: int = Field(ge=0)
    successful_attempts: int = Field(ge=0)
    partial_attempts: int = Field(ge=0)
    failed_attempts: int = Field(ge=0)
    unscored_attempts: int = Field(ge=0)
    missing_case_groups: int = Field(ge=0)
    comparison_counts: dict[str, int]
    micro: Metrics | None = None
    macro_precision: float | None = None
    macro_recall: float | None = None
    macro_f1: float | None = None
    f1_distribution: Distribution | None = None
    recall_drop_from_control: Distribution | None = None
    f1_drop_from_control: Distribution | None = None


class RobustnessReport(Contract):
    schema_version: Literal["1.0", "1.1", "1.2", "1.3"] = "1.3"
    report_id: ReportID
    created_at: AwareDatetime
    framework_version: str
    tool_filter: str | None = None
    selection_policy: Literal["all_recorded_attempts"] = "all_recorded_attempts"
    seeds: list[int]
    sources: list[ExperimentReport]
    summaries: list[RobustnessSummary]
    interpretation: list[str]

    @model_validator(mode="after")
    def corrections_require_current_contract(self):
        if self.schema_version != "1.3" and any(
            row.attribution_corrections for source in self.sources for row in source.rows
        ):
            raise ValueError("attribution corrections require robustness report schema version 1.3")
        return self


def _conditions(source: ExperimentReport, group: ReportGroup, row: ReportRow) -> dict:
    config, plugins = source.experiment.baseline_config, source.experiment.plugins
    conditions = {
        kind: {**getattr(plugins, kind).model_dump(mode="json"),
               "options": getattr(config, kind).options}
        for kind in ("generator", "mutator")
    }
    conditions["experiment_mode"] = source.experiment.mode
    conditions["tool"] = {**group.tool.model_dump(mode="json"), "name": group.tool.name.casefold()}
    conditions["input_kind"] = group.input_kind
    conditions["result_processing"] = group.result_processing
    if group.input_kind == "evidence":
        conditions["image_builder"] = {
            **plugins.image_builder.model_dump(mode="json"), "options": config.image_builder.options}
    conditions["evaluator"] = ({**row.evaluation.evaluator.model_dump(mode="json"),
                                "options": row.evaluation.parameters,
                                "matching_policy": row.evaluation.matching_policy}
                               if row.evaluation else None)
    if row.evaluation and row.evaluation.expected_results:
        conditions["evaluator"]["expected_task"] = row.evaluation.expected_results.task_id
    if group.tool.version is None or group.tool.settings is None:
        # Two unknown versions/settings are not evidence of compatible conditions.
        conditions["unknown_metadata_scope"] = {
            "experiment_sha256": source.experiment_sha256,
            "run_sha256": row.run_sha256,
            "case_id": row.case_id,
            "group_id": row.group_id,
        }
    return conditions


def _summaries(sources: list[ExperimentReport]) -> list[RobustnessSummary]:
    buckets = defaultdict(list)
    conditions_by_key = {}
    for source in sources:
        groups = {group.group_id: group for group in source.groups}
        for row in source.rows:
            conditions = _conditions(source, groups[row.group_id], row)
            digest = _digest(conditions)
            conditions_by_key[digest] = conditions
            buckets[(digest, row.severity, row.role)].append((source, row))
    ids = {key: f"GROUP-{index:03d}" for index, key in enumerate(sorted(conditions_by_key), 1)}
    summaries = []
    for (digest, severity, role), items in sorted(buckets.items()):
        rows = [row for _, row in items]
        metrics = [row.evaluation.metrics for row in rows if row.evaluation]
        recall_drops, f1_drops = [], []
        for source, row in items:
            if row.role != "corrupted" or row.comparison != "matched_control" or row.evaluation is None:
                continue
            controls = [control for control in source.rows
                        if control.group_id == row.group_id and control.run is not None
                        and control.run.run_id == row.control_run_id and control.role == "control"
                        and control.status == "success" and control.evaluation is not None]
            if len(controls) == 1:
                recall_drops.append(controls[0].evaluation.metrics.recall - row.evaluation.metrics.recall)
                # collect_experiment_report verified eligibility and computed this exact comparison.
                f1_drops.append(-row.f1_change_from_control)
        summaries.append(RobustnessSummary(
            group_id=ids[digest], conditions_sha256=digest, conditions=conditions_by_key[digest],
            severity=severity, role=role,
            experiment_ids=sorted({source.experiment.experiment_id for source, _ in items}),
            seeds=sorted({source.experiment.baseline_config.seed for source, _ in items}),
            unique_cases=len({(source.experiment.experiment_id, row.case_id) for source, row in items}),
            recorded_attempts=sum(row.run is not None for row in rows), scored_attempts=len(metrics),
            successful_attempts=sum(row.status == "success" for row in rows),
            partial_attempts=sum(row.status == "partial" for row in rows),
            failed_attempts=sum(row.status == "failed" for row in rows),
            unscored_attempts=sum(row.status in {"success", "partial"} and row.evaluation is None
                                  for row in rows),
            missing_case_groups=sum(row.status == "not_recorded" for row in rows),
            comparison_counts=dict(sorted(Counter(row.comparison for row in rows).items())),
            micro=Metrics.from_counts(sum(m.true_positives for m in metrics),
                                      sum(m.false_positives for m in metrics),
                                      sum(m.false_negatives for m in metrics)) if metrics else None,
            macro_precision=statistics.mean(m.precision for m in metrics) if metrics else None,
            macro_recall=statistics.mean(m.recall for m in metrics) if metrics else None,
            macro_f1=statistics.mean(m.f1 for m in metrics) if metrics else None,
            f1_distribution=_distribution([m.f1 for m in metrics]),
            recall_drop_from_control=_distribution(recall_drops),
            f1_drop_from_control=_distribution(f1_drops),
        ))
    return summaries


def _cell(value) -> str:
    if value is None:
        return "N/A"
    value = html.escape(str(value), quote=False).replace("\r", " ").replace("\n", " ")
    return re.sub(r"([\\`*_{}\[\]()|])", r"\\\1", value)


def _score(value) -> str:
    return "N/A" if value is None else f"{value:.3f}"


def _processing_fields(processing: str | None) -> dict[str, str | None]:
    """Expose score-input provenance without changing the grouping conditions."""
    if processing is None:
        return {
            "result_values": "Raw export",
            "result_processing": None,
            "result_processing_profile": None,
            "result_processing_version": None,
            "processing_qualification": None,
        }
    profile, separator, version = processing.rpartition(" ")
    if not separator:
        profile, version = processing, None
    return {
        "result_values": "Derived CSV",
        "result_processing": processing,
        "result_processing_profile": profile,
        "result_processing_version": version,
        "processing_qualification": PROCESSING_QUALIFICATION,
    }


def _processing_label(processing: str | None) -> str:
    if processing is None:
        return "Raw export"
    return f"Derived CSV — {processing}; raw export required quote normalization"


def render_robustness_markdown(report: RobustnessReport) -> str:
    lines = ["# Robustness report", "", f"Report: {report.report_id}", "",
             f"Created (UTC): {report.created_at.isoformat()}", "",
             f"Verified experiments: {len(report.sources)}. All selected recorded attempts are retained.", "",
             "## Tool comparison and severity profile", "",
             "Rows are comparable only when the displayed condition groups agree. Tool comparisons are descriptive; different datasets or evaluators do not establish a ranking.", "",
             "| Group | Tool | Result values | Severity | Seeds | Scored / recorded | Missing | Unscored | Partial | Failed | Micro P | Micro R | Micro F1 | Macro F1 | Mean recall drop | Mean F1 drop |",
             "|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for summary in report.summaries:
        metrics = summary.micro
        tool = summary.conditions["tool"]
        values = [summary.group_id, f"{tool['name']} {tool['version'] or '(version unknown)'}",
                  _processing_label(summary.conditions.get("result_processing")),
                  f"{summary.severity:.3f}", ", ".join(map(str, summary.seeds)),
                  f"{summary.scored_attempts} / {summary.recorded_attempts}",
                  summary.missing_case_groups, summary.unscored_attempts,
                  summary.partial_attempts, summary.failed_attempts,
                  _score(metrics.precision if metrics else None),
                  _score(metrics.recall if metrics else None), _score(metrics.f1 if metrics else None),
                  _score(summary.macro_f1),
                  _score(summary.recall_drop_from_control.mean if summary.recall_drop_from_control else None),
                  _score(summary.f1_drop_from_control.mean if summary.f1_drop_from_control else None)]
        lines.append("| " + " | ".join(_cell(value) for value in values) + " |")
    lines += ["", "## Conditions", ""]
    seen = set()
    for summary in report.summaries:
        if summary.group_id in seen:
            continue
        seen.add(summary.group_id)
        lines += [f"### {summary.group_id}", "", f"SHA-256: {summary.conditions_sha256}", "",
                  f"Conditions: {_cell(_canonical(summary.conditions))}", ""]
    lines += ["## Interpretation", "", *[f"- {item}" for item in report.interpretation], "",
              "## Verified source snapshots", ""]
    for source in report.sources:
        lines += [f"- {_cell(source.experiment.experiment_id)}; seed {source.experiment.baseline_config.seed}; "
                  f"experiment SHA-256 {source.experiment_sha256}; "
                  f"experiment {_cell(source.experiment_directory)}; runs {_cell(source.runs_directory)}."]
    lines += ["", "report.json retains every source experiment, run and evaluation snapshot. report.csv contains aggregate rows; attempts.csv contains all individual attempts and missing case/group entries. checksums.sha256 covers all four files.", ""]
    return "\n".join(lines)


def _literal(value):
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n"))
                                  or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def _write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({key: _literal(value) for key, value in row.items()} for row in rows)


def _csv_rows(report: RobustnessReport) -> list[dict]:
    rows = []
    for summary in report.summaries:
        data = summary.model_dump(mode="json", exclude={"micro", "f1_distribution",
            "recall_drop_from_control", "f1_drop_from_control"})
        for key in ("conditions", "experiment_ids", "seeds", "comparison_counts"):
            data[key] = _canonical(data[key])
        data.update(_processing_fields(summary.conditions.get("result_processing")))
        evaluator = summary.conditions.get("evaluator")
        data["matching_policy"] = evaluator.get("matching_policy") if evaluator else None
        for name in Metrics.model_fields:
            data[f"micro_{name}"] = getattr(summary.micro, name) if summary.micro else None
        for name in ("f1_distribution", "recall_drop_from_control", "f1_drop_from_control"):
            distribution = getattr(summary, name)
            for field in Distribution.model_fields:
                data[f"{name}_{field}"] = getattr(distribution, field) if distribution else None
        rows.append(data)
    return rows


def _attempt_rows(report: RobustnessReport) -> list[dict]:
    rows = []
    for source in report.sources:
        groups = {group.group_id: group for group in source.groups}
        for row in source.rows:
            group = groups[row.group_id]
            conditions = _conditions(source, group, row)
            run = row.run
            processing = run.result_processing if run else None
            values = {"experiment_id": source.experiment.experiment_id,
                      "seed": source.experiment.baseline_config.seed,
                      "conditions_sha256": _digest(conditions), "case_id": row.case_id,
                      "role": row.role, "severity": row.severity,
                      "tool": group.tool.name,
                      "run_id": run.run_id if run else None,
                      "status": row.status, "comparison": row.comparison,
                      "control_run_id": row.control_run_id,
                      "f1_change_from_control": row.f1_change_from_control,
                      "run_directory": row.run_directory, "run_sha256": row.run_sha256,
                      "error": run.error if run else None,
                      "notes": run.notes if run else None,
                      **_processing_fields(group.result_processing),
                      "raw_export": run.results.original_name if run and run.results else None,
                      "raw_export_sha256": run.results.sha256 if run and run.results else None,
                      "derived_export": processing.derived.original_name if processing else None,
                      "derived_export_sha256": processing.derived.sha256 if processing else None,
                      "matching_policy": row.evaluation.matching_policy if row.evaluation else None}
            values.update({name: getattr(row.evaluation.metrics, name) if row.evaluation else None
                           for name in Metrics.model_fields})
            rows.append(values)
    return rows


def generate_robustness_report(
    experiment_dirs: list[Path], *, runs_dirs: list[Path] | None = None,
    tool: str | None = None, output_dir: Path | None = None, report_id: str | None = None,
) -> Path:
    """Publish an immutable report across experiments; runs_dirs aligns one-to-one.

    Repeated experiment IDs are rejected, even through a copied/relocated path.
    Explicitly unscored rows have no evaluator identity and occupy separate
    buckets, because assigning them to one of several evaluators would guess.
    """
    if not experiment_dirs:
        raise ValueError("provide at least one experiment directory")
    if runs_dirs is not None and len(runs_dirs) != len(experiment_dirs):
        raise ValueError("runs_dirs must contain one directory per experiment")
    report_id = TypeAdapter(ReportID).validate_python(report_id if report_id is not None else
        f"REPORT-ROBUST-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8].upper()}")
    sources, seen_ids = [], set()
    for index, experiment_dir in enumerate(experiment_dirs):
        source = collect_experiment_report(experiment_dir,
            runs_dir=runs_dirs[index] if runs_dirs is not None else None, tool=tool)
        if source.experiment.experiment_id in seen_ids:
            raise SynthDFBenchError(f"duplicate experiment would double count attempts: {source.experiment.experiment_id}")
        seen_ids.add(source.experiment.experiment_id)
        sources.append(source)
    output_dir = (output_dir if output_dir is not None else Path("results/robustness/reports")).resolve()
    for source in sources:
        if (output_dir.is_relative_to(Path(source.experiment_directory))
                or output_dir.is_relative_to(Path(source.runs_directory))):
            raise SynthDFBenchError("store robustness reports outside generated experiments and recorded runs")
    interpretation = [
        "Micro counts pool TP/FP/FN across every scored attempt. Macro precision/recall/F1 are arithmetic means across scored attempts. These are attempt-weighted summaries, not independent-case estimates or confidence intervals.",
        "Repeated attempts of the same case are all retained and are not independent samples. Unique-case and seed counts are shown separately; a set of seed values does not establish independent data generation.",
        "Successful and partial scored attempts contribute observed metrics. Partial and failed statuses, unscored successful/partial attempts, and missing case/group combinations are counted separately. Missing or failed scores are unavailable, never zero.",
        "Generator identity/version/options (including record count), mutator identity/version/options, tool name/version/settings/input kind, evaluator identity/version/options/matching policy, and severity must agree for pooling. Seed is deliberately excluded. Evidence inputs additionally require matching image-builder identity/version/options.",
        "Unknown tool version/settings isolate each attempt or missing case/group entry; null metadata does not establish compatible test conditions. Unscored entries have no evaluator and use separate buckets instead of being attributed to a scoring method.",
        "Control drops equal control score minus corrupted score; a positive value means degradation. Only corrupted rows with an existing verified matched_control comparison contribute. No control is chosen when several match. Partial controls are ineligible.",
        "All source experiment reports and attempts are preserved in report.json. Manually reported tool outcomes and export attribution remain operator observations; validated hashes establish integrity and linkage, not external GUI execution.",
    ]
    if any("field-fidelity exercise" in item for source in sources for item in source.interpretation):
        interpretation.append("The SQLite title-bitflip demo is a field-fidelity exercise: lower scores can reflect changed title fields in readable records and do not alone establish failed forensic recovery.")
    report = RobustnessReport(report_id=report_id, created_at=datetime.now(timezone.utc),
        framework_version=__version__, tool_filter=tool.strip() if tool is not None else None,
        seeds=sorted({source.experiment.baseline_config.seed for source in sources}),
        sources=sources, summaries=_summaries(sources), interpretation=interpretation)
    with staged_directory(output_dir, report.report_id, kind="robustness report") as (root, destination):
        write_json(root / "report.json", report)
        (root / "report.md").write_text(render_robustness_markdown(report), encoding="utf-8")
        _write_csv(root / "report.csv", _csv_rows(report))
        _write_csv(root / "attempts.csv", _attempt_rows(report))
        names = ("attempts.csv", "report.csv", "report.json", "report.md")
        (root / "checksums.sha256").write_text(
            "".join(f"{sha256(root / name)}  {name}\n" for name in names), encoding="utf-8")
        # Recollection detects changed manifests, archived payloads, and newly added attempts.
        for source in sources:
            current = collect_experiment_report(Path(source.experiment_directory),
                runs_dir=Path(source.runs_directory), tool=tool, report_id=source.report_id)
            if current.model_dump(exclude={"created_at"}) != source.model_dump(exclude={"created_at"}):
                raise SynthDFBenchError("source experiment or recorded attempts changed while building robustness report")
    return destination
