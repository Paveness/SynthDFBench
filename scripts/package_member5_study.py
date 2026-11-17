"""Create a verified backup of source, selected study data and closed Autopsy cases.

The archive is a source/data snapshot. Python environments and downloaded tools
are represented by version inventories rather than copied runtime directories.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import sqlite3
import stat
import subprocess
import sys
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from synthdfbench import __version__
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import validate_experiment
from synthdfbench.reports import collect_experiment_report
from synthdfbench.storage import sha256, staged_directory, write_json

EXCLUDED_SOURCE_PARTS = {
    ".git", ".venv", ".runtime", ".tools", ".pytest_cache", "__pycache__", "node_modules",
    "tmp", "build", "dist", "backups",
}


def _plain_path(value):
    path = Path(value).absolute()
    for item in (path, *path.parents):
        try:
            details = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or (
            getattr(details, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise ValueError(f"backup source must not traverse links or junctions: {item}")
    return path.resolve()


def _walk_files(root):
    root = _plain_path(root)
    if not root.is_dir():
        raise ValueError(f"backup source directory is missing: {root}")
    files = []
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(name for name in names if name not in {".locks", "__pycache__", ".pytest_cache"}
                          and not name.startswith(".stage-"))
        for name in names:
            _plain_path(Path(directory) / name)
        for name in sorted(filenames):
            path = _plain_path(Path(directory) / name)
            if not path.is_file():
                raise ValueError(f"backup source is not a regular file: {path}")
            files.append(path)
    return sorted(files)


def _git(root, *arguments, required=True):
    result = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, timeout=60, check=False)
    if required and result.returncode:
        raise ValueError("Git source inventory failed: " + result.stderr.decode("utf-8", errors="replace"))
    return result.stdout if result.returncode == 0 else b""


def _source_files(root):
    names = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").decode("utf-8").split("\0")
    files = []
    for name in names:
        if not name:
            continue
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Git returned an unsafe source path")
        if any(part in EXCLUDED_SOURCE_PARTS or part.endswith(".egg-info") or part.startswith(".venv-")
               for part in relative.parts):
            continue
        if relative.name.startswith(".env") and relative.name not in {".env.example", ".env.sample"}:
            continue
        path = _plain_path(root / relative)
        if path.is_file():
            files.append(path)
    return sorted(set(files))


def _json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _zip_entry(name):
    if name.startswith("/") or any(part in {"", ".", ".."} for part in name.split("/")) or "\\" in name:
        raise ValueError(f"unsafe archive member: {name}")
    entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    entry.create_system = 3
    entry.external_attr = 0o100644 << 16
    entry.compress_type = zipfile.ZIP_DEFLATED
    return entry


def package_study(
    experiment_dirs, *, repo_root, study_dir, output_dir, results_root=None,
    autopsy_case_dirs=None, include_files=None,
):
    repo_root, study_dir = _plain_path(repo_root), _plain_path(study_dir)
    output_dir = _plain_path(output_dir)
    if output_dir.is_relative_to(repo_root):
        raise ValueError("put the backup output outside the repository to avoid recursive inclusion")
    if not experiment_dirs:
        raise ValueError("provide at least one experiment directory")
    experiments = [_plain_path(path) for path in experiment_dirs]
    if len(set(experiments)) != len(experiments):
        raise ValueError("experiment directories must be unique")
    results_root = _plain_path(results_root or repo_root / "results")
    autopsy_roots = [_plain_path(path) for path in autopsy_case_dirs or []]
    if len({path.name.casefold() for path in autopsy_roots}) != len(autopsy_roots):
        raise ValueError("Autopsy case directory names must be unique ignoring case")
    references = [_plain_path(path) for path in include_files or []]
    if any(not path.is_file() for path in references):
        raise ValueError("each included reference must be an existing regular file")
    trees = [(study_dir, "SynthDFBench/results/" + study_dir.name, "study")]
    validated = []
    seen_ids = set()
    for directory in experiments:
        manifest = validate_experiment(directory)
        identifier = manifest.experiment_id
        if identifier in seen_ids:
            raise ValueError("duplicate experiment IDs would duplicate the study data")
        seen_ids.add(identifier)
        trees.append((directory, f"SynthDFBench/experiments/{identifier}", "experiment"))
        result_dir = results_root / identifier
        observation_count = None
        if result_dir.exists():
            trees.append((result_dir, f"SynthDFBench/results/{identifier}", "results"))
            runs = result_dir / "runs"
            if runs.exists():
                try:
                    report = collect_experiment_report(directory, runs_dir=runs, report_id="REPORT-BACKUP-VALIDATION")
                    observation_count = sum(row.run is not None for row in report.rows)
                except SynthDFBenchError as error:
                    if not str(error).startswith("no matching recorded runs for the selected cases and tool"):
                        raise
                    observation_count = 0
        validated.append({"experiment_id": identifier, "directory": str(directory),
                          "manifest_sha256": sha256(directory / "experiment.json"),
                          "case_count": len(manifest.cases), "validated_recorded_attempts": observation_count})
    for directory in autopsy_roots:
        trees.append((directory, "Autopsy-cases/" + directory.name, "autopsy_case"))
    for directory, _, _ in trees:
        if output_dir.is_relative_to(directory):
            raise ValueError("backup output must be outside every included source tree")

    source_files = _source_files(repo_root)
    entries = [(path, "SynthDFBench/" + path.relative_to(repo_root).as_posix(), "source") for path in source_files]
    tree_inventories = []
    for directory, prefix, category in trees:
        files = _walk_files(directory)
        tree_inventories.append((directory, files))
        entries.extend((path, prefix + "/" + path.relative_to(directory).as_posix(), category) for path in files)
    for path in references:
        entries.append((path, "References/" + path.name, "reference"))
    names = [name.casefold() for _, name, _ in entries]
    if len(names) != len(set(names)):
        raise ValueError("backup sources overlap or archive filenames collide ignoring case")
    entries.sort(key=lambda item: item[1])
    environment = {
        "framework_version": __version__, "python": sys.version, "python_executable": sys.executable,
        "sqlite": sqlite3.sqlite_version, "platform": platform.platform(),
        "installed_distributions": sorted(
            [{"name": item.metadata.get("Name", "unknown"), "version": item.version}
             for item in importlib.metadata.distributions()], key=lambda item: item["name"].casefold()),
        "git_commit": _git(repo_root, "rev-parse", "HEAD", required=False).decode("utf-8").strip() or None,
        "git_branch": _git(repo_root, "branch", "--show-current", required=False).decode("utf-8").strip() or None,
        "git_status_porcelain": _git(repo_root, "status", "--porcelain=v1").decode("utf-8"),
    }
    instructions = (
        "SynthDFBench Member 5 study backup\n\n"
        "Verify the external checksums.sha256 before extracting. The ZIP was independently\n"
        "reread and every member SHA-256 verified after creation. backup/inventory.json\n"
        "records exact source paths, sizes, timestamps and hashes. Source timestamps in\n"
        "the inventory are informational; ZIP member timestamps are fixed.\n\n"
        "SynthDFBench/ contains the source snapshot and selected experiment/results data.\n"
        "Create a fresh Python environment from pyproject.toml/constraints.txt; consult\n"
        "backup/environment.json for the exact installed versions used here. Downloaded\n"
        "tools and virtual environments are excluded. The .git history is excluded; the\n"
        "recorded commit and source.diff describe the working source provenance.\n\n"
        "Autopsy-cases/, when present, preserves the explicitly supplied closed case trees.\n"
        "Autopsy case/data-source metadata may contain original absolute paths. Restore\n"
        "those paths or relink the preserved images in Autopsy before further analysis.\n"
        "Do not interpret this backup as proof of tool execution or study completeness;\n"
        "the saved run records, raw exports, coverage and limitations define the evidence.\n"
    ).encode("utf-8")
    generated = {
        "backup/README.txt": instructions,
        "backup/environment.json": _json_bytes(environment),
        "backup/source.diff": _git(repo_root, "diff", "--binary", "HEAD", required=False),
    }
    with staged_directory(output_dir.parent, output_dir.name, kind="study backup") as (staging, destination):
        archive = staging / "SynthDFBench-member5-study.zip"
        inventory, payload_hashes = [], {}
        with zipfile.ZipFile(archive, mode="x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as package:
            for path, name, category in entries:
                before = path.stat()
                digest = hashlib.sha256()
                size = 0
                with path.open("rb") as incoming, package.open(_zip_entry(name), "w", force_zip64=True) as outgoing:
                    while block := incoming.read(1024 * 1024):
                        outgoing.write(block)
                        digest.update(block)
                        size += len(block)
                after = path.stat()
                if size != before.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError(f"source changed during backup; close the application and retry: {path}")
                value = digest.hexdigest()
                inventory.append({"archive_path": name, "source_path": str(path), "category": category,
                                  "size_bytes": size, "mtime_ns": before.st_mtime_ns, "sha256": value})
                payload_hashes[name] = value
            for name, data in generated.items():
                package.writestr(_zip_entry(name), data)
                payload_hashes[name] = hashlib.sha256(data).hexdigest()
            snapshot = {"schema_version": "1.0", "created_at_utc": datetime.now(timezone.utc).isoformat(),
                        "experiments": validated, "autopsy_case_directories": [str(path) for path in autopsy_roots],
                        "files": inventory,
                        "qualification": "Closed, stable Autopsy cases are required for a consistent case database backup; file hashing alone does not establish an application-level live snapshot."}
            snapshot_data = _json_bytes(snapshot)
            package.writestr(_zip_entry("backup/inventory.json"), snapshot_data)
            payload_hashes["backup/inventory.json"] = hashlib.sha256(snapshot_data).hexdigest()
            checksum_data = "".join(f"{digest}  {name}\n" for name, digest in sorted(payload_hashes.items())).encode("utf-8")
            package.writestr(_zip_entry("backup/checksums.sha256"), checksum_data)
            payload_hashes["backup/checksums.sha256"] = hashlib.sha256(checksum_data).hexdigest()
        # Verify preserved bytes from the compressed archive, without extracting.
        with zipfile.ZipFile(archive, "r") as package:
            if set(package.namelist()) != set(payload_hashes):
                raise ValueError("archive member inventory differs from the planned payloads")
            for name, wanted in payload_hashes.items():
                with package.open(name) as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != wanted:
                        raise ValueError(f"archive verification failed: {name}")
        # Recheck all source bytes and tree membership; a live changing case or
        # newly published result must not produce a silently incomplete backup.
        for item in inventory:
            path = Path(item["source_path"])
            if sha256(path) != item["sha256"] or path.stat().st_mtime_ns != item["mtime_ns"]:
                raise ValueError(f"source changed before backup completed: {path}")
        if _source_files(repo_root) != source_files or any(_walk_files(root) != files for root, files in tree_inventories):
            raise ValueError("source file membership changed during backup; retry after writes finish")
        for directory in experiments:
            validate_experiment(directory)
        (staging / "inventory.json").write_bytes(snapshot_data)
        manifest = {
            "schema_version": "1.0", "status": "verified", "archive": archive.name,
            "archive_sha256": sha256(archive), "archive_size_bytes": archive.stat().st_size,
            "source_file_count": len(inventory), "uncompressed_source_bytes": sum(item["size_bytes"] for item in inventory),
            "source_category_counts": dict(sorted(Counter(item["category"] for item in inventory).items())),
            "git_commit": environment["git_commit"], "experiments": validated,
            "autopsy_case_directories": [str(path) for path in autopsy_roots],
            "scope": "Source, selected saved evidence/results, environment metadata and explicitly included closed Autopsy cases; completeness of tool testing is defined by run records and coverage reports.",
        }
        write_json(staging / "manifest.json", manifest)
        (staging / "checksums.sha256").write_text("".join(
            f"{sha256(path)}  {path.name}\n" for path in (archive, staging / "inventory.json", staging / "manifest.json")
        ), encoding="utf-8", newline="\n")
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiments", nargs="+", type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--study-dir", type=Path, required=True)
    parser.add_argument("--results-root", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory outside the repository and source trees")
    parser.add_argument("--autopsy-case-dir", type=Path, action="append", dest="autopsy_case_dirs",
                        help="complete closed Autopsy case directory; repeat for multiple cases")
    parser.add_argument("--include-file", type=Path, action="append", dest="include_files")
    arguments = parser.parse_args()
    try:
        print(package_study(arguments.experiments, repo_root=arguments.repo_root, study_dir=arguments.study_dir,
                            results_root=arguments.results_root, output_dir=arguments.output_dir,
                            autopsy_case_dirs=arguments.autopsy_case_dirs, include_files=arguments.include_files))
    except (OSError, ValueError, SynthDFBenchError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print(f"backup failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
