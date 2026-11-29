"""Derived, read-only SQLite indexes of validated portable experiment records.

The catalog is an immutable metadata snapshot, never the authority for evidence,
tool execution or scores. Build a new snapshot after changing source records.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .errors import SynthDFBenchError
from .experiments import validate_experiment
from .models import Manifest
from .report_models import ExperimentReport
from .reports import collect_experiment_report
from .storage import read_model, safe_file, sha256, staged_directory, write_json

APPLICATION_ID = 0x53444643
TABLES = ("experiments", "cases", "runs", "reports")


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _plain(path: Path) -> Path:
    absolute = Path(path).absolute()
    for component in (absolute, *absolute.parents):
        try:
            details = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or (
            getattr(details, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise SynthDFBenchError(f"catalog paths must not traverse symlinks or junctions: {component}")
    return absolute.resolve()


def _catalog_results_root(path: Path | None) -> Path:
    root = _plain(Path("results") if path is None else path)
    if not root.exists() and path is None:
        return root
    if not root.is_dir():
        raise ValueError(f"catalog results root must be an existing directory: {root}")

    return root


def _check_results_layout(root: Path, experiment_ids: set[str], experiment_dirs: set[Path]) -> None:
    if not root.is_dir():
        return  # The omitted default may be absent.
    error = f"catalog results root is at the wrong level: {root}"
    expected = "expected <results-root>/<experiment-ID>/{runs,reports}"
    folders = ("runs", "reports")
    selected = [root / identifier for identifier in experiment_ids]
    if any((path / folder).is_dir() for path in selected for folder in folders):
        return

    nested = root / "results"
    if any((nested / identifier / folder).is_dir() for identifier in experiment_ids for folder in folders):
        raise ValueError(f'{error}; use --results-root "{nested}". {expected}')

    if any(path.is_dir() and not (path / "experiment.json").is_file() for path in selected):
        return
    if any(path.parent == root for path in experiment_dirs) or any(
        (path / "experiment.json").is_file() for path in selected
    ):
        raise ValueError(f"{error}; choose the results parent directory instead of the experiment inputs. {expected}")

    records = ("run.json", "report.json")
    if root.name in folders and root.parent.name.startswith("EXP-"):
        raise ValueError(f"{error}; {expected}")
    misplaced_records = any((root / name).exists() for name in (*folders, *records))
    for child in root.iterdir():
        if child.name.startswith("EXP-") and child.is_dir():
            return  # A shared results parent can contain other experiments.
        if child.name.startswith(("RUN-", "REPORT-")) and any((child / name).is_file() for name in records):
            misplaced_records = True
    if root.name in experiment_ids or misplaced_records:
        raise ValueError(f"{error}; {expected}")


def _collect(experiment_dirs, results_root):
    data = {name: [] for name in TABLES}
    missing_results: list[str] = []
    data["source_coverage"] = {"results_root": str(results_root),
                               "experiments_without_results_directory": missing_results}
    seen = set()
    experiments = [(root, validate_experiment(root))
                   for root in sorted(_plain(path) for path in experiment_dirs)]
    _check_results_layout(
        results_root, {experiment.experiment_id for _, experiment in experiments},
        {root for root, _ in experiments},
    )
    for root, experiment in experiments:
        identifier = experiment.experiment_id
        if identifier in seen:
            raise ValueError("duplicate experiment IDs would duplicate catalog records")
        seen.add(identifier)
        experiment_hash = sha256(safe_file(root, "experiment.json"))
        data["experiments"].append({"experiment_id": identifier, "seed": experiment.baseline_config.seed,
            "mode": experiment.mode, "generator": experiment.plugins.generator.name,
            "mutator": experiment.plugins.mutator.name, "directory": str(root), "sha256": experiment_hash,
            "document_json": _json(experiment.model_dump(mode="json"))})
        for entry in experiment.cases:
            manifest_path = safe_file(root, f"{entry.case_path}/manifest.json")
            manifest = read_model(manifest_path, Manifest)
            data["cases"].append({"experiment_id": identifier, "case_id": entry.case_id,
                "role": entry.role, "severity": entry.severity, "directory": str(manifest_path.parent),
                "sha256": entry.manifest_sha256, "document_json": _json(manifest.model_dump(mode="json"))})
        result = _plain(results_root / identifier)
        if not result.is_dir():
            if result.exists():
                raise ValueError(f"catalog experiment results must be a directory: {result}")
            missing_results.append(identifier)
            continue
        runs = _plain(result / "runs")
        if runs.exists():
            if not runs.is_dir():
                raise ValueError("catalog run source must be a directory")
            try:
                report = collect_experiment_report(root, runs_dir=runs, report_id="REPORT-CATALOG-SNAPSHOT")
            except SynthDFBenchError as error:
                if not str(error).startswith("no matching recorded runs for the selected cases and tool"):
                    raise
            else:
                for row in report.rows:
                    if row.run is None:
                        continue
                    run = row.run
                    metrics = row.evaluation.metrics if row.evaluation else None
                    data["runs"].append({"experiment_id": identifier, "run_id": run.run_id,
                        "case_id": row.case_id, "tool": run.tool.name, "tool_version": run.tool.version,
                        "status": run.status, "input_kind": run.input_kind,
                        "original_input_kind": (row.attribution_corrections[0].correction.before.input_kind
                                                if row.attribution_corrections else run.input_kind),
                        "correction_count": len(row.attribution_corrections),
                        "tp": metrics.true_positives if metrics else None,
                        "fp": metrics.false_positives if metrics else None,
                        "fn": metrics.false_negatives if metrics else None,
                        "precision": metrics.precision if metrics else None,
                        "recall": metrics.recall if metrics else None, "f1": metrics.f1 if metrics else None,
                        "directory": row.run_directory, "sha256": row.run_sha256,
                        "document_json": _json(row.model_dump(mode="json"))})
        reports = _plain(result / "reports")
        if reports.exists():
            if not reports.is_dir():
                raise ValueError("catalog report source must be a directory")
            for folder in sorted(reports.iterdir()):
                if folder.name.startswith("."):
                    continue
                folder = _plain(folder)
                if not folder.is_dir():
                    continue
                names = ("report.csv", "report.json", "report.md")
                expected = "".join(f"{sha256(safe_file(folder, name))}  {name}\n" for name in names)
                if safe_file(folder, "checksums.sha256").read_text(encoding="utf-8") != expected:
                    raise SynthDFBenchError("catalog source report checksum mismatch")
                saved = read_model(safe_file(folder, "report.json"), ExperimentReport)
                if saved.experiment.experiment_id != identifier or saved.experiment_sha256 != experiment_hash:
                    raise SynthDFBenchError("catalog source report belongs to different experiment contents")
                data["reports"].append({"experiment_id": identifier, "report_id": saved.report_id,
                    "created_at": saved.created_at.isoformat(), "tool_filter": saved.tool_filter,
                    "selected_cases": len(saved.case_filter) if saved.case_filter is not None else len(saved.experiment.cases),
                    "directory": str(folder), "sha256": sha256(folder / "report.json"),
                    "document_json": _json(saved.model_dump(mode="json"))})
    missing_results.sort()
    return data


def _create_database(path: Path, data: dict) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA application_id={APPLICATION_ID}")
        db.execute("PRAGMA user_version=1")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE experiments(experiment_id TEXT PRIMARY KEY,seed INTEGER,mode TEXT,generator TEXT,
                mutator TEXT,directory TEXT,sha256 TEXT,document_json TEXT);
            CREATE TABLE cases(experiment_id TEXT,case_id TEXT,role TEXT,severity REAL,directory TEXT,
                sha256 TEXT,document_json TEXT,PRIMARY KEY(experiment_id,case_id),
                FOREIGN KEY(experiment_id) REFERENCES experiments(experiment_id));
            CREATE TABLE runs(experiment_id TEXT,run_id TEXT,case_id TEXT,tool TEXT,tool_version TEXT,status TEXT,
                input_kind TEXT,original_input_kind TEXT,correction_count INTEGER,tp INTEGER,fp INTEGER,fn INTEGER,
                precision REAL,recall REAL,f1 REAL,directory TEXT,sha256 TEXT,document_json TEXT,
                PRIMARY KEY(experiment_id,run_id),FOREIGN KEY(experiment_id,case_id) REFERENCES cases(experiment_id,case_id));
            CREATE TABLE reports(experiment_id TEXT,report_id TEXT,created_at TEXT,tool_filter TEXT,
                selected_cases INTEGER,directory TEXT,sha256 TEXT,document_json TEXT,
                PRIMARY KEY(experiment_id,report_id),FOREIGN KEY(experiment_id) REFERENCES experiments(experiment_id));
            CREATE INDEX runs_by_tool ON runs(tool,status);
        """)
        for table in TABLES:
            for row in data[table]:
                keys = list(row)
                db.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                           [row[key] for key in keys])
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchall():
            raise SynthDFBenchError("derived catalog failed SQLite consistency checks")


