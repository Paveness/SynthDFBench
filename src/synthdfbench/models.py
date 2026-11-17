"""Version-one wire contracts. Export JSON Schemas with the schemas command."""

from __future__ import annotations

import math
import re
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
    model_serializer,
)


def relative_path(value: str) -> str:
    parts = value.split("/")
    if (
        not value
        or PurePosixPath(value).is_absolute()
        or any(part in {"", ".", ".."} for part in parts)
        or any(re.search(r'[<>:"\\|?*\x00-\x1f]', part) for part in parts)
        or any(part.endswith((" ", ".")) for part in parts)
        or any(
            re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0])
            for part in parts
        )
    ):
        raise ValueError("file paths must be portable, case-relative POSIX paths")
    return value


RelativePath = Annotated[str, AfterValidator(relative_path)]
Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
CaseID = Annotated[str, Field(pattern=r"^CASE-[A-Z0-9][A-Z0-9_-]{0,74}$")]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Count = Annotated[int, Field(strict=True, ge=0)]
Seed = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Severity = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class EmptyOptions(Contract):
    pass


class PluginSelection(Contract):
    name: Name
    options: dict[str, JsonValue] = Field(default_factory=dict)


class PluginIdentity(Contract):
    name: Name
    version: str = Field(min_length=1)


class RunConfig(Contract):
    schema_version: Literal["1.0"] = "1.0"
    seed: Seed = 12345
    severity: Severity = 0.0
    generator: PluginSelection = Field(
        default_factory=lambda: PluginSelection(name="sqlite-demo")
    )
    mutator: PluginSelection = Field(default_factory=lambda: PluginSelection(name="noop"))
    image_builder: PluginSelection = Field(
        default_factory=lambda: PluginSelection(name="zip-bundle")
    )


class ArtifactSet(Contract):
    """Paths are relative to a stage directory, or to the case in a manifest."""

    format: Name
    primary: RelativePath
    files: list[RelativePath] = Field(min_length=1)

    @model_validator(mode="after")
    def check_files(self) -> Self:
        if len(self.files) != len(set(self.files)) or self.primary not in self.files:
            raise ValueError("artifact files must be unique and include the primary file")
        return self


class Record(Contract):
    record_id: str = Field(min_length=1)
    fields: dict[str, JsonValue]


class GroundTruth(Contract):
    schema_version: Literal["1.0"] = "1.0"
    case_id: CaseID
    artifact_type: Name
    profile: Name
    records: list[Record]
    notes: str = ""

    @model_validator(mode="after")
    def unique_records(self) -> Self:
        ids = [record.record_id for record in self.records]
        if len(ids) != len(set(ids)):
            raise ValueError("ground truth contains duplicate record IDs")
        return self


class MutationChange(Contract):
    file: RelativePath
    operation: Name
    offset: Count | None = None
    length: Count | None = None
    details: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def paired_range(self) -> Self:
        if (self.offset is None) != (self.length is None):
            raise ValueError("byte changes require both offset and length")
        return self


class MutationLog(Contract):
    schema_version: Literal["1.0"] = "1.0"
    case_id: CaseID
    plugin: PluginIdentity
    seed: Seed
    severity: Severity
    parameters: dict[str, JsonValue]
    before: dict[RelativePath, Sha256]
    after: dict[RelativePath, Sha256]
    changes: list[MutationChange]
    notes: str = ""

    @model_validator(mode="after")
    def referenced_files(self) -> Self:
        if not self.before or not self.after:
            raise ValueError("mutation inventories cannot be empty")
        known = self.before.keys() | self.after.keys()
        if any(change.file not in known for change in self.changes):
            raise ValueError("mutation changes reference an unknown file")
        return self


class FileDigest(Contract):
    path: RelativePath
    sha256: Sha256
    size_bytes: Count


class PipelinePlugins(Contract):
    generator: PluginIdentity
    mutator: PluginIdentity
    image_builder: PluginIdentity


class Manifest(Contract):
    schema_version: Literal["1.0", "1.1"] = "1.0"
    case_id: CaseID
    status: Literal["complete"] = "complete"
    created_at: AwareDatetime
    framework_version: str
    config: RunConfig
    plugins: PipelinePlugins
    stage_seeds: dict[str, Seed]
    environment: dict[str, str]
    clean: ArtifactSet
    mutated: ArtifactSet
    evidence: ArtifactSet
    files: list[FileDigest]

    @model_validator(mode="after")
    def complete_inventory(self) -> Self:
        expected = (
            self.clean.files + self.mutated.files + self.evidence.files
            + ["ground_truth.json", "mutation.json"]
        )
        if self.schema_version == "1.1":
            expected.append("expected_results.json")
        paths = [entry.path for entry in self.files]
        if len(expected) != len(set(expected)):
            raise ValueError("stage output paths must not overlap")
        if len(paths) != len(set(paths)) or set(paths) != set(expected):
            raise ValueError("manifest inventory must cover exactly all case payloads")
        for kind in ("generator", "mutator", "image_builder"):
            if getattr(self.plugins, kind).name != getattr(self.config, kind).name:
                raise ValueError(f"{kind} identity does not match the configuration")
        return self


class Metrics(Contract):
    true_positives: Count
    false_positives: Count
    false_negatives: Count
    precision: Severity
    recall: Severity
    f1: Severity

    @staticmethod
    def scores(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
        return (
            tp / (tp + fp) if tp + fp else 0.0,
            tp / (tp + fn) if tp + fn else 0.0,
            2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0,
        )

    @classmethod
    def from_counts(cls, tp: int, fp: int, fn: int) -> Self:
        precision, recall, f1 = cls.scores(tp, fp, fn)
        return cls(
            true_positives=tp, false_positives=fp, false_negatives=fn,
            precision=precision, recall=recall, f1=f1,
        )

    @model_validator(mode="after")
    def consistent_scores(self) -> Self:
        expected = self.scores(
            self.true_positives, self.false_positives, self.false_negatives
        )
        if any(
            not math.isclose(actual, value, rel_tol=0, abs_tol=1e-12)
            for actual, value in zip((self.precision, self.recall, self.f1), expected)
        ):
            raise ValueError("metrics do not match the confusion counts")
        return self


class ExpectedResultsReference(Contract):
    task_id: str = Field(min_length=1)
    sha256: Sha256


class EvaluationReport(Contract):
    schema_version: Literal["1.0", "1.1"] = "1.0"
    case_id: CaseID
    created_at: AwareDatetime
    evaluator: PluginIdentity
    parameters: dict[str, JsonValue]
    results_name: str
    results_sha256: Sha256
    ground_truth_sha256: Sha256
    matching_policy: str
    metrics: Metrics
    diagnostics: dict[str, JsonValue] | None = None
    expected_results: ExpectedResultsReference | None = None

    @model_serializer(mode="wrap")
    def serialize_legacy(self, handler):
        data = handler(self)
        if self.expected_results is None:
            data.pop("expected_results", None)
        return data

    @model_validator(mode="after")
    def expected_reference_version(self) -> Self:
        if (self.schema_version == "1.1") != (self.expected_results is not None):
            raise ValueError("evaluation 1.1 requires an expected-results reference; 1.0 forbids one")
        return self
