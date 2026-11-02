"""Atomic multi-seed generation and verified regeneration of saved inputs."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import Field
from typing import Annotated

from .config import Settings
from .errors import SynthDFBenchError
from .experiment_models import ExperimentPlan
from .experiments import generate_experiment, truth_content_hash, validate_experiment
from .ids import new_case_id, validate_case_id
from .models import Contract, GroundTruth, RunConfig, Seed
from .pipeline import STAGES, generate_case
from .plugins.registry import Registry, default_registry
from .storage import bundle_hashes, read_model, safe_file, sha256, staged_directory, write_json
from .validation import validate_case


class BatchPlan(Contract):
    batch_id: Annotated[str, Field(pattern=r"^BATCH-[A-Z0-9][A-Z0-9_-]{0,31}$")]
    seeds: list[Seed] = Field(min_length=1, max_length=100)


def generate_batch(run: RunConfig, output_dir: Path, *, seeds: list[int],
                   severities: list[float], batch_id: str | None = None,
                   registry: Registry | None = None) -> Path:
    identifier = batch_id or "BATCH-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:6].upper()
    plan = BatchPlan(batch_id=identifier, seeds=seeds)
    if len(set(plan.seeds)) != len(plan.seeds):
        raise ValueError("batch seeds must be unique")
    levels = ExperimentPlan(experiment_id="EXP-PREFLIGHT", severities=severities).severities
    registry = registry or default_registry()
    for kind in STAGES:
        registry.resolve(kind, getattr(run, kind))
    with staged_directory(output_dir, plan.batch_id, kind="batch") as (staging, destination):
        entries = []
        for index, seed in enumerate(plan.seeds, 1):
            # Short IDs keep nested case paths usable on Windows.
            experiment_id = f"EXP-S{index:03d}-{uuid4().hex[:8].upper()}"
            config = run.model_copy(update={"seed": seed})
            experiment = generate_experiment(config, staging, severities=levels,
                                             experiment_id=experiment_id, registry=registry)
            validate_experiment(experiment)
            entries.append({"seed": seed, "experiment_id": experiment.name,
                            "path": experiment.name,
                            "manifest_sha256": sha256(experiment / "experiment.json")})
        write_json(staging / "batch.json", {"schema_version": "1.0", "batch_id": plan.batch_id,
                   "created_at": datetime.now(timezone.utc).isoformat(), "severities": levels,
                   "experiments": entries, "tool_status": "not_run"})
    return destination


def reproduce_case(case_dir: Path, output_dir: Path, *, case_id: str | None = None,
                   registry: Registry | None = None) -> Path:
    """Publish only if regenerated artifact bytes and semantic truth match.

    IDs, timestamps and logs are intentionally different. Same plugin identities
    are required; cross-runtime differences are detected by comparing actual bytes.
    """
    case_dir, output_dir = case_dir.resolve(), output_dir.resolve()
    original = validate_case(case_dir)
    if output_dir.is_relative_to(case_dir):
        raise ValueError("reproduction output must be outside the source case")
    registry = registry or default_registry()
    for kind in STAGES:
        plugin, _ = registry.resolve(kind, getattr(original.config, kind))
        if plugin.identity != getattr(original.plugins, kind):
            raise SynthDFBenchError(f"cannot reproduce: {kind} plugin version differs")
    identifier = validate_case_id(case_id or new_case_id())
    with staged_directory(output_dir, identifier, kind="reproduction") as (staging, destination):
        generated = generate_case(Settings(output_dir=staging.parent / "generated", run=original.config),
                                  case_id=identifier, registry=registry)
        candidate = validate_case(generated)
        for kind in ("clean", "mutated", "evidence"):
            first, second = getattr(original, kind), getattr(candidate, kind)
            if first != second or bundle_hashes(case_dir, first) != bundle_hashes(generated, second):
                raise SynthDFBenchError(f"reproduction differs: {kind} bytes; check saved runtime and dependency versions")
        before = read_model(safe_file(case_dir, "ground_truth.json"), GroundTruth)
        after = read_model(safe_file(generated, "ground_truth.json"), GroundTruth)
        if truth_content_hash(before) != truth_content_hash(after):
            raise SynthDFBenchError("reproduction differs: semantic ground truth")
        for path in generated.iterdir():
            path.rename(staging / path.name)
        validate_case(staging)
    return destination
