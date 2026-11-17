"""Append-only input-attribution corrections for an existing observed attempt."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, field_validator, model_validator

from .models import ArtifactSet, Contract, FileDigest, Sha256
from .tool_run_models import CapturedFile, NonEmpty, RunID, ToolRun

CorrectionID = Annotated[str, Field(pattern=r"^CORR-[A-Z0-9][A-Z0-9_-]{0,39}$")]


class InputAttribution(Contract):
    input_kind: Literal["artifact", "evidence"]
    input_bundle: ArtifactSet
    input_files: list[FileDigest] = Field(min_length=1)

    @model_validator(mode="after")
    def complete_input(self) -> Self:
        paths = [item.path for item in self.input_files]
        if len(paths) != len(set(paths)) or set(paths) != set(self.input_bundle.files):
            raise ValueError("attribution hashes must cover exactly the selected input bundle")
        return self


class OriginalAttempt(Contract):
    run_id: RunID
    directory: NonEmpty
    run_sha256: Sha256


class CorrectionReference(Contract):
    correction_id: CorrectionID
    correction_sha256: Sha256


class RunAttributionCorrection(Contract):
    schema_version: Literal["1.0"] = "1.0"
    correction_id: CorrectionID
    created_at: AwareDatetime
    original: OriginalAttempt
    previous: CorrectionReference | None = None
    operator: NonEmpty
    reason: NonEmpty
    basis: NonEmpty
    same_attempt: Literal[True]
    observed_input_sha256: Sha256
    before: InputAttribution
    after: InputAttribution
    supporting_files: list[CapturedFile] = Field(min_length=1)
    qualification: Literal[
        "Operator-supplied attribution correction for the same observed attempt; hashes verify linkage and integrity, not external tool execution."
    ] = "Operator-supplied attribution correction for the same observed attempt; hashes verify linkage and integrity, not external tool execution."

    @field_validator("same_attempt", mode="before")
    @classmethod
    def explicitly_same_attempt(cls, value):
        if value is not True:
            raise ValueError("same_attempt must be explicitly true; new executions need separate runs")
        return value

    @model_validator(mode="after")
    def meaningful_correction(self) -> Self:
        if self.before == self.after:
            raise ValueError("a correction must change the input attribution")
        primary = next(item for item in self.after.input_files if item.path == self.after.input_bundle.primary)
        if self.observed_input_sha256 != primary.sha256:
            raise ValueError("observed source SHA-256 must match the corrected primary input")
        for index, item in enumerate(self.supporting_files, 1):
            if item.path != f"support/{index:03d}-{item.original_name}":
                raise ValueError("supporting files must use their numbered original names")
        return self


class CorrectionSnapshot(Contract):
    directory: NonEmpty
    sha256: Sha256
    correction: RunAttributionCorrection


class ResolvedRunAttribution(Contract):
    """The effective projection represents the original run ID exactly once."""

    original: ToolRun
    effective: ToolRun
    chain: list[CorrectionSnapshot] = Field(default_factory=list)

    @model_validator(mode="after")
    def one_attempt(self) -> Self:
        mutable = {"input_kind", "input_bundle", "input_files"}
        if self.original.model_dump(exclude=mutable) != self.effective.model_dump(exclude=mutable):
            raise ValueError("attribution corrections cannot change the attempt or its results")
        return self
