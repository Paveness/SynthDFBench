"""Record explicitly observed native Autopsy SQLite-viewer attempts.

This script does not run Autopsy or create a GUI observation. It verifies the
supplied source trace, preserves exports and records the caller's observation.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.export_normalization import AUTOPSY_SQLITE_TITLE_QUOTES, normalize_export
from synthdfbench.experiments import validate_experiment
from synthdfbench.models import PluginSelection
from synthdfbench.storage import sha256, write_json
from synthdfbench.tool_run_models import RunObservation
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case

TOOL_NAME = "Autopsy SQLite viewer"
TOOL_VERSION = "4.23.1"
STUDY_ID = "member5-study-20261118"
EVALUATOR_OPTIONS = {
    "column_map": {"record_id": "id", "url": "url", "title": "title",
                   "visit_count": "visit_count", "timestamp": "last_visit_time"},
    "match_fields": ["record_id"], "compare_fields": ["url", "title", "visit_count", "timestamp"],
    "timestamp_fields": {"timestamp": {"truth_format": "iso8601", "result_format": "chrome_us", "naive_timezone": "UTC"}},
    "field_types": {"visit_count": "integer"}, "duplicate_policy": "count-fp",
}
SETTINGS = {
    "task": "active urls full-table CSV export", "viewer": "SQLite", "table": "urls",
    "export_scope": "entire table", "ingest_modules": [],
    "scored_columns": {"record_id": "id", "url": "url", "title": "title",
                       "visit_count": "visit_count", "timestamp": "last_visit_time"},
    "timestamp_format": "raw Chrome microseconds since 1601-01-01 UTC",
    "scope": "ordinary active URLs only; no deleted-row recovery, carving or repair",
}


def _absolute(value: str, base: Path) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else base / path).resolve(strict=True)


def _source_trace(provenance_path: Path, entry: dict, temporary: Path) -> tuple[dict, list[Path]]:
    supplied = json.loads(provenance_path.read_text(encoding="utf-8-sig"))
    if not isinstance(supplied, dict):
        raise ValueError("provenance must be a JSON object")
    identifier = supplied.get("data_source_obj_id")
    if type(identifier) is not int or identifier <= 0:
        raise ValueError("provenance.data_source_obj_id must be a positive integer")
    image = _absolute(supplied["image_path"], provenance_path.parent)
    native_db = _absolute(supplied["autopsy_db"], provenance_path.parent)
    original = Path(entry["image"]).resolve(strict=True)
    image_hash = sha256(image)
    if image_hash != entry["image_sha256"] or sha256(original) != image_hash:
        raise ValueError("native image source is not byte-identical to the prepared evidence package")
    # Back up the native case database through a read-only connection, including
    # its current committed WAL state. The source project DB may remain open.
    snapshot = temporary / "autopsy-source-snapshot.db"
    with closing(sqlite3.connect(native_db.as_uri() + "?mode=ro", uri=True, timeout=10)) as source:
        with closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        names = [row[0] for row in db.execute("SELECT name FROM tsk_image_names WHERE obj_id=?", (identifier,))]
        if len(names) != 1 or Path(names[0]).resolve() != image:
            raise ValueError("native Autopsy data-source object does not identify the supplied exact image path")
        rows = db.execute(
            "SELECT obj_id,name,parent_path FROM tsk_files WHERE data_source_obj_id=? AND lower(name)='history.sqlite'",
            (identifier,),
        ).fetchall()
    if len(rows) != 1:
        raise ValueError("native source must contain exactly one history.sqlite file for this bounded viewer task")
    file_obj_id = supplied.get("file_obj_id")
    if file_obj_id is not None and (type(file_obj_id) is not int or file_obj_id != rows[0][0]):
        raise ValueError("native history.sqlite object does not match the supplied file_obj_id")
    trace = {
        "case_id": entry["case_id"], "original_prepared_image": str(original),
        "observed_native_image_path": str(image), "image_sha256": image_hash,
        "native_case_database": str(native_db), "data_source_obj_id": identifier,
        "native_image_names": names,
        "native_history_file": {"obj_id": rows[0][0], "name": rows[0][1], "parent_path": rows[0][2]},
        "native_database_snapshot_sha256": sha256(snapshot),
        "snapshot_method": "SQLite backup API from read-only native case connection",
        "qualification": "The native case registers this byte-identical image and file; GUI examination/export is the caller's separately supplied observation.",
    }
    trace_path = temporary / "verified-autopsy-source.json"
    write_json(trace_path, trace)
    return trace, [provenance_path, snapshot, trace_path]


def record_autopsy(
    root: Path, case_id: str, *, provenance: Path, observed_gui: bool,
    csv_path: Path | None = None, failed: bool = False, error: str | None = None,
    support: list[Path] | None = None, performed_at: str | None = None,
    run_id: str = "RUN-AUTOPSY-001", observation: str = "", partial: bool = False,
    normalization: str | None = None,
) -> Path:
    if observed_gui is not True:
        raise ValueError("explicitly confirm an actual native GUI observation with --observed-gui")
    if failed == (csv_path is not None):
        raise ValueError("choose either an observed CSV export or a failed viewer attempt")
    if failed and partial:
        raise ValueError("failed and partial are mutually exclusive")
    if (failed or partial) and not (error and error.strip()):
        raise ValueError("failed/partial observations require the actual error or limitation")
    if failed and normalization:
        raise ValueError("a failed viewer attempt has no export to normalize")
    root = root.resolve(strict=True)
    preparation_path = root / "results" / STUDY_ID / "preparation.json"
    preparation = json.loads(preparation_path.read_text(encoding="utf-8"))
    matches = [item for item in preparation["cases"] if item["case_id"] == case_id]
    if len(matches) != 1:
        raise ValueError("case_id must identify exactly one prepared study case")
    entry = matches[0]
    case = Path(entry["case_directory"]).resolve(strict=True)
    manifest = validate_case(case)
    experiment = case.parent.parent
    experiment_manifest = validate_experiment(experiment)
    if (manifest.case_id != case_id or experiment_manifest.experiment_id != entry["experiment_id"]
            or sha256(case / "manifest.json") != entry["manifest_sha256"]
            or (case / manifest.evidence.primary).resolve() != Path(entry["image"]).resolve()):
        raise ValueError("prepared case/source linkage changed")
    provenance = provenance.resolve(strict=True)
    csv_path = csv_path.resolve(strict=True) if csv_path else None
    raw_hash = sha256(csv_path) if csv_path else None
    output = root / "results" / entry["experiment_id"] / "runs"
    if (output / run_id).exists():
        raise ValueError("run already exists; choose a new run ID for another actual attempt")
    evaluator = (PluginSelection(name="sqlite-wal-urls-csv")
                 if manifest.plugins.generator.name == "sqlite-chrome-wal"
                 else PluginSelection(name="generic-csv", options=EVALUATOR_OPTIONS))
    with tempfile.TemporaryDirectory(prefix="synthdfbench-autopsy-observation-") as temporary_name:
        temporary = Path(temporary_name)
        trace, attachments = _source_trace(provenance, entry, temporary)
        attachments += [path.resolve(strict=True) for path in support or []]
        evaluation, evaluation_error, applied_normalization = None, None, None
        evaluated_path = csv_path
        if csv_path is not None and normalization:
            try:
                derivative = normalize_export(normalization, csv_path.read_bytes())
                evaluated_path = temporary / f"{csv_path.stem}.normalized.csv"
                evaluated_path.write_bytes(derivative.derived)
                applied_normalization = normalization
            except (SynthDFBenchError, ValueError) as exc:
                evaluation_error = f"Requested normalization is inapplicable: {exc}"
        if evaluated_path is not None and evaluation_error is None:
            try:
                evaluation = evaluate_case(case, evaluated_path, evaluator=evaluator, output=temporary / "evaluation.json")
            except (SynthDFBenchError, ValueError, RuntimeError) as exc:
                evaluation_error = str(exc)
        notes = (
            "Caller explicitly supplied an actual native Autopsy GUI observation. "
            + (observation.strip() + " " if observation.strip() else "")
            + "Native case database/source trace is archived; the source image is byte-identical to the prepared evidence. "
            "This is an ordinary active urls-table viewer/export task. Execution status is separate from CSV conformance and accuracy. "
            "Actual execution duration was not measured. "
            + ("Actual performed-at timestamp was not supplied. " if performed_at is None else "")
            + (f"Evaluation unavailable; preserved observed export remains unscored: {evaluation_error}" if evaluation_error else "")
        )
        observed = RunObservation.model_validate({
            "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "settings": SETTINGS},
            "status": "failed" if failed else "partial" if partial else "success",
            "error": error, "performed_at": performed_at, "notes": notes,
        })
        observation_path = temporary / "supplied-gui-observation.json"
        write_json(observation_path, {
            "observation": observed.model_dump(mode="json"), "case_id": case_id,
            "preparation_sha256": sha256(preparation_path), "raw_csv_sha256": raw_hash,
            "evaluation_error": evaluation_error, "requested_normalization": normalization,
            "applied_normalization": applied_normalization, "verified_source": trace,
        })
        attachments += [observation_path, Path(__file__).resolve()]
        if sha256(Path(trace["observed_native_image_path"])) != entry["image_sha256"]:
            raise ValueError("native source image changed while preparing the observation")
        if csv_path is not None and sha256(csv_path) != raw_hash:
            raise ValueError("native CSV changed while evaluating it")
        # Core recording replays and qualifies a supported explicit derivation.
        # A malformed unsupported raw CSV is kept as an unscored observed export.
        saved = record_tool_run(
            case, observed, results_path=csv_path,
            evaluation_path=evaluation if applied_normalization is None else None,
            evaluate=evaluation is not None and applied_normalization is not None,
            evaluator=evaluator if evaluation is not None and applied_normalization is not None else None,
            normalization=applied_normalization, input_kind="evidence", attachments=attachments,
            output_dir=output, run_id=run_id, experiment_dir=experiment,
        )
    validate_tool_run(saved, case_dir=case, experiment_dir=experiment)
    return saved


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--provenance", type=Path, required=True, help="JSON: autopsy_db, data_source_obj_id, image_path; optional file_obj_id")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--csv", dest="csv_path", type=Path)
    mode.add_argument("--failed", action="store_true")
    parser.add_argument("--error", help="Actual viewer/export error or partial limitation")
    parser.add_argument("--partial", action="store_true", help="Caller observed a partial export; requires --error")
    parser.add_argument("--support", type=Path, action="append", default=[])
    parser.add_argument("--performed-at", help="Actual known timestamp with timezone; omitted stays unknown")
    parser.add_argument("--run-id", default="RUN-AUTOPSY-001")
    parser.add_argument("--observed-gui", action="store_true", required=True, help="Explicitly confirm the supplied observation occurred in native Autopsy")
    parser.add_argument("--observation", default="", help="Caller-supplied description of what was actually observed")
    parser.add_argument("--normalize-export", dest="normalization", choices=[AUTOPSY_SQLITE_TITLE_QUOTES],
                        help="Explicit existing narrow derivation; inapplicable exports stay raw and unscored")
    args = parser.parse_args(argv)
    try:
        print(record_autopsy(**vars(args)))
    except (OSError, ValueError, KeyError, SynthDFBenchError, sqlite3.DatabaseError) as exc:
        parser.exit(1, f"Autopsy observation not recorded: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
