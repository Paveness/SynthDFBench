"""Atomic multi-seed generation using the existing matching experiment runner."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import AwareDatetime, Field, model_validator

from .errors import SynthDFBenchError
from .experiment_models import ExperimentPlan
from .experiments import generate_experiment, validate_experiment
from .models import Contract, RelativePath, RunConfig, Seed, Sha256
from .plugins.registry import Registry, default_registry
from .storage import read_model, safe_file, sha256, staged_directory, write_json

BatchID = Annotated[str, Field(pattern=r"^BATCH-[A-Z0-9][A-Z0-9_-]{0,30}$")]


class BatchEntry(Contract):
    seed: Seed
    path: RelativePath
    manifest_sha256: Sha256


class BatchManifest(Contract):
    schema_version: Literal["1.0"] = "1.0"
    batch_id: BatchID
    created_at: AwareDatetime
    config: RunConfig
    mode: Literal["corruption", "extraction"] = "corruption"
    seeds: list[Seed] = Field(min_length=1, max_length=100)
    severities: list[float]
    experiments: list[BatchEntry] = Field(min_length=1, max_length=100)
    tool_status: Literal["not_run"] = "not_run"

    @model_validator(mode="after")
    def matching_entries(self):
        plan = ExperimentPlan(experiment_id="EXP-BATCH-PREFLIGHT", mode=self.mode, severities=self.severities)
        if self.severities != plan.severities or self.config.severity != 0 or self.config.seed != self.seeds[0]:
            raise ValueError("batch requires sorted severities and a severity-zero baseline")
        if len(set(self.seeds)) != len(self.seeds) or len(self.experiments) != len(self.seeds):
            raise ValueError("batch requires one experiment per distinct seed")
        for index, (seed, entry) in enumerate(zip(self.seeds, self.experiments, strict=True), 1):
            if entry.seed != seed or entry.path != f"EXP-{self.batch_id[6:]}-S{index:03d}":
                raise ValueError("batch seed and experiment path links disagree")
        return self


def generate_batch(run: RunConfig, output_dir: Path, *, seeds: list[int], severities: list[float],
                   batch_id: str | None = None, mode: str = "corruption", registry: Registry | None = None) -> Path:
    registry = registry or default_registry()
    identifier = batch_id or f"BATCH-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:6].upper()}"
    from pydantic import TypeAdapter
    identifier = TypeAdapter(BatchID).validate_python(identifier)
    checked_seeds = TypeAdapter(Annotated[list[Seed], Field(min_length=1, max_length=100)]).validate_python(seeds)
    if len(set(checked_seeds)) != len(checked_seeds):
        raise ValueError("batch seeds must be unique")
    plan = ExperimentPlan(experiment_id="EXP-BATCH-PREFLIGHT", mode=mode, severities=severities)
    normalized = run.model_dump()
    for kind in ("generator", "mutator", "image_builder"):
        plugin, options = registry.resolve(kind, getattr(run, kind))
        normalized[kind] = {"name": plugin.name, "options": options.model_dump(mode="json")}
    normalized["seed"], normalized["severity"] = checked_seeds[0], 0.0
    config = RunConfig.model_validate(normalized)
    with staged_directory(output_dir, identifier, kind="batch") as (staging, destination):
        entries = []
        for index, seed in enumerate(checked_seeds, 1):
            current = RunConfig.model_validate({**config.model_dump(), "seed": seed})
            experiment = generate_experiment(current, staging, severities=plan.severities,
                experiment_id=f"EXP-{identifier[6:]}-S{index:03d}", mode=mode, registry=registry)
            entries.append(BatchEntry(seed=seed, path=experiment.name,
                                      manifest_sha256=sha256(experiment / "experiment.json")))
        write_json(staging / "batch.json", BatchManifest(batch_id=identifier, created_at=datetime.now(timezone.utc),
            config=config, mode=mode, seeds=checked_seeds, severities=plan.severities, experiments=entries))
        (staging / "batch.sha256").write_text(f"{sha256(staging / 'batch.json')}  batch.json\n", encoding="utf-8")
        validate_batch(staging)
    return destination


def validate_batch(root: Path) -> BatchManifest:
    root = root.resolve()
    manifest = read_model(safe_file(root, "batch.json"), BatchManifest)
    if safe_file(root, "batch.sha256").read_text(encoding="utf-8") != f"{sha256(root / 'batch.json')}  batch.json\n":
        raise SynthDFBenchError("batch.sha256 disagrees with batch.json")
    for entry in manifest.experiments:
        path = safe_file(root, f"{entry.path}/experiment.json")
        if sha256(path) != entry.manifest_sha256:
            raise SynthDFBenchError("batch experiment manifest hash changed")
        experiment = validate_experiment(path.parent)
        expected = RunConfig.model_validate({**manifest.config.model_dump(), "seed": entry.seed})
        if (experiment.experiment_id != entry.path or experiment.mode != manifest.mode
                or experiment.baseline_config != expected
                or [case.severity for case in experiment.cases] != [0.0, *manifest.severities]):
            raise SynthDFBenchError("batch experiment recipe, seed or severities disagree")
    return manifest
