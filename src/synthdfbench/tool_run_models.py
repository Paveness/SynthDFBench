"""Records of manually observed tool attempts, separate from generation metadata."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from .experiment_models import ExperimentID
from .models import (
    ArtifactSet, CaseID, Contract, FileDigest, JsonValue, Metrics, RelativePath, Sha256,
)

NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
RunID = Annotated[str, Field(pattern=r"^RUN-[A-Z0-9][A-Z0-9_-]{0,39}$")]


class ToolDetails(Contract):
    name: NonEmpty
    version: NonEmpty | None = None
    settings: dict[str, JsonValue] | None = None  # null means not recorded


class RunObservation(Contract):
    tool: ToolDetails
    status: Literal["success", "partial", "failed"]
    performed_at: AwareDatetime | None = None
    error: NonEmpty | None = None
    notes: str = ""

    @model_validator(mode="after")
    def outcome_has_explanation(self) -> Self:
        if self.status in {"partial", "failed"} and self.error is None:
            raise ValueError("partial and failed attempts require an error or limitation description")
        if self.status == "success" and self.error is not None:
            raise ValueError("put non-fatal observations in notes, not a success run's error field")
        return self


class CapturedFile(FileDigest):
    original_name: RelativePath
    source_path: NonEmpty  # Informational only: validation uses the archived copy.

    @model_validator(mode="after")
    def basename_only(self) -> Self:
        if "/" in self.original_name:
            raise ValueError("original_name must be a file name, not a path")
        return self


class ResultProcessingChange(Contract):
    line: Annotated[int, Field(strict=True, ge=2)]
    record_id: str = Field(min_length=1)
    field: Literal["title"]
    inserted_quotes: Annotated[int, Field(strict=True, ge=1)]
    source_byte_offsets: list[Annotated[int, Field(strict=True, ge=0)]] = Field(min_length=1)

    @model_validator(mode="after")
    def offsets_match(self) -> Self:
        if self.inserted_quotes != len(self.source_byte_offsets):
            raise ValueError("inserted quote count must match recorded source offsets")
        if len(set(self.source_byte_offsets)) != len(self.source_byte_offsets):
            raise ValueError("source byte offsets must be unique")
        return self


class ResultProcessing(Contract):
    profile: Literal["autopsy-sqlite-title-quotes-v1"]
    profile_version: Literal["1.0.0"]
    description: NonEmpty
    source_sha256: Sha256
    derived: CapturedFile
    changes: list[ResultProcessingChange] = Field(min_length=1)


class CaseReference(Contract):
    case_id: CaseID
    directory: NonEmpty
    manifest_sha256: Sha256
    ground_truth_sha256: Sha256


class ExperimentReference(Contract):
    experiment_id: ExperimentID
    directory: NonEmpty
    manifest_sha256: Sha256


class ToolRun(RunObservation):
    schema_version: Literal["1.0", "1.1"] = "1.1"
    run_id: RunID
    recorded_at: AwareDatetime
    framework_version: str
    recording_method: Literal["manual"] = "manual"
    case: CaseReference
    experiment: ExperimentReference | None = None
    input_kind: Literal["artifact", "evidence"]
    input_bundle: ArtifactSet
    input_files: list[FileDigest] = Field(min_length=1)
    results: CapturedFile | None = None
    result_processing: ResultProcessing | None = None
    evaluation: CapturedFile | None = None
    metrics: Metrics | None = None
    attachments: list[CapturedFile] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_record(self) -> Self:
        if self.performed_at is not None and self.performed_at > self.recorded_at:
            raise ValueError("performed_at cannot be later than recorded_at")
        if self.status == "failed":
            if (self.results is not None or self.result_processing is not None
                    or self.evaluation is not None or self.metrics is not None):
                raise ValueError("failed attempts have no usable results or scores; use attachments for diagnostics")
        elif self.results is None:
            raise ValueError("success and partial attempts require an exported results file")
        if (self.evaluation is None) != (self.metrics is None):
            raise ValueError("metrics must come from an attached evaluation report")
        paths = [item.path for item in self.input_files]
        if len(paths) != len(set(paths)) or set(paths) != set(self.input_bundle.files):
            raise ValueError("input hashes must cover exactly the selected input bundle")
        if self.results and self.results.path != f"exports/{self.results.original_name}":
            raise ValueError("results must be archived under exports/ with their original name")
        if self.result_processing:
            if self.schema_version != "1.1" or self.results is None:
                raise ValueError("result processing requires a version 1.1 run with a raw export")
            if self.result_processing.source_sha256 != self.results.sha256:
                raise ValueError("processing source hash must match the raw export")
            expected = f"derived/{self.result_processing.derived.original_name}"
            if self.result_processing.derived.path != expected:
                raise ValueError("derived results must be archived under derived/")
        elif self.schema_version == "1.0":
            pass
        if self.evaluation and self.evaluation.path != "evaluation.json":
            raise ValueError("the archived evaluation must be evaluation.json")
        for index, attachment in enumerate(self.attachments, 1):
            if attachment.path != f"attachments/{index:03d}-{attachment.original_name}":
                raise ValueError("attachment paths must use their numbered original names")
        return self
