from pathlib import Path

from .errors import SynthDFBenchError
from .ids import stage_seed
from .models import GroundTruth, Manifest, MutationLog
from .storage import checksum_text, read_model, safe_file, sha256


def validate_case(root: Path) -> Manifest:
    root = root.resolve()
    manifest = read_model(safe_file(root, "manifest.json"), Manifest)
    truth = read_model(safe_file(root, "ground_truth.json"), GroundTruth)
    mutation = read_model(safe_file(root, "mutation.json"), MutationLog)
    if truth.case_id != manifest.case_id or mutation.case_id != manifest.case_id:
        raise SynthDFBenchError("case IDs disagree across case documents")
    expected_seeds = {
        kind: stage_seed(manifest.config.seed, kind)
        for kind in ("generator", "mutator", "image_builder")
    }
    if manifest.stage_seeds != expected_seeds:
        raise SynthDFBenchError("manifest stage seeds disagree with the run seed")
    if (
        mutation.plugin != manifest.plugins.mutator
        or mutation.seed != expected_seeds["mutator"]
        or mutation.severity != manifest.config.severity
        or mutation.parameters != manifest.config.mutator.options
    ):
        raise SynthDFBenchError("mutation provenance disagrees with the manifest")
    entries = {entry.path: entry for entry in manifest.files}
    for bundle, prefix, recorded in (
        (manifest.clean, "artifacts/clean/", mutation.before),
        (manifest.mutated, "artifacts/mutated/", mutation.after),
    ):
        if any(not name.startswith(prefix) for name in bundle.files):
            raise SynthDFBenchError(f"artifact files must be inside {prefix}")
        actual = {name.removeprefix(prefix): entries[name].sha256 for name in bundle.files}
        if actual != recorded:
            raise SynthDFBenchError("mutation hash inventory disagrees with the manifest")
    if any(not name.startswith("evidence/") for name in manifest.evidence.files):
        raise SynthDFBenchError("packaged evidence must be inside evidence/")
    for entry in manifest.files:
        path = safe_file(root, entry.path)
        if path.stat().st_size != entry.size_bytes or sha256(path) != entry.sha256:
            raise SynthDFBenchError(f"integrity check failed: {entry.path}")
    expected_checksums = checksum_text(manifest.files, sha256(root / "manifest.json"))
    checksums = safe_file(root, "checksums.sha256").read_text(encoding="utf-8")
    if checksums != expected_checksums:
        raise SynthDFBenchError("checksums.sha256 disagrees with the case")
    from .plugins.sqlite_wal import GENERATOR, MUTATOR
    is_wal = manifest.plugins.generator.name == GENERATOR
    if is_wal != (manifest.plugins.mutator.name == MUTATOR) or is_wal != (manifest.schema_version == "1.1"):
        raise SynthDFBenchError("WAL generator, mutator and manifest version must agree")
    if is_wal:
        if (manifest.clean.format != "sqlite-wal" or manifest.mutated.format != "sqlite-wal"
                or manifest.clean.primary != "artifacts/clean/history.sqlite"
                or manifest.mutated.primary != "artifacts/mutated/history.sqlite"
                or set(manifest.clean.files) != {"artifacts/clean/history.sqlite", "artifacts/clean/history.sqlite-wal"}
                or set(manifest.mutated.files) != {"artifacts/mutated/history.sqlite", "artifacts/mutated/history.sqlite-wal"}):
            raise SynthDFBenchError("WAL case must inventory exactly the adjacent database/WAL pair")
        from .wal_expectations import validate_expected_results
        validate_expected_results(root, manifest)
    return manifest

