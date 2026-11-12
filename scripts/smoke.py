"""Exercise generation, real SQLite extraction, recording and reports locally.

Install the checkout with the dev and member3 extras before running this file.
The extractor reads only generated artifacts. It does not receive ground truth.
This is an integration smoke test, not an Autopsy validation or recovery claim.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_extraction import ExtractionJobs
from synthdfbench.dashboard_recording import BrowserFile
from synthdfbench.doctor import runtime_status
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import GroundTruth, Manifest, MutationLog, PluginSelection, RunConfig
from synthdfbench.plugins.chrome_visits import validate_truth
from synthdfbench.reports import generate_experiment_report
from synthdfbench.robustness import generate_robustness_report
from synthdfbench.sqlite_extraction_runner import extract_sqlite_urls
from synthdfbench.storage import read_model, safe_file, sha256, write_json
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


def _visits_fixture(experiment: Path, manifest) -> tuple[int, dict]:
    """Check the logged visits window after experiment integrity validation."""
    if (len(manifest.cases) != 2 or manifest.cases[0].role != "control"
            or manifest.cases[1].role != "corrupted" or manifest.cases[1].severity != 0.25):
        raise SynthDFBenchError("expected one visits control and one 0.25 overwrite case")
    control, damaged = manifest.cases
    controls = experiment / control.case_path
    variants = experiment / damaged.case_path
    control_manifest = read_model(safe_file(controls, "manifest.json"), Manifest)
    variant_manifest = read_model(safe_file(variants, "manifest.json"), Manifest)
    truth = read_model(safe_file(controls, "ground_truth.json"), GroundTruth)
    validate_truth(truth, 100)
    clean = safe_file(controls, control_manifest.clean.primary)
    original = clean.read_bytes()
    after = safe_file(variants, variant_manifest.mutated.primary).read_bytes()
    mutation = read_model(safe_file(variants, "mutation.json"), MutationLog)
    if len(mutation.changes) != 1:
        raise SynthDFBenchError("fixture requires one logged visits-page overwrite")
    change = mutation.changes[0]
    detail = change.details
    page, page_offset, start, length = (detail.get("page_number"), detail.get("page_byte_offset"),
                                        change.offset, change.length)
    page_size = int.from_bytes(original[16:18], "big") or 65536
    if page_size == 1:
        page_size = 65536
    if (detail.get("table") != "visits" or change.operation != "overwrite"
            or type(page) is not int or page <= 1 or type(page_offset) is not int
            or type(start) is not int or length != 64 or page_offset < 0
            or page_offset + length > page_size or start != (page - 1) * page_size + page_offset
            or detail.get("byte_offset") != start or detail.get("byte_end_exclusive") != start + length):
        raise SynthDFBenchError("visits overwrite window is inconsistent with its mutation log")
    # Confirm page ownership independently on the intact database.
    with closing(sqlite3.connect(clean.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        connection.execute("CREATE VIRTUAL TABLE temp.smoke_pages USING dbstat(main)")
        owner = connection.execute(
            "SELECT count(*) FROM smoke_pages WHERE name='visits' AND pagetype='leaf' AND pageno=?", (page,)
        ).fetchone()[0]
    old, new = original[start:start + length], after[start:start + length]
    changed = sum(a != b for a, b in zip(old, new))
    if (owner != 1 or len(original) != len(after) or len(old) != length or len(new) != length
            or new != bytes(length) or changed == 0 or detail.get("bytes_changed") != changed
            or original[:start] != after[:start] or original[start + length:] != after[start + length:]):
        raise SynthDFBenchError("logged visits-page overwrite does not match the actual bytes")
    return len(truth.records), {"visits_pages": [page], "bytes_changed": changed}


def _wait_for_extraction(jobs: ExtractionJobs, request_id: str) -> dict:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        job = jobs.latest(request_id)
        if job is None or job["request_id"] != request_id:
            raise SynthDFBenchError("extraction request identity was lost")
        if job["status"] != "running":
            if job["status"] != "succeeded":
                raise SynthDFBenchError(f"extraction service failed: {job['service_error']}")
            return job
        time.sleep(0.05)
    raise SynthDFBenchError("timed out waiting for the case-bound extraction service")


def _check_damage_errors(job: dict) -> None:
    """Only a damaged query/serialization failure is an acceptable tool outcome."""
    for error in job["errors"]:
        stage, kind = error["stage"], error["type"]
        code = error.get("sqlite_errorcode")
        sqlite_error = (type(code) is int and kind in {"DatabaseError", "OperationalError", "DataError"}
                        and (code & 0xff) in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
        damaged = ((stage in {"open", "schema", "query", "fetch"} and sqlite_error)
                   or (stage == "fetch" and kind == "OperationalError" and code is None
                       and error["message"].startswith("Could not decode to UTF-8 column "))
                   or (stage == "serialization" and kind == "ValueError"
                       and error["message"].startswith("unsupported SQLite scalar for CSV")))
        if not damaged:
            raise SynthDFBenchError(f"extraction infrastructure failed: {stage} ({kind}): {error['message']}")


def _csv_rejected(error: Exception) -> bool:
    # The verified handoff supplies fixed headers. Only data-row rejection can
    # be recorded without a score; header and infrastructure errors must fail.
    if not isinstance(error, SynthDFBenchError):
        return False
    match = re.match(
        r"^(?:CSV line ([1-9][0-9]*): |malformed CSV row at line ([1-9][0-9]*)$"
        r"|malformed CSV near line ([1-9][0-9]*): )", str(error),
    )
    return bool(match and int(next(group for group in match.groups() if group is not None)) > 1)


def run_chrome_visits_smoke(output_dir: Path) -> Path:
    """Run one fixed synthetic visits control and actual page-overwrite attempt."""
    runtime = runtime_status(require_dbstat=True)
    if not runtime["ready"]:
        raise SynthDFBenchError("visits smoke runtime is not ready: " + "; ".join(runtime["issues"]))
    from synthdfbench.plugins.registry import default_registry
    registry = default_registry()
    config = RunConfig.model_validate({
        "seed": 12345, "severity": 0,
        "generator": {"name": "sqlite-chrome-visits", "options": {"records": 100}},
        "mutator": {"name": "member3-partial-page-overwrite"},
        "image_builder": {"name": "zip-bundle"},
    })
    for kind in ("generator", "mutator", "image_builder"):
        registry.resolve(kind, getattr(config, kind))
    registry.resolve("evaluator", PluginSelection(name="chrome-visits-csv", options={}))
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=False)
    experiment = generate_experiment(config, output_dir / "experiments", severities=[0.25],
                                     experiment_id="EXP-SMOKE-VISITS", registry=registry)
    manifest = validate_experiment(experiment)
    expected_visits, physical = _visits_fixture(experiment, manifest)
    results_root = output_dir / "results" / manifest.experiment_id
    runs_dir = results_root / "runs"
    store = DashboardStore(output_dir, experiments_dir=output_dir / "experiments",
                           results_dir=output_dir / "results")
    jobs = ExtractionJobs(store)
    cases, saved_runs = [], {}
    try:
        for number, entry in enumerate(manifest.cases, 1):
            case = experiment / entry.case_path
            request_id = str(uuid4())
            started = jobs.start({"request_id": request_id, "experiment_key": experiment.name,
                                  "case_id": entry.case_id, "timeout_seconds": 30})
            if started["request_id"] != request_id:
                raise SynthDFBenchError("extraction accepted a different request ID")
            job = _wait_for_extraction(jobs, request_id)
            _check_damage_errors(job)
            prepared = jobs.prepare_recording({"request_id": request_id})
            recording = prepared["recording"]
            if (prepared["request_id"] != request_id or recording["case_id"] != entry.case_id
                    or recording["experiment_key"] != experiment.name
                    or recording["input_kind"] != "artifact" or recording["normalization"] is not None
                    or prepared["context"]["method"]["key"] != "visits"
                    or recording["observation"]["status"] != job["extraction_status"]
                    or (recording["results"] is not None) != job["csv_available"]
                    or recording["evaluator"] != ({"name": "chrome-visits-csv", "options": {}}
                                                  if job["csv_available"] else None)
                    or len(recording["attachments"]) != 1):
                raise SynthDFBenchError("prepared extraction handoff does not match the selected visits case")
            observation = RunObservation.model_validate(recording["observation"])
            note = (f"Synthetic smoke extraction {job['attempt_id']}; output: {job['directory']}; "
                    f"source SHA-256: {prepared['context']['input']['sha256']}. "
                    "Active visits-table query only; no deleted-row recovery, carving or repair. "
                    "This is not an Autopsy observation.")
            observation = observation.model_copy(update={"notes": note})
            evaluation_error = None
            with tempfile.TemporaryDirectory(prefix="sdfb-smoke-") as temp:
                folder = Path(temp)
                upload = BrowserFile.model_validate(recording["results"]) if recording["results"] else None
                export = None
                if upload:
                    export = folder / upload.name
                    export.write_bytes(upload.decode())
                attachment = BrowserFile.model_validate(recording["attachments"][0])
                provenance = folder / attachment.name
                provenance.write_bytes(attachment.decode())
                selection = PluginSelection.model_validate(recording["evaluator"]) if export else None
                kwargs = dict(results_path=export, attachments=[provenance], output_dir=runs_dir,
                              run_id=f"RUN-SMOKE-{number:03d}", experiment_dir=experiment, registry=registry)
                try:
                    recorded = record_tool_run(case, observation, evaluate=selection is not None,
                                               evaluator=selection, **kwargs)
                except (SynthDFBenchError, ValueError) as error:
                    if export is None or not _csv_rejected(error):
                        raise
                    # A parser rejection is unscored, but never mask changed inputs or outputs.
                    validate_experiment(experiment)
                    if (jobs.prepare_recording({"request_id": request_id}) != prepared
                            or export.read_bytes() != upload.decode()
                            or provenance.read_bytes() != attachment.decode()):
                        raise SynthDFBenchError("prepared payload changed during evaluation") from error
                    evaluation_error = str(error)
                    observation = observation.model_copy(update={"notes": (observation.notes or "")
                        + f"\nEvaluation unavailable: {evaluation_error}"})
                    recorded = record_tool_run(case, observation, **kwargs)
                verified = validate_tool_run(recorded, case_dir=case, experiment_dir=experiment)
                if ((export is None) != (verified.results is None)
                        or (export is not None and (recorded / verified.results.path).read_bytes() != upload.decode())
                        or len(verified.attachments) != 1
                        or (recorded / verified.attachments[0].path).read_bytes() != attachment.decode()):
                    raise SynthDFBenchError("recorded export or provenance differs from the prepared handoff")
            saved_runs[verified.run_id] = (recorded, verified)
            cases.append({"case_id": entry.case_id, "role": entry.role, "severity": entry.severity,
                          "extraction_status": verified.status, "exported_rows": job["row_count"],
                          "extraction_directory": job["directory"], "run_directory": str(recorded),
                          "metrics": verified.metrics.model_dump(mode="json") if verified.metrics else None,
                          "evaluation_error": evaluation_error})
    finally:
        jobs.close()
    report_path = generate_experiment_report(experiment, runs_dir=runs_dir,
        output_dir=results_root / "reports", report_id="REPORT-SMOKE-VISITS")
    saved_report = store.read_saved_report(experiment.name, report_path.name)
    if (len(saved_report.rows) != 2 or len(saved_runs) != 2
            or any(row.run is None or row.run.run_id not in saved_runs for row in saved_report.rows)
            or {row.run.run_id for row in saved_report.rows} != set(saved_runs)):
        raise SynthDFBenchError("saved report does not contain exactly both recorded visits runs")
    for row in saved_report.rows:
        directory, run = saved_runs[row.run.run_id]
        if (row.run != run or row.status != run.status or row.run_directory != str(directory)
                or row.run_sha256 != sha256(directory / "run.json")
                or (row.evaluation.metrics if row.evaluation else None) != run.metrics):
            raise SynthDFBenchError("saved report row does not match its validated run")
    control = cases[0]
    metrics = control["metrics"]
    control_exact = (control["extraction_status"] == "success" and metrics is not None
                     and metrics["true_positives"] == expected_visits
                     and metrics["false_positives"] == metrics["false_negatives"] == 0)
    summary = {
        "passed": control_exact, "controls_exact": control_exact, "mode": "chrome-visits",
        "seed": 12345, "records": 100, "severity": 0.25, "image_builder": "zip-bundle",
        "expected_visits": expected_visits, "physical_overwrite": physical,
        "experiment": str(experiment), "cases": cases, "experiment_report": str(report_path),
        "scope": "Synthetic active-visits extraction and reporting; no Autopsy or deleted-row recovery.",
    }
    result = output_dir / "summary.json"
    write_json(result, summary)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, help="fresh destination; existing directories are rejected")
    parser.add_argument("--mode", choices=("urls", "chrome-visits"), default="urls")
    parser.add_argument("--seeds", type=int, nargs="+")
    parser.add_argument("--records", type=int)
    parser.add_argument("--severities", type=float, nargs="+")
    parser.add_argument("--image-builder", help="registered builder, e.g. fat16-image")
    args = parser.parse_args(argv)
    if args.mode == "chrome-visits" and any(value is not None for value in
            (args.seeds, args.records, args.severities, args.image_builder)):
        parser.error("--seeds, --records, --severities and --image-builder apply only to urls mode")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    target = args.output_dir or Path("smoke") / (
        f"SMOKE-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8].upper()}"
    )
    try:
        if args.mode == "chrome-visits":
            summary_path = run_chrome_visits_smoke(target)
        else:
            summary_path = run_smoke(target, seeds=args.seeds,
                                     records=100 if args.records is None else args.records,
                                     severities=args.severities,
                                     image_builder="zip-bundle" if args.image_builder is None else args.image_builder)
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
