"""A combined report is a snapshot of verified inputs and recorded attempts."""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, TypeAdapter, model_validator

from .experiment_models import ExperimentManifest
from .models import CaseID, Contract, EvaluationReport, Severity, Sha256
from .tool_run_models import RunID, ToolDetails, ToolRun
from .correction_models import CorrectionSnapshot

ReportID = Annotated[str, Field(pattern=r"^REPORT-[A-Z0-9][A-Z0-9_-]{0,39}$")]
CaseFilter = Annotated[list[CaseID], Field(min_length=1, strict=True)]


def select_case_ids(experiment: ExperimentManifest, case_ids: list[str] | None) -> list[str] | None:
    """Validate an explicit selection and retain the experiment's case order."""
    if case_ids is None:
        return None
    values = TypeAdapter(CaseFilter).validate_python(case_ids, strict=True)
    if len(values) != len(set(values)):
        raise ValueError("case selection must contain unique case IDs")
    known = {case.case_id for case in experiment.cases}
    if set(values) - known:
        raise ValueError("case selection contains a case outside the selected experiment")
    return [case.case_id for case in experiment.cases if case.case_id in values]


class ReportGroup(Contract):
    group_id: str
    tool: ToolDetails
    input_kind: Literal["artifact", "evidence"]
    result_processing: str | None = None


class ReportRow(Contract):
    group_id: str
    case_id: CaseID
    role: Literal["control", "corrupted"]
    severity: Severity
    status: Literal["success", "partial", "failed", "not_recorded"]
    run_directory: str | None = None
    run_sha256: Sha256 | None = None
    run: ToolRun | None = None
    attribution_corrections: list[CorrectionSnapshot] = Field(default_factory=list)
    evaluation: EvaluationReport | None = None
    control_run_id: RunID | None = None
    f1_change_from_control: float | None = Field(default=None, ge=-1, le=1)
    comparison: Literal[
        "matched_control", "not_recorded", "not_scored", "tool_metadata_unknown",
        "no_matching_scored_control", "multiple_matching_controls",
        "extraction_only",
    ]

    @model_validator(mode="after")
    def consistent_row(self) -> Self:
        if self.run is None:
            if (self.status != "not_recorded" or self.run_directory is not None
                    or self.run_sha256 is not None or self.evaluation is not None
                    or self.comparison != "not_recorded" or self.attribution_corrections):
                raise ValueError("missing attempts must not contain invented run data")
        else:
            if (self.status != self.run.status or self.case_id != self.run.case.case_id
                    or self.run_directory is None or self.run_sha256 is None):
                raise ValueError("row must describe its source run")
            if (self.evaluation is None) != (self.run.metrics is None):
                raise ValueError("scored runs must include their evaluation")
            if self.evaluation is not None and self.evaluation.metrics != self.run.metrics:
                raise ValueError("row evaluation must match recorded metrics")
            if self.attribution_corrections:
                previous = None
                seen = set()
                parent = None
                for snapshot in self.attribution_corrections:
                    correction = snapshot.correction
                    if correction.created_at < self.run.recorded_at:
                        raise ValueError("attribution correction cannot precede the original recording")
                    if correction.correction_id in seen:
                        raise ValueError("duplicate attribution correction snapshot")
                    seen.add(correction.correction_id)
                    if correction.original.run_id != self.run.run_id or correction.original.run_sha256 != self.run_sha256:
                        raise ValueError("attribution correction must identify this original attempt")
                    if (correction.previous.correction_id if correction.previous else None) != previous:
                        raise ValueError("attribution correction snapshots must form an ordered chain")
                    if parent is not None and (correction.previous.correction_sha256 != parent.sha256
                            or correction.before != parent.correction.after
                            or correction.created_at < parent.correction.created_at):
                        raise ValueError("attribution predecessor hash, input or chronology disagrees")
                    previous = correction.correction_id
                    parent = snapshot
                last = self.attribution_corrections[-1].correction.after
                if (last.input_kind, last.input_bundle, last.input_files) != (self.run.input_kind, self.run.input_bundle, self.run.input_files):
                    raise ValueError("effective report input must match its correction chain")
        if self.comparison == "matched_control":
            if self.control_run_id is None or self.f1_change_from_control is None or self.evaluation is None:
                raise ValueError("matched comparisons need a control and two scores")
        elif self.control_run_id is not None or self.f1_change_from_control is not None:
            raise ValueError("unavailable comparisons must not contain a control or numeric delta")
        return self


class ExperimentReport(Contract):
    schema_version: Literal["1.0", "1.1", "1.2", "1.3"] = "1.3"
    report_id: ReportID
    created_at: AwareDatetime
    framework_version: str
    experiment_directory: str
    experiment_sha256: Sha256
    experiment: ExperimentManifest
    runs_directory: str
    tool_filter: str | None = None
    case_filter: CaseFilter | None = None
    selection_policy: Literal["all_recorded_attempts"] = "all_recorded_attempts"
    groups: list[ReportGroup] = Field(min_length=1)
    rows: list[ReportRow] = Field(min_length=1)
    interpretation: list[str]

    @model_validator(mode="after")
    def complete_coverage(self) -> Self:
        groups = {group.group_id for group in self.groups}
        cases = {case.case_id: case for case in self.experiment.cases}
        if self.schema_version not in {"1.2", "1.3"} and self.case_filter is not None:
            raise ValueError("case selection requires report schema version 1.2")
        if self.schema_version != "1.3" and any(row.attribution_corrections for row in self.rows):
            raise ValueError("attribution corrections require report schema version 1.3")
        selection = select_case_ids(self.experiment, self.case_filter)
        selected = set(cases if selection is None else selection)
        if len(groups) != len(self.groups):
            raise ValueError("report group IDs must be unique")
        seen_runs = set()
        for row in self.rows:
            if row.group_id not in groups or row.case_id not in selected:
                raise ValueError("row references an unknown group or case")
            case = cases[row.case_id]
            if (row.role, row.severity) != (case.role, case.severity):
                raise ValueError("row role and severity must come from the experiment")
            if row.run is not None:
                if row.run.run_id in seen_runs:
                    raise ValueError("duplicate run ID in report")
                seen_runs.add(row.run.run_id)
        for group in groups:
            for case_id in selected:
                rows = [row for row in self.rows if row.group_id == group and row.case_id == case_id]
                if not rows or (any(row.status == "not_recorded" for row in rows) and len(rows) != 1):
                    raise ValueError("each group needs every case, with no missing row alongside real runs")
        if self.case_filter is not None:
            included = {(row.group_id, row.run.run_id): row for row in self.rows if row.run}
            for row in self.rows:
                if row.control_run_id is not None:
                    control = included.get((row.group_id, row.control_run_id))
                    if control is None or control.role != "control" or control.status != "success" or control.evaluation is None:
                        raise ValueError("filtered comparisons must reference an included successful scored control")
        return self
