"""Prepare the bounded Member 5 matrix and run a real TSK/SQLite companion method.

Native Autopsy examination is separate. Existing evidence is verified and reused
only when its complete effective recipe matches; observations are never invented.
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from synthdfbench.evaluation import evaluate_case
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.reports import generate_experiment_report
from synthdfbench.robustness import generate_robustness_report
from synthdfbench.storage import sha256, write_json
from synthdfbench.tool_run_models import RunObservation
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case

STUDY_ID = "member5-study-20261118"
TOOL_NAME = "TSK + Python sqlite3 active URLs query"
SEEDS = (12345, 67890)
SEVERITIES = (0.25, 0.5)
QUERY = "SELECT id, url, title, visit_count, typed_count, last_visit_time, hidden FROM urls ORDER BY id"
HEADERS = ("id", "url", "title", "visit_count", "typed_count", "last_visit_time", "hidden")
EVALUATOR_OPTIONS = {
    "column_map": {"record_id": "id", "url": "url", "title": "title",
                   "visit_count": "visit_count", "timestamp": "last_visit_time"},
    "match_fields": ["record_id"], "compare_fields": ["url", "title", "visit_count", "timestamp"],
    "timestamp_fields": {"timestamp": {"truth_format": "iso8601", "result_format": "chrome_us", "naive_timezone": "UTC"}},
    "field_types": {"visit_count": "integer"}, "duplicate_policy": "count-fp",
}


def matrix():
    for family, generator, mutator in (
        ("TRUNC", "sqlite-chrome-history", "member3-database-truncation"),
        ("OVER", "sqlite-chrome-history", "member3-partial-page-overwrite"),
        ("WAL", "sqlite-chrome-wal", "sqlite-wal-tail-truncate"),
    ):
        for number, seed in enumerate(SEEDS, 1):
            options = {"records": 100}
            if family == "WAL":
                options["transactions"] = 10
            yield f"EXP-M5-{family}-S{number:02d}", RunConfig.model_validate({
                "seed": seed, "severity": 0,
                "generator": {"name": generator, "options": options},
                "mutator": {"name": mutator},
                "image_builder": {"name": "fat16-image"},
            })


def _write_once(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if json.loads(path.read_bytes()) != value:
            raise ValueError(f"existing study document disagrees: {path}")
    else:
        write_json(path, value)


def prepare(root: Path) -> Path:
    from synthdfbench.plugins.registry import default_registry
    registry = default_registry()
    cases = []
    for identifier, config in matrix():
        experiment = root / "experiments" / identifier
        normalized = config.model_dump(mode="json")
        for kind in ("generator", "mutator", "image_builder"):
            plugin, options = registry.resolve(kind, getattr(config, kind))
            normalized[kind] = {"name": plugin.name, "options": options.model_dump(mode="json")}
        config = RunConfig.model_validate(normalized)
        if not experiment.exists():
            generate_experiment(config, root / "experiments", severities=list(SEVERITIES),
                                experiment_id=identifier)
        saved = validate_experiment(experiment)
        if saved.baseline_config != config or [item.severity for item in saved.cases] != [0, *SEVERITIES]:
            raise ValueError(f"existing experiment has a different study recipe: {experiment}")
        recipe = {"study_id": STUDY_ID, "experiment_id": identifier,
                  "config": config.model_dump(mode="json"), "severities": list(SEVERITIES),
                  "experiment_sha256": sha256(experiment / "experiment.json")}
        _write_once(root / "results" / identifier / "study-recipe.json", recipe)
        for item in saved.cases:
            case = experiment / item.case_path
            manifest = validate_case(case)
            image = case / manifest.evidence.primary
            cases.append({"experiment_id": identifier, "case_id": item.case_id,
                          "role": item.role, "severity": item.severity, "seed": config.seed,
                          "case_directory": str(case), "image": str(image),
                          "image_sha256": sha256(image),
                          "manifest_sha256": sha256(case / "manifest.json")})
        print(f"Prepared {identifier}: 3 verified FAT16 images", flush=True)
    destination = root / "results" / STUDY_ID / "preparation.json"
    _write_once(destination, {"study_id": STUDY_ID, "cases": cases,
                             "scope": "Seeded evidence prepared before external examination; no observed tool results."})
    return destination


def _seal(root: Path):
    paths = sorted(path for path in root.rglob("*") if path.is_file() and path.name != "checksums.sha256")
    with (root / "checksums.sha256").open("x", encoding="utf-8", newline="\n") as stream:
        for path in paths:
            stream.write(f"{sha256(path)}  {path.relative_to(root).as_posix()}\n")


def _verify_seal(root: Path):
    for line in (root / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        path = (root / relative).resolve()
        if not path.is_relative_to(root.resolve()) or sha256(path) != digest:
            raise ValueError(f"saved companion attempt checksum disagrees: {relative}")


def _complete_journal_rows(path: Path):
    """Validate complete worker frames, preserving an unterminated tail as bytes."""
    rows, trailing = [], 0
    if path.exists():
        with path.open("rb") as stream:
            for number, frame in enumerate(stream, 1):
                if not frame.endswith(b"\n"):
                    trailing = len(frame)
                    continue
                try:
                    row = json.loads(frame.decode("utf-8"))
                    if not isinstance(row, list) or len(row) != len(HEADERS):
                        raise ValueError("expected exactly seven SQLite scalars")
                    for value in row:
                        if value is None or type(value) in (str, int):
                            continue
                        if type(value) is float and math.isfinite(value):
                            continue
                        raise ValueError("unsupported SQLite scalar in complete journal frame")
                except (UnicodeError, ValueError, TypeError) as exc:
                    raise RuntimeError(f"invalid complete row journal frame {number}: {exc}") from exc
                rows.append(row)
    return rows, {"complete_rows": len(rows), "journal_present": path.exists(),
                  "unterminated_trailing_frame": bool(trailing), "excluded_trailing_bytes": trailing}


def run_query(extracted: Path, output: Path, *, timeout: float = 30):
    """Run only copied evidence in an isolated process; do not pass expected answers."""
    output.mkdir(parents=True, exist_ok=False)
    private = output / "private-input"
    private.mkdir()
    source_hashes = {}
    for source in sorted(extracted.iterdir()):
        if not source.is_file() or source.name not in {"history.sqlite", "history.sqlite-wal"}:
            raise ValueError(f"unexpected TSK-extracted input: {source}")
        source_hashes[source.name] = sha256(source)
        shutil.copyfile(source, private / source.name)
        if sha256(private / source.name) != source_hashes[source.name]:
            raise ValueError("private input copy differs from TSK extraction")
    worker = Path(__file__).with_name("member5_query_worker.py")
    archived = output / "member5_query_worker.py"
    shutil.copyfile(worker, archived)
    command = [sys.executable, "-I", "-B", str(archived), "--database", str(private / "history.sqlite"),
               "--output", str(output / "query")]
    started = datetime.now(timezone.utc).isoformat()
    clock = time.perf_counter()
    timed_out = False
    try:
        result = subprocess.run(command, cwd=output, capture_output=True, timeout=timeout, check=False)
        stdout, stderr, returncode = result.stdout, result.stderr, result.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout, stderr, returncode = exc.stdout or b"", exc.stderr or b"", None
    duration = time.perf_counter() - clock
    (output / "worker.stdout.txt").write_bytes(stdout)
    (output / "worker.stderr.txt").write_bytes(stderr)
    state_path = output / "query/worker.json"
    if not state_path.is_file():
        if not timed_out:
            raise RuntimeError(f"query worker did not initialize; inspect {output / 'worker.stderr.txt'}")
        reported = None
        state = {"completed": False, "rows": 0, "error": None,
                 "started_at": None, "ended_at": None, "duration_seconds": None,
                 "runtime": {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                             "executable": sys.executable}}
    else:
        state = json.loads(state_path.read_bytes())
        if (not isinstance(state, dict) or type(state.get("completed")) is not bool
                or type(state.get("rows")) is not int or state["rows"] < 0):
            raise RuntimeError("invalid worker completion/count state")
        reported = dict(state)
    journal = output / "query/rows.jsonl"
    rows, journal_summary = _complete_journal_rows(journal)
    if reported is not None and reported["completed"] and not journal_summary["journal_present"]:
        raise RuntimeError("completed worker has no row journal")
    # A completed worker must always agree exactly. Only an actually interrupted
    # worker can leave its state file behind the already flushed row journal.
    if reported is not None and (not timed_out or reported["completed"]) and reported["rows"] != len(rows):
        raise RuntimeError("row journal disagrees with worker state")
    if journal_summary["unterminated_trailing_frame"] and (
        not timed_out or reported is not None and reported["completed"]
    ):
        raise RuntimeError("unterminated row journal frame after a completed or non-timeout worker")
    csv_path = output / "query/urls.csv"
    if timed_out:
        state["completed"] = False
        state["rows"] = len(rows)
        state["error"] = {"stage": "timeout", "type": "TimeoutExpired",
                          "message": f"worker exceeded {timeout} seconds"}
        # Preserve raw worker output. A timeout can interrupt a CSV/journal/state
        # write at different points, so only complete validated journal frames
        # become usable rows in a separately named, explicitly qualified CSV.
        recovered = output / "timeout-complete-rows.csv"
        if rows:
            with recovered.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(HEADERS)
                writer.writerows(rows)
        state["timeout_recovery"] = {
            **journal_summary, "worker_reported_rows": reported["rows"] if reported else None,
            "worker_reported_completed": reported["completed"] if reported else None,
            "raw_worker_csv": "query/urls.csv" if csv_path.exists() else None,
            "usable_csv": recovered.name if rows else None,
            "decision": "Preserved raw outputs; usable CSV contains only complete validated journal rows. Unterminated trailing bytes are retained in the original journal and excluded from scoring.",
        }
        csv_path = recovered if rows else csv_path
    state["worker_reported"] = reported
    state["runtime_source"] = "worker_reported" if reported else "requested_parent_interpreter_unconfirmed_worker"
    if not timed_out and (returncode == 0) != state["completed"]:
        raise RuntimeError("worker exit code disagrees with completion state")
    for name, wanted in source_hashes.items():
        if sha256(extracted / name) != wanted:
            raise ValueError("authoritative TSK-extracted bytes changed during query")
    status = "success" if state["completed"] else ("partial" if rows else "failed")
    if status != "failed" and not csv_path.is_file():
        raise RuntimeError("worker claimed usable results without a CSV")
    state.update({"status": status, "row_count": len(rows), "command": command,
                  "process_started_at": started, "process_duration_seconds": duration,
                  "exit_code": returncode, "timed_out": timed_out,
                  "input_sha256": source_hashes, "worker_sha256": sha256(archived)})
    write_json(output / "execution.json", state)
    return state, csv_path if status != "failed" else None


def run_study(root: Path, tool_dir: Path) -> Path:
    preparation = prepare(root)
    spec = importlib.util.spec_from_file_location("member5_tsk_verifier", Path(__file__).with_name("verify_tsk_image.py"))
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    tsk_version = subprocess.check_output([str(tool_dir / "mmls.exe"), "-V"], stderr=subprocess.STDOUT, timeout=15).decode().strip()
    settings = {
        "method_id": "tsk-python-sqlite3-active-urls-v1", "query": QUERY,
        "filesystem_read": "mmls/fsstat/fls/icat on FAT16 raw image; offset 2048 sectors of 512 bytes",
        "database_read": "ordinary active-row query on private TSK-extracted main database and adjacent WAL",
        "sqlite_controls": {"uri_mode": "ro", "immutable": False, "query_only": True,
                            "trusted_schema": False, "extensions_enabled": False},
        "serialization": "UTF-8 RFC4180-style CSV with seven raw columns; Chrome microsecond timestamps retained",
        "recovery_scope": "active urls only; no carving, deleted-row recovery or repair",
        "timeout_seconds": 30,
    }
    version = f"{tsk_version}; Python {sys.version.split()[0]}; SQLite {sqlite3.sqlite_version}"
    rows = []
    for identifier, _ in matrix():
        experiment = root / "experiments" / identifier
        manifest = validate_experiment(experiment)
        result_root = root / "results" / identifier
        for number, entry in enumerate(manifest.cases, 1):
            case = experiment / entry.case_path
            attempt = result_root / "verification" / entry.case_id / "TSKPY-001"
            run_dir = result_root / "runs" / f"RUN-TSKPY-{number:03d}"
            if run_dir.exists():
                saved = validate_tool_run(run_dir, case_dir=case, experiment_dir=experiment)
                _verify_seal(attempt)
                if saved.tool.name != TOOL_NAME or saved.tool.version != version or saved.tool.settings != settings or saved.input_kind != "evidence":
                    raise ValueError("existing companion run has different conditions")
                execution = json.loads((attempt / "query-attempt/execution.json").read_bytes())
                evaluation_error = json.loads((attempt / "observation.json").read_bytes())["evaluation_error"]
            else:
                attempt.mkdir(parents=True, exist_ok=False)
                began = datetime.now(timezone.utc).isoformat()
                wall_start = time.perf_counter()
                verify_path = verifier.verify(case, tool_dir, attempt / "tsk")
                verification = json.loads(verify_path.read_bytes())
                execution, csv_path = run_query(attempt / "tsk/extracted", attempt / "query-attempt")
                if execution["runtime"]["sqlite"] != sqlite3.sqlite_version or execution["runtime"]["python"] != sys.version.split()[0]:
                    raise RuntimeError("query worker used a different runtime")
                evaluation, evaluation_error = None, None
                if csv_path is not None:
                    evaluator = PluginSelection(name="sqlite-wal-urls-csv") if identifier.startswith("EXP-M5-WAL-") else PluginSelection(name="generic-csv", options=EVALUATOR_OPTIONS)
                    try:
                        evaluation = evaluate_case(case, csv_path, evaluator=evaluator,
                            output=result_root / "evaluations" / f"{entry.case_id}-tsk-python.json")
                    except (SynthDFBenchError, ValueError, RuntimeError) as exc:
                        evaluation_error = str(exc)
                error = execution["error"]
                reason = None if execution["status"] == "success" else (
                    f"{error['stage']}: {error['type']}: {error['message']}" if error else "query did not complete")
                observation = RunObservation.model_validate({
                    "tool": {"name": TOOL_NAME, "version": version, "settings": settings},
                    "status": execution["status"], "error": reason, "performed_at": began,
                    "notes": "Real FAT16 image -> Sleuth Kit extraction -> isolated Python SQLite active URL query. "
                             "Input attribution is the packaged image; both files are retained for WAL cases. "
                             "This companion method is distinct from native Autopsy SQLite-viewer export. "
                             + ("Timeout recovery uses only complete validated row-journal frames; raw worker CSV and the original journal, including excluded trailing bytes, remain preserved. "
                                if execution.get("timeout_recovery") else "")
                             + (f"Evaluation unavailable: {evaluation_error}" if evaluation_error else ""),
                })
                write_json(attempt / "observation.json", {
                    "observation": observation.model_dump(mode="json"), "evaluation_error": evaluation_error,
                    "total_wall_seconds": time.perf_counter() - wall_start,
                    "image_sha256": verification["image_sha256"], "tsk_verification": "tsk/verification.json",
                })
                implementation = attempt / "implementation"
                implementation.mkdir()
                for script in (Path(__file__), Path(__file__).with_name("verify_tsk_image.py")):
                    shutil.copyfile(script, implementation / script.name)
                _seal(attempt)
                attachments = sorted(path for path in attempt.rglob("*") if path.is_file() and path != csv_path)
                record_tool_run(case, observation, results_path=csv_path, evaluation_path=evaluation,
                    input_kind="evidence", attachments=attachments,
                    output_dir=result_root / "runs", run_id=run_dir.name, experiment_dir=experiment)
                saved = validate_tool_run(run_dir, case_dir=case, experiment_dir=experiment)
            row = {"experiment_id": identifier, "seed": manifest.baseline_config.seed,
                   "case_id": entry.case_id, "role": entry.role, "severity": entry.severity,
                   "status": saved.status, "rows": execution["row_count"],
                   "error": saved.error, "evaluation_error": evaluation_error,
                   "metrics": saved.metrics.model_dump(mode="json") if saved.metrics else None,
                   "run_directory": str(run_dir), "verification_directory": str(attempt),
                   "query_seconds": execution["duration_seconds"]}
            rows.append(row)
            print(f"Observed {entry.case_id}: {saved.status}; rows={row['rows']}; F1={row['metrics']['f1'] if row['metrics'] else 'unavailable'}", flush=True)
        report = result_root / "reports" / "REPORT-M5-TSKPY"
        if not report.exists():
            generate_experiment_report(experiment, runs_dir=result_root / "runs", tool=TOOL_NAME,
                                       output_dir=result_root / "reports", report_id=report.name)
    experiments = [root / "experiments" / identifier for identifier, _ in matrix()]
    report_dir = root / "results" / STUDY_ID / "reports"
    robustness = report_dir / "REPORT-M5-TSKPY-ROBUSTNESS"
    if not robustness.exists():
        generate_robustness_report(experiments, tool=TOOL_NAME, output_dir=report_dir, report_id=robustness.name)
    summary = root / "results" / STUDY_ID / "tsk-python-summary.json"
    _write_once(summary, {"study_id": STUDY_ID, "tool": TOOL_NAME, "version": version,
                         "preparation_sha256": sha256(preparation), "cases": rows,
                         "robustness_report": str(robustness),
                         "scope": "Genuine TSK extraction and ordinary SQLite active-row results. No Autopsy observations are generated by this script."})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--tool-dir", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.prepare_only:
        print(prepare(root))
    else:
        tool_dir = (args.tool_dir or root / ".tools/sleuthkit-4.15.0-win32/bin").resolve()
        print(run_study(root, tool_dir))


if __name__ == "__main__":
    main()
