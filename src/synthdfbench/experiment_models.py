"""Generation-only experiment contracts; tool execution is a separate operation."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .models import (
    ArtifactSet, CaseID, Contract, PipelinePlugins, RelativePath, RunConfig,
    Severity, Sha256,
)

ExperimentID = Annotated[str, Field(pattern=r"^EXP-[A-Z0-9][A-Z0-9_-]{0,39}$")]
PositiveSeverity = Annotated[
    float, Field(strict=True, gt=0, le=1, allow_inf_nan=False),
]


def experiment_case_id(experiment_id: str, index: int) -> str:
    suffix = "CONTROL" if index == 0 else f"M{index:03d}"
    return f"CASE-{experiment_id[4:]}-{suffix}"


class ExperimentPlan(Contract):
    experiment_id: ExperimentID
    mode: Literal["corruption", "extraction"] = "corruption"
    severities: list[PositiveSeverity]

    @model_validator(mode="after")
    def mode_levels(self) -> Self:
        if self.mode == "extraction" and self.severities:
            raise ValueError("extraction experiments contain only an unchanged control")
        if self.mode == "corruption" and not self.severities:
            raise ValueError("corruption experiments require at least one positive severity")
        return self

    @field_validator("severities")
    @classmethod
    def unique_sorted_levels(cls, values: list[float]) -> list[float]:
        if len(values) != len(set(values)):
            raise ValueError("corrupted severities must be unique; control 0 is automatic")
        return sorted(values)


class ExperimentCase(Contract):
    case_id: CaseID
    role: Literal["control", "corrupted"]
    severity: Severity
    case_path: RelativePath
    artifact_path: RelativePath
    evidence_path: RelativePath
    manifest_sha256: Sha256
    tool_status: Literal["not_run"] = "not_run"


class ExperimentManifest(Contract):
    schema_version: Literal["1.0"] = "1.0"
    mode: Literal["corruption", "extraction"] = "corruption"
    experiment_id: ExperimentID
    status: Literal["generated"] = "generated"
    created_at: AwareDatetime
    framework_version: str
    baseline_config: RunConfig
    plugins: PipelinePlugins
    clean: ArtifactSet
    clean_sha256: dict[RelativePath, Sha256]
    ground_truth_content_sha256: Sha256
    cases: list[ExperimentCase] = Field(min_length=1)

    @model_validator(mode="after")
    def matching_case_structure(self) -> Self:
        if self.mode == "extraction":
            if len(self.cases) != 1 or self.baseline_config.mutator.name != "noop":
                raise ValueError("extraction requires one unchanged case and the noop mutator")
        elif len(self.cases) < 2:
            raise ValueError("corruption experiments require a control and a variant")
        if self.baseline_config.severity != 0:
            raise ValueError("the experiment baseline must have severity 0")
        if set(self.clean_sha256) != set(self.clean.files):
            raise ValueError("experiment clean hashes must cover the clean artifact bundle")
        levels = []
        for index, entry in enumerate(self.cases):
            expected_id = experiment_case_id(self.experiment_id, index)
            if entry.case_id != expected_id or entry.case_path != f"cases/{expected_id}":
                raise ValueError("case IDs and paths must belong to this experiment")
            if index == 0:
                if entry.role != "control" or entry.severity != 0:
                    raise ValueError("the first case must be the unchanged control")
            else:
                if entry.role != "corrupted" or entry.severity <= 0:
                    raise ValueError("remaining cases must have positive severity")
                levels.append(entry.severity)
        if levels != sorted(set(levels)):
            raise ValueError("corrupted severities must be unique and increasing")
        return self
