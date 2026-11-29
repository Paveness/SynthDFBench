from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from . import __version__
from .config import load_config
from .evaluation import evaluate_case
from .experiments import generate_experiment, validate_experiment
from .models import PluginSelection
from .pipeline import generate_case
from .reports import generate_experiment_report
from .plugins.registry import default_registry
from .schema_export import export_schemas
from .sqlite_extraction_runner import extract_sqlite_urls
from .tool_run_models import RunObservation, ToolDetails
from .tool_runs import record_tool_run, validate_tool_run
from .validation import validate_case


def evaluator_selection(name: str, options_file: Path | None) -> PluginSelection:
    options = {}
    if options_file is not None:
        options = json.loads(options_file.read_text(encoding="utf-8-sig"))
        if not isinstance(options, dict):
            raise ValueError("evaluator options file must contain a JSON object")
    return PluginSelection(name=name, options=options)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="synthdfbench", description="Synthetic DFIR case framework")
    root.add_argument("--version", action="version", version=__version__)
    root.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    commands = root.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="Check Python, dependencies and SQLite capabilities")
    doctor.add_argument("--require-dbstat", action="store_true", help="Require working page-targeting SQLite capabilities")
    reproduce = commands.add_parser("reproduce", help="Replay a saved recipe and verify identical evidence")
    reproduce.add_argument("case_dir", type=Path)
    reproduce.add_argument("--output-dir", type=Path, default=Path("cases"))
    reproduce.add_argument("--case-id")
    generate = commands.add_parser("generate", help="Generate and verify one complete case")
    generate.add_argument("--config", type=Path)
    generate.add_argument("--output-dir", type=Path)
    generate.add_argument("--case-id")
    generate.add_argument("--seed", type=int)
    generate.add_argument("--generator")
    generate.add_argument("--mutator")
    generate.add_argument("--image-builder")
    generate.add_argument("--records", type=int, help="Record count for the selected SQLite generator")
    generate.add_argument("--severity", type=float)
    experiment = commands.add_parser("experiment", help="Generate a clean extraction case or matching control and corrupted cases")
    experiment.add_argument("--config", type=Path, help="Use the same TOML recipe as generate")
    experiment.add_argument("--output-dir", type=Path, default=Path("experiments"),
                            help="Experiment directory (default: ./experiments; separate from case config)")
    experiment.add_argument("--experiment-id", help="EXP- followed by 1-40 uppercase letters, digits, _ or -")
    experiment_kind = experiment.add_mutually_exclusive_group(required=True)
    experiment_kind.add_argument("--clean-only", action="store_true", help="Generate one unchanged extraction case; requires noop")
    experiment_kind.add_argument("--severities", type=float, nargs="+",
                            help="Unique levels >0 and <=1; control 0 is added automatically")
    experiment.add_argument("--seed", type=int)
    experiment.add_argument("--generator")
    experiment.add_argument("--mutator")
    experiment.add_argument("--image-builder")
    experiment.add_argument("--records", type=int, help="Record count for the selected SQLite generator")
    batch = commands.add_parser("batch", help="Atomically generate matching experiments across deterministic seeds")
    batch.add_argument("--config", type=Path)
    batch.add_argument("--output-dir", type=Path, default=Path("batches"))
    batch.add_argument("--batch-id")
    batch.add_argument("--seeds", type=int, nargs="+", required=True)
    batch_kind = batch.add_mutually_exclusive_group(required=True)
    batch_kind.add_argument("--clean-only", action="store_true")
    batch_kind.add_argument("--severities", type=float, nargs="+")
    for name in ("generator", "mutator", "image-builder"):
        batch.add_argument("--" + name)
    batch.add_argument("--records", type=int)
    validate_batch_cmd = commands.add_parser("validate-batch", help="Verify every experiment and seed link in a saved batch")
    validate_batch_cmd.add_argument("batch_dir", type=Path)
    catalog = commands.add_parser("catalog-build", help="Build a new derived SQLite metadata snapshot from validated source records")
    catalog.add_argument("experiment_dirs", type=Path, nargs="+")
    catalog.add_argument("--results-root", type=Path, help="Existing parent of the experiment results directories (default: ./results)")
    catalog.add_argument("--output-dir", type=Path, required=True, help="Fresh snapshot directory, outside source experiment/result folders")
    catalog_list = commands.add_parser("catalog-list", help="List metadata from a verified catalog snapshot as JSON")
    catalog_list.add_argument("catalog_dir", type=Path)
    catalog_list.add_argument("--table", choices=("experiments", "cases", "runs", "reports"), default="experiments")
    catalog_list.add_argument("--experiment-id")
    catalog_summary = commands.add_parser("catalog-summary", help="Summarize verified catalog snapshot counts as JSON")
    catalog_summary.add_argument("catalog_dir", type=Path)
    validate_experiment_cmd = commands.add_parser(
        "validate-experiment", help="Verify matching inputs, linked cases and all hashes",
    )
    validate_experiment_cmd.add_argument("experiment_dir", type=Path)
    validate = commands.add_parser("validate", help="Validate contracts, links, and SHA-256 hashes")
    validate.add_argument("case_dir", type=Path)
    evaluate = commands.add_parser("evaluate", help="Normalize and score a tool CSV export")
    evaluate.add_argument("case_dir", type=Path)
    evaluate.add_argument("--results", type=Path, required=True)
    evaluate.add_argument("--evaluator", default="demo-csv")
    evaluate.add_argument("--evaluator-options", type=Path,
                          help="JSON adapter options: column mapping, matching and normalization")
    evaluate.add_argument("--output", type=Path)
    extract = commands.add_parser("extract-sqlite-urls", help="Query active urls rows from a standalone SQLite copy; no recording or scoring")
    extract.add_argument("database", type=Path)
    extract.add_argument("--output-dir", type=Path, required=True, help="Fresh attempts are published under this root, outside the input directory")
    extract.add_argument("--attempt-id", help="EXTRACT- followed by 1-40 uppercase letters, digits, _ or -")
    extract.add_argument("--expected-sha256", help="Expected input SHA-256 (exactly 64 hexadecimal characters)")
    extract.add_argument("--timeout-seconds", type=float, default=30.0, help="Worker timeout >0 and <=300 (default: 30)")
    record = commands.add_parser("record-run", help="Record a manual tool attempt and preserve its outputs")
    record.add_argument("case_dir", type=Path)
    record.add_argument("--tool", required=True, help="Tool name, e.g. Autopsy")
    record.add_argument("--tool-version", help="Actual tested version; omitted means not recorded")
    record.add_argument("--settings-file", type=Path, help="JSON object of settings actually used")
    record.add_argument("--status", choices=("success", "partial", "failed"), required=True)
    record.add_argument("--results", type=Path, help="Original exported file; required for success/partial")
    record.add_argument(
        "--normalize-export", choices=("autopsy-sqlite-title-quotes-v1",),
        help="Preserve the raw export and create a separately recorded derived CSV for this narrow serialization issue",
    )
    scoring = record.add_mutually_exclusive_group()
    scoring.add_argument("--evaluation", type=Path, help="Existing evaluation JSON to verify and archive")
    scoring.add_argument("--evaluate", action="store_true", help="Score a normalized CSV while recording")
    record.add_argument("--evaluator", help="Evaluator plugin for --evaluate (default: demo-csv)")
    record.add_argument("--evaluator-options", type=Path, help="JSON adapter options for --evaluate")
    record.add_argument("--input-kind", choices=("artifact", "evidence"), default="artifact",
                        help="Input used by the tool: mutated bundle or packaged evidence")
    record.add_argument("--error", help="Error/limitation description; required for partial/failed")
    record.add_argument("--notes", default="")
    record.add_argument("--performed-at", help="Actual test timestamp with timezone; omit if unknown")
    record.add_argument("--attachment", type=Path, action="append", default=[], help="Screenshot/log; repeatable")
    record.add_argument("--run-id", help="RUN- followed by 1-40 uppercase letters, digits, _ or -")
    record.add_argument("--output-dir", type=Path, help="Default: results/<experiment-or-case-ID>/runs")
    record.add_argument("--experiment-dir", type=Path, help="Normally detected from the case directory")
    validate_run = commands.add_parser("validate-run", help="Verify a saved run, captured outputs and input case")
    validate_run.add_argument("run_dir", type=Path)
    validate_run.add_argument("--case-dir", type=Path, help="Override if the original case has moved")
    validate_run.add_argument("--experiment-dir", type=Path, help="Override experiment location if needed")
    correct_input = commands.add_parser(
        "correct-run-input", help="Append a supported input-attribution correction for the same actual attempt",
    )
    correct_input.add_argument("run_dir", type=Path)
    correct_input.add_argument("--input-kind", choices=("artifact", "evidence"), required=True)
    correct_input.add_argument("--reason", required=True, help="Why the original attribution needs correction")
    correct_input.add_argument("--operator", required=True, help="Examiner making the correction")
    correct_input.add_argument("--basis", required=True, help="External observation connecting this source to the same actual attempt")
    correct_input.add_argument("--observed-input-sha256", required=True, help="Observed source SHA-256; must match the corrected primary input")
    correct_input.add_argument("--support-file", type=Path, action="append", required=True,
                               help="Supporting source report/log; repeatable; at least one required")
    correct_input.add_argument("--same-attempt", action="store_true", required=True,
                               help="Explicitly attest this corrects the same actual execution, not a new tool run")
    correct_input.add_argument("--correction-id", help="CORR- followed by 1-40 uppercase letters, digits, _ or -")
    correct_input.add_argument("--previous-correction-id", help="Current final correction ID, required when already corrected")
    correct_input.add_argument("--case-dir", type=Path, help="Override if the original case has moved")
    correct_input.add_argument("--experiment-dir", type=Path, help="Override experiment location if needed")
    inspect_corrections = commands.add_parser(
        "inspect-corrections", help="Verify and print original/effective run attribution and correction provenance as JSON",
    )
    inspect_corrections.add_argument("run_dir", type=Path)
    inspect_corrections.add_argument("--case-dir", type=Path, help="Override if the original case has moved")
    inspect_corrections.add_argument("--experiment-dir", type=Path, help="Override experiment location if needed")
    report = commands.add_parser("report-experiment", help="Combine verified recorded attempts into Markdown, CSV and JSON")
    report.add_argument("experiment_dir", type=Path)
    report.add_argument("--runs-dir", type=Path, help="Default: results/<experiment-ID>/runs")
    report.add_argument("--tool", help="Filter by tool name (case-insensitive); retain all matching attempts")
    report.add_argument("--case-id", dest="case_ids", action="append",
                        help="Include this case; repeat for more cases. Default: all cases; retain every matching attempt")
    report.add_argument("--output-dir", type=Path, help="Default: results/<experiment-ID>/reports")
    report.add_argument("--report-id", help="REPORT- followed by 1-40 uppercase letters, digits, _ or -")
    robustness = commands.add_parser("report-robustness", help="Aggregate verified experiments by tool, mutation and severity")
    robustness.add_argument("experiment_dirs", type=Path, nargs="+")
    robustness.add_argument("--runs-dir", dest="runs_dirs", type=Path, action="append",
                            help="Repeat once per experiment in the same order; defaults to results/<ID>/runs")
    robustness.add_argument("--tool", help="Optional tool-name filter")
    robustness.add_argument("--output-dir", type=Path)
    robustness.add_argument("--report-id")
    dashboard = commands.add_parser("dashboard", help="Open a local experiment dashboard in your browser")
    dashboard.add_argument("--project-dir", type=Path, default=Path("."))
    dashboard.add_argument("--experiments-dir", type=Path, help="Override the experiments parent folder")
    dashboard.add_argument("--results-dir", type=Path, help="Override the results parent folder")
    dashboard.add_argument("--port", type=int, default=0, help="Local port; 0 chooses an available port")
    dashboard.add_argument("--no-browser", action="store_true", help="Print the address without opening a browser")
    commands.add_parser("plugins", help="List registered plugins and their option schemas")
    schemas = commands.add_parser("schemas", help="Export/update JSON Schema contract files")
    schemas.add_argument("--output", type=Path, default=Path("schemas"))
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logger = logging.getLogger("synthdfbench")
    console = logging.StreamHandler()  # stderr; stdout is reserved for command results.
    console.setLevel(args.log_level)
    console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    previous_level, previous_propagate = logger.level, logger.propagate
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.addHandler(console)
    try:
        if args.command == "doctor":
            from .doctor import runtime_status
            status = runtime_status(require_dbstat=args.require_dbstat)
            print(json.dumps(status, indent=2))
            return 0 if status["ready"] else 1
        elif args.command == "reproduce":
            from .reproducibility import reproduce_case
            print(reproduce_case(args.case_dir, args.output_dir, case_id=args.case_id))
        elif args.command == "generate":
            overrides = {
                key: getattr(args, key)
                for key in ("output_dir", "seed", "generator", "mutator", "image_builder", "records", "severity")
            }
            result = generate_case(load_config(args.config, overrides), case_id=args.case_id)
            print(result)
        elif args.command == "validate":
            validate_case(args.case_dir)
            print(f"Verified {args.case_dir.resolve()}")
        elif args.command == "experiment":
            overrides = {key: getattr(args, key) for key in
                         ("seed", "generator", "mutator", "image_builder", "records")}
            settings = load_config(args.config, overrides)
            result = generate_experiment(
                settings.run, args.output_dir, severities=args.severities or [],
                experiment_id=args.experiment_id,
                mode="extraction" if args.clean_only else "corruption",
            )
            print(result)
        elif args.command == "validate-experiment":
            validate_experiment(args.experiment_dir)
            print(f"Verified matching experiment {args.experiment_dir.resolve()}")
        elif args.command == "batch":
            from .batches import generate_batch
            settings = load_config(args.config, {key: getattr(args, key) for key in
                                                 ("generator", "mutator", "image_builder", "records")})
            print(generate_batch(settings.run, args.output_dir, seeds=args.seeds,
                severities=args.severities or [], batch_id=args.batch_id,
                mode="extraction" if args.clean_only else "corruption"))
        elif args.command == "validate-batch":
            from .batches import validate_batch
            saved = validate_batch(args.batch_dir)
            print(f"Verified {saved.batch_id}: {len(saved.experiments)} experiments")
        elif args.command == "catalog-build":
            from .catalog import build_catalog
            print(build_catalog(args.experiment_dirs, results_root=args.results_root, output_dir=args.output_dir))
        elif args.command == "catalog-list":
            from .catalog import list_catalog
            print(json.dumps(list_catalog(args.catalog_dir, table=args.table, experiment_id=args.experiment_id), indent=2))
        elif args.command == "catalog-summary":
            from .catalog import summarize_catalog
            print(json.dumps(summarize_catalog(args.catalog_dir), indent=2))
        elif args.command == "evaluate":
            result = evaluate_case(
                args.case_dir, args.results,
                evaluator=evaluator_selection(args.evaluator, args.evaluator_options),
                output=args.output,
            )
            print(result)
        elif args.command == "extract-sqlite-urls":
            result = extract_sqlite_urls(
                args.database, args.output_dir, attempt_id=args.attempt_id,
                expected_sha256=args.expected_sha256, timeout_seconds=args.timeout_seconds,
            )
            print(result.directory)
            if result.status != "success":
                return 1
        elif args.command == "record-run":
            if (args.evaluator is not None or args.evaluator_options is not None) and not args.evaluate:
                raise ValueError("--evaluator and --evaluator-options require --evaluate")
            settings = None
            if args.settings_file is not None:
                settings = json.loads(args.settings_file.read_text(encoding="utf-8-sig"))
            observation = RunObservation(
                tool=ToolDetails(name=args.tool, version=args.tool_version, settings=settings),
                status=args.status, performed_at=args.performed_at, error=args.error, notes=args.notes,
            )
            result = record_tool_run(
                args.case_dir, observation, results_path=args.results, evaluation_path=args.evaluation,
                evaluate=args.evaluate,
                evaluator=evaluator_selection(args.evaluator or "demo-csv", args.evaluator_options)
                if args.evaluate else None,
                input_kind=args.input_kind, attachments=args.attachment, output_dir=args.output_dir,
                run_id=args.run_id, experiment_dir=args.experiment_dir,
                normalization=args.normalize_export,
            )
            print(result)
        elif args.command == "validate-run":
            record = validate_tool_run(args.run_dir, case_dir=args.case_dir, experiment_dir=args.experiment_dir)
            print(f"Verified {record.run_id}: case={record.case.case_id} status={record.status}")
        elif args.command == "correct-run-input":
            from .corrections import correct_run_attribution
            print(correct_run_attribution(
                args.run_dir, input_kind=args.input_kind, reason=args.reason, operator=args.operator,
                basis=args.basis, observed_input_sha256=args.observed_input_sha256,
                supporting_files=args.support_file, same_attempt=args.same_attempt,
                correction_id=args.correction_id, previous_correction_id=args.previous_correction_id,
                case_dir=args.case_dir, experiment_dir=args.experiment_dir,
            ))
        elif args.command == "inspect-corrections":
            from .corrections import resolve_run_attribution
            resolved = resolve_run_attribution(args.run_dir, case_dir=args.case_dir, experiment_dir=args.experiment_dir)
            print(resolved.model_dump_json(indent=2))
        elif args.command == "report-experiment":
            print(generate_experiment_report(args.experiment_dir, runs_dir=args.runs_dir,
                tool=args.tool, output_dir=args.output_dir, report_id=args.report_id, case_ids=args.case_ids))
        elif args.command == "report-robustness":
            from .robustness import generate_robustness_report
            print(generate_robustness_report(args.experiment_dirs, runs_dirs=args.runs_dirs,
                tool=args.tool, output_dir=args.output_dir, report_id=args.report_id))
        elif args.command == "dashboard":
            from .dashboard import run_dashboard
            run_dashboard(args.project_dir, experiments_dir=args.experiments_dir, results_dir=args.results_dir,
                          port=args.port, browser=not args.no_browser)
        elif args.command == "plugins":
            print(json.dumps(default_registry().describe(), indent=2))
        elif args.command == "schemas":
            export_schemas(args.output)
            print(args.output.resolve())
    except Exception as exc:
        # Boundary for third-party plugin errors; library APIs preserve exception chains.
        logger.error("%s", exc, exc_info=args.log_level == "DEBUG")
        return 1
    finally:
        logger.removeHandler(console)
        console.close()
        logger.setLevel(previous_level)
        logger.propagate = previous_propagate
    return 0

