import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .errors import SynthDFBenchError
from .ids import stage_seed
from .models import EvaluationReport, GroundTruth, PluginSelection
from .plugins.base import PluginContext
from .plugins.registry import Registry, default_registry
from .storage import read_model, sha256, write_json
from .validation import validate_case


def evaluate_case(
    case_dir: Path, results_path: Path, *, evaluator: PluginSelection | None = None,
    output: Path | None = None, registry: Registry | None = None,
) -> Path:
    registry = registry or default_registry()
    plugin, options = registry.resolve(
        "evaluator", evaluator or PluginSelection(name="demo-csv")
    )
    manifest = validate_case(case_dir)
    if plugin.name == "sqlite-extraction-csv":
        from .plugins.sqlite_extraction import GENERATOR, verify_database
        if (manifest.plugins.generator.name != GENERATOR or manifest.config.severity != 0
                or manifest.plugins.mutator.name != "noop"):
            raise SynthDFBenchError("The fixed extraction test requires its clean fixture and noop at severity zero")
        verify_database(case_dir / manifest.mutated.primary)
    truth_path = case_dir / "ground_truth.json"
    truth = read_model(truth_path, GroundTruth)
    from .plugins.sqlite_wal import EVALUATOR as WAL_EVALUATOR, GENERATOR as WAL_GENERATOR, records_for_truth
    from .models import ExpectedResultsReference
    expected_ref = None
    if manifest.plugins.generator.name == WAL_GENERATOR:
        if plugin.name != WAL_EVALUATOR:
            raise SynthDFBenchError("WAL cases require sqlite-wal-urls-csv and the predeclared committed-prefix target")
        from .wal_expectations import validate_expected_results
        expected = validate_expected_results(case_dir, manifest)
        expected_ref = ExpectedResultsReference(task_id=expected.task_id, sha256=sha256(case_dir / "expected_results.json"))
        truth = truth.model_copy(update={"records": records_for_truth(expected.expected_records)})
    elif plugin.name == WAL_EVALUATOR:
        raise SynthDFBenchError("sqlite-wal-urls-csv requires a validated WAL case")
    original_hash = sha256(results_path)
    truth_hash = sha256(truth_path)
    with tempfile.TemporaryDirectory(prefix="synthdfbench-evaluate-") as temp:
        ctx = PluginContext(
            manifest.case_id, stage_seed(manifest.config.seed, "evaluator"), Path(temp),
            logging.getLogger(f"synthdfbench.evaluation.{manifest.case_id}"),
        )
        result = plugin.evaluate(ctx, truth, results_path, options)
        if expected_ref is not None:
            result.diagnostics["wal_task"].update(retained_commits=expected.retained_commits,
                total_commits=expected.total_commits, expected_sha256=expected_ref.sha256)
    if sha256(results_path) != original_hash:
        raise SynthDFBenchError("evaluator modified its input export")
    # Guard against accidental changes by in-process evaluator plugins.
    validate_case(case_dir)
    if sha256(truth_path) != truth_hash:
        raise SynthDFBenchError("evaluator modified the ground truth")
    report = EvaluationReport(
        schema_version="1.1" if expected_ref else "1.0", expected_results=expected_ref,
        case_id=manifest.case_id, created_at=datetime.now(timezone.utc),
        evaluator=plugin.identity, parameters=options.model_dump(mode="json"),
        results_name=results_path.name, results_sha256=original_hash,
        ground_truth_sha256=truth_hash, matching_policy=result.matching_policy,
        metrics=result.metrics, diagnostics=result.diagnostics,
    )
    if expected_ref is not None:
        from .wal_expectations import validate_evaluation_target
        validate_evaluation_target(report, case_dir, manifest)
    output = output or case_dir / "evaluations" / f"{plugin.name}-{uuid4().hex}.json"
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, report)  # Exclusive create: never overwrite an existing report/file.
    return output

