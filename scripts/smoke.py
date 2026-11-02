"""Exercise generation, real SQLite extraction, recording and reports locally.

Install the checkout with the dev and member3 extras before running this file.
The extractor reads only generated artifacts. It does not receive ground truth.
This is an integration smoke test, not an Autopsy validation or recovery claim.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.reports import generate_experiment_report
from synthdfbench.robustness import generate_robustness_report
from synthdfbench.sqlite_extraction_runner import extract_sqlite_urls
from synthdfbench.storage import sha256, write_json
from synthdfbench.tool_run_models import RunObservation
from synthdfbench.tool_runs import record_tool_run, validate_tool_run


# The declared task scores active URL IDs, URL, title, visit count and timestamp.
# Extra exported columns remain archived, but are outside this scoring task.
EVALUATOR_OPTIONS = {
    "column_map": {"record_id": "id", "url": "url", "title": "title",
                   "visit_count": "visit_count", "timestamp": "last_visit_time"},
    "match_fields": ["record_id"],
    "compare_fields": ["url", "title", "visit_count", "timestamp"],
    "timestamp_fields": {"timestamp": {"truth_format": "iso8601", "result_format": "chrome_us",
                                      "naive_timezone": "UTC"}},
    "field_types": {"visit_count": "integer"},
    "duplicate_policy": "count-fp",
}


def run_smoke(
    output_dir: Path, *, seeds: list[int] | None = None, records: int = 100,
    severities: list[float] | None = None, image_builder: str = "zip-bundle",
) -> Path:
    """Run two or more seeds into a fresh directory; never overwrite saved work.

    A damaged query may fail or return partial rows. Those are observed tool
    outcomes, not smoke-test failures. Every successful clean control must score
    exactly. Framework/preservation errors abort with their original diagnostics.
    """
    seeds = [12345, 67890] if seeds is None else seeds
    severities = [0.25, 0.5] if severities is None else severities
    if len(seeds) < 2 or len(set(seeds)) != len(seeds):
        raise ValueError("provide at least two distinct seeds for the multi-seed smoke test")
    if type(records) is not int or records < 25:
        raise ValueError("use at least 25 URL records so page truncation has a meaningful target")
    # Resolve and validate all plugin options before reserving the output folder.
    from synthdfbench.plugins.registry import default_registry
    registry = default_registry()
    config = RunConfig.model_validate({
        "seed": seeds[0], "severity": 0,
        "generator": {"name": "sqlite-chrome-history", "options": {"records": records}},
        "mutator": {"name": "member3-database-truncation"},
        "image_builder": {"name": image_builder},
    })
    for kind in ("generator", "mutator", "image_builder"):
        registry.resolve(kind, getattr(config, kind))
    configs = [RunConfig.model_validate({**config.model_dump(), "seed": seed}) for seed in seeds]
    from synthdfbench.experiment_models import ExperimentPlan
    ExperimentPlan(experiment_id="EXP-SMOKE-001", severities=severities)
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=False)
    experiments, runs_dirs, cases, reports = [], [], [], []
    for index, run in enumerate(configs, 1):
        seed = run.seed
        experiment = generate_experiment(
            run, output_dir / "experiments", severities=severities,
            experiment_id=f"EXP-SMOKE-{index:03d}", registry=registry,
        )
        manifest = validate_experiment(experiment)
        experiments.append(experiment)
        results_root = output_dir / "results" / manifest.experiment_id
        runs_dir = results_root / "runs"
        runs_dirs.append(runs_dir)
        for number, entry in enumerate(manifest.cases, 1):
            case = experiment / entry.case_path
            source = experiment / entry.artifact_path
            extracted = extract_sqlite_urls(
                source, results_root / "extractions",
                attempt_id=f"EXTRACT-SMOKE-{number:03d}", expected_sha256=sha256(source),
            )
            execution = json.loads(extracted.diagnostics_path.read_text(encoding="utf-8"))
            evaluation_path, evaluation_error = None, None
            if extracted.csv_path is not None:
                evaluation_output = results_root / "evaluations" / f"{entry.case_id}.json"
                try:
                    evaluation_path = evaluate_case(
                        case, extracted.csv_path,
                        evaluator=PluginSelection(name="generic-csv", options=EVALUATOR_OPTIONS),
                        output=evaluation_output,
                    )
                except (SynthDFBenchError, ValueError) as error:
                    # A malformed recovered scalar is not converted into a zero
                    # score. Preserve the attempt, CSV and explicit limitation.
                    evaluation_error = str(error)
            reason = None if extracted.status == "success" else "\n".join(
                f"{item['stage']} ({item['type']}): {item['message']}" for item in execution["errors"]
            )
            notes = (
                "Executed by scripts/smoke.py against the generated mutated artifact. "
                "Active ordinary urls-table query only; no deleted-row recovery, carving or repair. "
                "This observation concerns the Python SQLite extractor, not Autopsy. "
                f"Execution provenance: {extracted.diagnostics_path}"
            )
            if evaluation_error:
                notes += f"\nEvaluation unavailable: {evaluation_error}"
            observation = RunObservation.model_validate({
                "tool": execution["tool"], "status": extracted.status,
                "performed_at": execution["timing"]["attempt_started_at"],
                "error": reason, "notes": notes,
            })
            attachments = sorted(path for path in extracted.directory.rglob("*")
                                 if path.is_file() and path != extracted.csv_path)
            recorded = record_tool_run(
                case, observation, results_path=extracted.csv_path,
                evaluation_path=evaluation_path, attachments=attachments,
                output_dir=runs_dir, run_id=f"RUN-SMOKE-{number:03d}",
                experiment_dir=experiment,
            )
            verified = validate_tool_run(recorded, case_dir=case, experiment_dir=experiment)
            metrics = verified.metrics.model_dump(mode="json") if verified.metrics else None
            cases.append({
                "experiment_id": manifest.experiment_id, "seed": seed,
                "case_id": entry.case_id, "role": entry.role, "severity": entry.severity,
                "extraction_status": extracted.status, "exported_rows": extracted.row_count,
                "run_directory": str(recorded), "metrics": metrics,
                "evaluation_error": evaluation_error,
            })
        report = generate_experiment_report(
            experiment, runs_dir=runs_dir, output_dir=results_root / "reports",
            report_id="REPORT-SMOKE", tool=execution["tool"]["name"],
        )
        reports.append(str(report))
    robustness = generate_robustness_report(
        experiments, runs_dirs=runs_dirs, output_dir=output_dir / "results/robustness/reports",
        report_id="REPORT-SMOKE-ROBUSTNESS",
    )
    controls = [item for item in cases if item["role"] == "control"]
    controls_exact = all(
        item["extraction_status"] == "success" and item["metrics"] is not None
        and item["metrics"]["true_positives"] == records
        and item["metrics"]["false_positives"] == item["metrics"]["false_negatives"] == 0
        for item in controls
    )
    summary = {
        "passed": controls_exact, "controls_exact": controls_exact,
        "seeds": seeds, "records": records, "severities": severities,
        "image_builder": image_builder, "cases": cases,
        "experiment_reports": reports, "robustness_report": str(robustness),
        "scope": (
            "Generation, integrity, real active-table SQLite extraction, recording and reporting. "
            "Damaged inputs may fail without scores; this is not external Autopsy validation. "
            "Seed/settings reproduce evidence in the same supported runtime; IDs/times/logs differ."
        ),
    }
    result = output_dir / "summary.json"
    write_json(result, summary)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, help="fresh destination; existing directories are rejected")
    parser.add_argument("--seeds", type=int, nargs="+", default=[12345, 67890])
    parser.add_argument("--records", type=int, default=100)
    parser.add_argument("--severities", type=float, nargs="+", default=[0.25, 0.5])
    parser.add_argument("--image-builder", default="zip-bundle", help="registered builder, e.g. fat16-image")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    target = args.output_dir or Path("smoke") / (
        f"SMOKE-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8].upper()}"
    )
    try:
        summary_path = run_smoke(target, seeds=args.seeds, records=args.records,
                                 severities=args.severities, image_builder=args.image_builder)
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        print(summary_path)
        if not summary["passed"]:
            print("Smoke test failed: a clean control did not extract and score exactly.")
            return 1
        print("Smoke test passed. Damaged query outcomes and unavailable scores are preserved in the reports.")
        return 0
    except (OSError, ValueError, SynthDFBenchError) as error:
        parser.exit(1, f"Smoke test failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
