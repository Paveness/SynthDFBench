"""Coordinate matching case generation without executing external forensic tools."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import __version__
from .config import Settings
from .errors import SynthDFBenchError
from .experiment_models import (
    ExperimentCase, ExperimentManifest, ExperimentPlan, experiment_case_id,
)
from .models import GroundTruth, Manifest, MutationLog, RunConfig
from .pipeline import STAGES, generate_case
from .plugins.registry import Registry, default_registry
from .storage import (
    bundle_hashes, case_logger, read_model, safe_file, sha256, staged_directory, write_json,
)
from .validation import validate_case


def new_experiment_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"EXP-{stamp}-{uuid4().hex[:8].upper()}"


def truth_content_hash(truth: GroundTruth) -> str:
    """Compare content, ignoring per-case IDs and irrelevant record ordering."""
    data = truth.model_dump(mode="json", exclude={"case_id"})
    data["records"] = sorted(data["records"], key=lambda record: record["record_id"])
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _check_variant(case: Path, manifest: Manifest, severity: float) -> None:
    mutation = read_model(safe_file(case, "mutation.json"), MutationLog)
    if severity == 0:
        expected = manifest.clean.model_dump()
        expected["primary"] = expected["primary"].replace("artifacts/clean/", "artifacts/mutated/", 1)
        expected["files"] = [name.replace("artifacts/clean/", "artifacts/mutated/", 1)
                             for name in expected["files"]]
        if (manifest.mutated.model_dump() != expected
                or mutation.before != mutation.after or mutation.changes):
            raise SynthDFBenchError("zero-severity control changed evidence or reported changes")
    elif mutation.before == mutation.after:
        raise SynthDFBenchError("positive severity produced unchanged evidence")


def _check_matching(
    case: Path, manifest: Manifest, baseline: Manifest,
    clean_hashes: dict[str, str], truth_hash: str, severity: float,
) -> None:
    expected = RunConfig.model_validate({**baseline.config.model_dump(), "severity": severity})
    if manifest.config != expected or manifest.plugins != baseline.plugins:
        raise SynthDFBenchError("experiment plugin settings, versions or seeds do not match")
    if (manifest.clean != baseline.clean
            or bundle_hashes(case, manifest.clean) != clean_hashes):
        raise SynthDFBenchError("clean evidence differs between cases; generator is not reproducible")
    truth = read_model(safe_file(case, "ground_truth.json"), GroundTruth)
    if truth_content_hash(truth) != truth_hash:
        raise SynthDFBenchError("ground-truth contents differ between experiment cases")
    _check_variant(case, manifest, severity)


def generate_experiment(
    run: RunConfig, output_dir: Path, *, severities: list[float],
    experiment_id: str | None = None, registry: Registry | None = None,
    mode: str = "corruption",
) -> Path:
    """Generate a clean extraction case or a control with sorted damaged variants.

    Each case reuses generate_case. Matching is verified from actual bytes and
    ground truth, rather than assumed from a common seed. The selected mutator
    must support a byte-preserving zero-severity control. Extraction mode requires
    noop and no severity levels; corruption mode requires at least one level.
    """
    plan = ExperimentPlan(
        experiment_id=experiment_id if experiment_id is not None else new_experiment_id(),
        severities=severities, mode=mode,
    )
    registry = registry or default_registry()
    normalized = run.model_dump()
    for kind in STAGES:
        plugin, options = registry.resolve(kind, getattr(run, kind))
        normalized[kind] = {"name": plugin.name, "options": options.model_dump(mode="json")}
    normalized["severity"] = 0.0
    baseline_config = RunConfig.model_validate(normalized)
    if plan.mode == "extraction" and baseline_config.mutator.name != "noop":
        raise SynthDFBenchError("extraction experiments require the noop mutator")
    if plan.mode == "corruption" and baseline_config.mutator.name == "noop":
        raise SynthDFBenchError("choose a corruption mutator; noop cannot generate corrupted cases")

    levels = [0.0, *plan.severities]
    with staged_directory(output_dir, plan.experiment_id, kind="experiment") as (root, destination):
        with case_logger(plan.experiment_id, root / "run.log") as logger:
            try:
                entries = []
                baseline = None
                clean_hashes = {}
                truth_hash = ""
                for index, severity in enumerate(levels):
                    case_id = experiment_case_id(plan.experiment_id, index)
                    config = RunConfig.model_validate({**normalized, "severity": severity})
                    logger.info("experiment=%s case=%s severity=%s (%s/%s)",
                                plan.experiment_id, case_id, severity, index + 1, len(levels))
                    case = generate_case(
                        Settings(output_dir=root / "cases", run=config),
                        case_id=case_id, registry=registry,
                    )
                    manifest = validate_case(case)
                    if baseline is None:
                        baseline = manifest
                        clean_hashes = bundle_hashes(case, manifest.clean)
                        truth_hash = truth_content_hash(read_model(case / "ground_truth.json", GroundTruth))
                    _check_matching(case, manifest, baseline, clean_hashes, truth_hash, severity)
                    relative = case.relative_to(root).as_posix()
                    entries.append(ExperimentCase(
                        case_id=case_id, role="control" if index == 0 else "corrupted",
                        severity=severity, case_path=relative,
                        artifact_path=f"{relative}/{manifest.mutated.primary}",
                        evidence_path=f"{relative}/{manifest.evidence.primary}",
                        manifest_sha256=sha256(case / "manifest.json"),
                    ))
                assert baseline is not None
                report = ExperimentManifest(
                    mode=plan.mode,
                    experiment_id=plan.experiment_id, created_at=datetime.now(timezone.utc),
                    framework_version=__version__, baseline_config=baseline.config,
                    plugins=baseline.plugins, clean=baseline.clean, clean_sha256=clean_hashes,
                    ground_truth_content_sha256=truth_hash, cases=entries,
                )
                write_json(root / "experiment.json", report)
                (root / "experiment.sha256").write_text(
                    f"{sha256(root / 'experiment.json')}  experiment.json\n", encoding="utf-8",
                )
                validate_experiment(root)
                logger.info("experiment=%s generated %s matching cases; tool tests not run",
                            plan.experiment_id, len(entries))
            except Exception as exc:
                logger.error("experiment=%s failed; no experiment published: %s", plan.experiment_id, exc)
                raise SynthDFBenchError(f"experiment generation failed: {exc}") from exc
    return destination


def validate_experiment(root: Path) -> ExperimentManifest:
    """Verify all case packages, their linkage and the matching control baseline."""
    root = root.resolve()
    report_path = safe_file(root, "experiment.json")
    report = read_model(report_path, ExperimentManifest)
    expected_checksum = f"{sha256(report_path)}  experiment.json\n"
    if safe_file(root, "experiment.sha256").read_text(encoding="utf-8") != expected_checksum:
        raise SynthDFBenchError("experiment.sha256 disagrees with experiment.json")
    baseline = None
    for entry in report.cases:
        manifest_path = safe_file(root, f"{entry.case_path}/manifest.json")
        if sha256(manifest_path) != entry.manifest_sha256:
            raise SynthDFBenchError(f"case manifest hash disagrees with experiment: {entry.case_id}")
        case = manifest_path.parent
        manifest = validate_case(case)
        if (manifest.case_id != entry.case_id
                or entry.artifact_path != f"{entry.case_path}/{manifest.mutated.primary}"
                or entry.evidence_path != f"{entry.case_path}/{manifest.evidence.primary}"):
            raise SynthDFBenchError("experiment case IDs or input paths disagree with case manifest")
        if baseline is None:
            baseline = manifest
            if (report.baseline_config != baseline.config or report.plugins != baseline.plugins
                    or report.clean != baseline.clean):
                raise SynthDFBenchError("experiment baseline disagrees with control")
        _check_matching(case, manifest, baseline, report.clean_sha256,
                        report.ground_truth_content_sha256, entry.severity)
    return report