def build_catalog(experiment_dirs: list[Path], *, results_root: Path | None = None, output_dir: Path) -> Path:
    if not experiment_dirs:
        raise ValueError("provide at least one experiment directory")
    roots = [_plain(path) for path in experiment_dirs]
    if len(set(roots)) != len(roots):
        raise ValueError("experiment directories must be unique")
    source_results_root, output_dir = _catalog_results_root(results_root), _plain(output_dir)
    data = _collect(roots, source_results_root)
    for item in data["experiments"]:
        if output_dir.is_relative_to(Path(item["directory"])) or output_dir.is_relative_to(source_results_root / item["experiment_id"]):
            raise ValueError("catalog output must be outside source experiments and their results")
    with staged_directory(output_dir.parent, output_dir.name, kind="catalog") as (staging, destination):
        database = staging / "catalog.sqlite"
        _create_database(database, data)
        fingerprint = hashlib.sha256(_json(data).encode("utf-8")).hexdigest()
        write_json(staging / "manifest.json", {"schema_version": "1.0", "created_at": datetime.now(timezone.utc).isoformat(),
            "counts": {name: len(data[name]) for name in TABLES}, "experiment_ids": sorted(item["experiment_id"] for item in data["experiments"]),
            "catalog_sha256": sha256(database), "source_metadata_sha256": fingerprint,
            "source_coverage": data["source_coverage"],
            "scope": "Derived metadata snapshot of validated JSON records; original evidence, exports and scores remain authoritative. No tool is executed."})
        if _collect(roots, _catalog_results_root(results_root)) != data:
            raise SynthDFBenchError("catalog sources changed before publication")
        (staging / "checksums.sha256").write_text("".join(
            f"{sha256(staging / name)}  {name}\n" for name in ("catalog.sqlite", "manifest.json")), encoding="utf-8")
    missing = data["source_coverage"]["experiments_without_results_directory"]
    if missing:
        logging.getLogger(__name__).warning(
            "Found no results directory under %s for %s. Their experiment and case metadata are included.",
            source_results_root, ", ".join(missing),
        )
    return destination


