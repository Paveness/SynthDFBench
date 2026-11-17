"""Replay a saved case through the existing core and verify its evidence bytes."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from .config import Settings
from .errors import SynthDFBenchError
from .experiments import truth_content_hash
from .ids import new_case_id, validate_case_id
from .models import GroundTruth
from .pipeline import STAGES, generate_case
from .plugins.registry import Registry, default_registry
from .storage import bundle_hashes, read_model, safe_file, staged_directory
from .validation import validate_case


def reproduce_case(
    case_dir: Path, output_dir: Path, *, case_id: str | None = None,
    registry: Registry | None = None,
) -> Path:
    """Publish a new case only when the saved recipe produces identical evidence.

    Case IDs, timestamps and logs may differ. Version equality alone cannot
    establish reproducibility: actual clean, mutated and evidence hashes and
    semantic truth must also agree. The source case remains unchanged.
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
        with TemporaryDirectory(prefix=".replay-", dir=staging) as temporary:
            replay_root = Path(temporary).resolve()
            if not replay_root.is_relative_to(staging.resolve()):
                raise SynthDFBenchError("reproduction staging escaped its owned directory")
            generated = generate_case(
                Settings(output_dir=replay_root, run=original.config),
                case_id=identifier, registry=registry,
            )
            candidate = validate_case(generated)
            for kind in ("clean", "mutated", "evidence"):
                first, second = getattr(original, kind), getattr(candidate, kind)
                if first != second or bundle_hashes(case_dir, first) != bundle_hashes(generated, second):
                    raise SynthDFBenchError(
                        f"reproduction differs: {kind} bytes; check saved runtime and dependency versions"
                    )
            before = read_model(safe_file(case_dir, "ground_truth.json"), GroundTruth)
            after = read_model(safe_file(generated, "ground_truth.json"), GroundTruth)
            if truth_content_hash(before) != truth_content_hash(after):
                raise SynthDFBenchError("reproduction differs: semantic ground truth")
            if original.schema_version == "1.1":
                from .wal_expectations import validate_expected_results
                first = validate_expected_results(case_dir, original).model_dump(exclude={"case_id", "original_truth_sha256"})
                second = validate_expected_results(generated, candidate).model_dump(exclude={"case_id", "original_truth_sha256"})
                if first != second:
                    raise SynthDFBenchError("reproduction differs: WAL expected semantics or provenance")
            for path in generated.iterdir():
                target = staging / path.name
                if not path.resolve().is_relative_to(replay_root) or target.parent.resolve() != staging.resolve():
                    raise SynthDFBenchError("reproduction move escaped its owned staging directory")
                path.rename(target)
        validate_case(staging)
    return destination
