from __future__ import annotations

import platform
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pydantic

from . import __version__
from .config import Settings
from .errors import SynthDFBenchError
from .ids import new_case_id, stage_seed, validate_case_id
from .models import Manifest, MutationLog, PipelinePlugins, PluginSelection, RunConfig
from .plugins.base import PluginContext
from .plugins.registry import Registry, default_registry
from .storage import (
    bundle_hashes, case_logger, checksum_text, inventory, prefixed,
    sha256, staged_case, write_json,
)

STAGES = ("generator", "mutator", "image_builder")


def generate_case(
    settings: Settings, *, case_id: str | None = None, registry: Registry | None = None,
) -> Path:
    registry = registry or default_registry()
    # Resolve and validate every plugin before creating any output.
    resolved = {
        kind: registry.resolve(kind, getattr(settings.run, kind)) for kind in STAGES
    }
    normalized = settings.run.model_dump()
    for kind, (_, options) in resolved.items():
        normalized[kind] = PluginSelection(
            name=getattr(settings.run, kind).name, options=options.model_dump(mode="json")
        ).model_dump()
    config = RunConfig.model_validate(normalized)
    from .plugins.sqlite_wal import GENERATOR as WAL_GENERATOR, MUTATOR as WAL_MUTATOR
    if (config.generator.name == WAL_GENERATOR) != (config.mutator.name == WAL_MUTATOR):
        raise SynthDFBenchError("sqlite-chrome-wal and sqlite-wal-tail-truncate must be used together")
    case_id = validate_case_id(case_id or new_case_id())
    seeds = {kind: stage_seed(config.seed, kind) for kind in STAGES}
    generator, generator_options = resolved["generator"]
    mutator, mutator_options = resolved["mutator"]
    builder, builder_options = resolved["image_builder"]
    with staged_case(settings.output_dir, case_id) as (root, destination):
        with case_logger(case_id, root / "run.log") as logger:
            stage = "setup"
            try:
                clean_dir = root / "artifacts" / "clean"
                mutated_dir = root / "artifacts" / "mutated"
                image_dir = root / "evidence"
                for directory in (clean_dir, mutated_dir, image_dir):
                    directory.mkdir(parents=True)

                def context(kind: str, directory: Path) -> PluginContext:
                    return PluginContext(case_id, seeds[kind], directory, logger)

                stage = "generator"
                logger.info("case=%s stage=%s plugin=%s", case_id, stage, generator.name)
                generated = generator.generate(context(stage, clean_dir), generator_options)
                if generated.ground_truth.case_id != case_id:
                    raise SynthDFBenchError("generator returned ground truth for another case")
                clean_hashes = bundle_hashes(clean_dir, generated.artifacts)
                write_json(root / "ground_truth.json", generated.ground_truth)

                stage = "mutator"
                logger.info("case=%s stage=%s plugin=%s", case_id, stage, mutator.name)
                mutated = mutator.mutate(
                    context(stage, mutated_dir), generated.artifacts, clean_dir,
                    config.severity, mutator_options,
                )
                if bundle_hashes(clean_dir, generated.artifacts) != clean_hashes:
                    raise SynthDFBenchError("mutator modified the clean evidence")
                mutated_hashes = bundle_hashes(mutated_dir, mutated.artifacts)
                mutation_log = MutationLog(
                    case_id=case_id, plugin=mutator.identity, seed=seeds["mutator"],
                    severity=config.severity, parameters=mutator_options.model_dump(mode="json"),
                    before=clean_hashes, after=mutated_hashes,
                    changes=mutated.changes, notes=mutated.notes,
                )
                write_json(root / "mutation.json", mutation_log)

                is_wal = config.generator.name == WAL_GENERATOR
                if is_wal:
                    from .wal_expectations import build_expected
                    from .wal_models import WalFixtureMetadata
                    if not isinstance(generated.fixture_metadata, WalFixtureMetadata):
                        raise SynthDFBenchError("WAL generator did not supply typed fixture metadata")
                    expected = build_expected(root, case_id, generated.fixture_metadata, generated.ground_truth, seeds["generator"])
                    write_json(root / "expected_results.json", expected)

                stage = "image_builder"
                logger.info("case=%s stage=%s plugin=%s", case_id, stage, builder.name)
                image = builder.build(
                    context(stage, image_dir), mutated.artifacts, mutated_dir, builder_options,
                )
                bundle_hashes(image_dir, image)
                if bundle_hashes(mutated_dir, mutated.artifacts) != mutated_hashes:
                    raise SynthDFBenchError("image builder modified the mutated evidence")
                if bundle_hashes(clean_dir, generated.artifacts) != clean_hashes:
                    raise SynthDFBenchError("image builder modified the clean evidence")

                stage = "manifest"
                clean = prefixed(generated.artifacts, "artifacts/clean")
                changed = prefixed(mutated.artifacts, "artifacts/mutated")
                evidence = prefixed(image, "evidence")
                entries = inventory(
                    root, clean.files + changed.files + evidence.files
                    + ["ground_truth.json", "mutation.json"] + (["expected_results.json"] if is_wal else []),
                )
                manifest = Manifest(
                    schema_version="1.1" if is_wal else "1.0",
                    case_id=case_id, created_at=datetime.now(timezone.utc),
                    framework_version=__version__, config=config,
                    plugins=PipelinePlugins(
                        generator=generator.identity, mutator=mutator.identity,
                        image_builder=builder.identity,
                    ),
                    stage_seeds=seeds,
                    environment={
                        "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                        "platform": platform.platform(), "pydantic": pydantic.__version__,
                    },
                    clean=clean, mutated=changed, evidence=evidence, files=entries,
                )
                write_json(root / "manifest.json", manifest)
                (root / "checksums.sha256").write_text(
                    checksum_text(entries, sha256(root / "manifest.json")),
                    encoding="utf-8", newline="\n",
                )
                from .validation import validate_case
                validate_case(root)
                logger.info("case=%s complete; validation passed", case_id)
            except Exception as exc:
                logger.error("case=%s failed at stage=%s: %s", case_id, stage, exc)
                raise SynthDFBenchError(f"{stage} failed: {exc}") from exc
    return destination