def _connect(catalog_dir: Path):
    root = _plain(catalog_dir)
    database = safe_file(root, "catalog.sqlite")
    expected = "".join(f"{sha256(safe_file(root, name))}  {name}\n" for name in ("catalog.sqlite", "manifest.json"))
    if safe_file(root, "checksums.sha256").read_text(encoding="utf-8") != expected:
        raise SynthDFBenchError("catalog snapshot checksum mismatch")
    manifest = json.loads(safe_file(root, "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("catalog_sha256") != sha256(database):
        raise SynthDFBenchError("catalog manifest disagrees with SQLite bytes")
    db = sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID or db.execute("PRAGMA user_version").fetchone()[0] != 1:
        db.close()
        raise SynthDFBenchError("unsupported catalog schema")
    return db, manifest


def list_catalog(catalog_dir: Path, *, table: str = "experiments", experiment_id: str | None = None) -> list[dict]:
    if table not in TABLES:
        raise ValueError("choose experiments, cases, runs or reports")
    order = {"experiments": "experiment_id", "cases": "experiment_id,case_id",
             "runs": "experiment_id,run_id", "reports": "experiment_id,report_id"}[table]
    database, _ = _connect(catalog_dir)
    with closing(database) as db:
        columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})") if row[1] != "document_json"]
        query = f"SELECT {','.join(columns)} FROM {table}"
        rows = db.execute(query + (" WHERE experiment_id=?" if experiment_id else "") + f" ORDER BY {order}",
                          (experiment_id,) if experiment_id else ()).fetchall()
        return [dict(row) for row in rows]


def summarize_catalog(catalog_dir: Path) -> dict:
    database, manifest = _connect(catalog_dir)
    with closing(database) as db:
        counts = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in TABLES}
        statuses = {row[0]: row[1] for row in db.execute("SELECT status,count(*) FROM runs GROUP BY status")}
        scored = db.execute("SELECT count(*) FROM runs WHERE f1 IS NOT NULL").fetchone()[0]
        corrected = db.execute("SELECT count(*) FROM runs WHERE correction_count>0").fetchone()[0]
    summary = {"counts": counts, "run_statuses": statuses, "scored_runs": scored, "corrected_attempts": corrected,
               "scope": "Validated source snapshot; rebuild into a new directory to reflect later records."}
    if "source_coverage" in manifest:
        summary["source_coverage"] = manifest["source_coverage"]
    return summary
