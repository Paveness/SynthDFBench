"""Bounded active-row extraction, separate from recording and evaluation."""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from .errors import SynthDFBenchError
from .sqlite_extraction_worker import (
    HEADERS, METHOD_ID, METHOD_NAME, METHOD_VERSION, METHODS, PROTOCOL_VERSION, QUERY,
    READ_ONLY_CONTROLS, error_details, runtime_info, utc_now, validate_row,
)
from .storage import sha256, staged_directory, write_json

_ATTEMPT_ID = re.compile(r"EXTRACT-[A-Z0-9][A-Z0-9_-]{0,39}")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_SIDECARS = ("-wal", "-shm", "-journal")
_IMPLEMENTATION_FILES = ("sqlite_extraction_runner.py", "sqlite_extraction_worker.py")


@dataclass(frozen=True)
class SQLiteExtractionResult:
    directory: Path
    status: Literal["success", "partial", "failed"]
    csv_path: Path | None
    diagnostics_path: Path
    row_count: int


def _checked_path(value: Path) -> Path:
    """Check original components before resolve can hide a link or junction."""
    path = Path(value)
    absolute = path if path.is_absolute() else Path.cwd() / path
    cursor = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        cursor = cursor / component
        try:
            details = cursor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or (
            getattr(details, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise SynthDFBenchError(f"linked/reparse path components are unsupported: {cursor}")
    return absolute.resolve()


def _sidecars(path: Path) -> dict[str, bool]:
    # lexists also catches dangling links, directories and empty sidecars.
    return {suffix: os.path.lexists(path.with_name(path.name + suffix)) for suffix in _SIDECARS}


def _snapshot(path: Path) -> dict:
    _checked_path(path)
    details = path.stat()
    if not stat.S_ISREG(details.st_mode):
        raise SynthDFBenchError(f"SQLite input must be a regular file: {path}")
    sidecars = _sidecars(path)
    if any(sidecars.values()):
        raise SynthDFBenchError(f"standalone SQLite input required; adjacent sidecar present: {path}")
    with path.open("rb") as stream:
        header = stream.read(100)
    recognized = header[:16] == b"SQLite format 3\x00"
    header_state = {
        "recognized_sqlite": recognized,
        "write_version": header[18] if recognized and len(header) > 18 else None,
        "read_version": header[19] if recognized and len(header) > 19 else None,
    }
    header_state["wal_mode"] = header_state["write_version"] == 2 or header_state["read_version"] == 2
    if header_state["wal_mode"]:
        raise SynthDFBenchError(f"WAL-mode SQLite headers are unsupported: {path}")
    return {
        "size_bytes": details.st_size,
        "sha256": sha256(path),
        "header": header_state,
        "sidecars": sidecars,
        "file_identity": {"device": details.st_dev, "inode": details.st_ino, "mtime_ns": details.st_mtime_ns},
    }


def _unchanged(before: dict, after: dict, description: str) -> None:
    if before != after:
        raise SynthDFBenchError(f"{description} changed during extraction; no trusted attempt published")


def _archive_implementation(root: Path) -> dict:
    folder = root / "implementation"
    folder.mkdir()
    files = {}
    for name in _IMPLEMENTATION_FILES:
        data = Path(__file__).with_name(name).read_bytes()
        target = folder / name
        with target.open("xb") as stream:
            stream.write(data)
        files[name] = {"path": f"implementation/{name}", "sha256": hashlib.sha256(data).hexdigest(),
                       "size_bytes": len(data)}
    # Canonical names + digests make the combined identity independent of paths/times.
    identity = json.dumps({name: entry["sha256"] for name, entry in files.items()},
                          sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"files": files, "combined_sha256": hashlib.sha256(identity).hexdigest(),
            "combined_hash_format": "sha256 of compact sorted JSON mapping basename to source sha256"}


def _read_worker_result(path: Path) -> tuple[dict | None, list[dict]]:
    if not path.exists():
        return None, [{"stage": "worker_protocol", "type": "MissingCompletion",
                       "message": "worker did not leave a result document",
                       "sqlite_errorcode": None, "sqlite_errorname": None}]
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("protocol_version") != PROTOCOL_VERSION:
            raise ValueError("unsupported worker result protocol")
        if type(value.get("completed")) is not bool or type(value.get("row_count")) is not int:
            raise ValueError("invalid worker completion/count fields")
        if value["row_count"] < 0:
            raise ValueError("negative worker row count")
        error = value.get("error")
        if error is not None and (not isinstance(error, dict) or not all(
            isinstance(error.get(key), str) for key in ("stage", "type", "message")
        )):
            raise ValueError("invalid worker error document")
        return value, []
    except (OSError, UnicodeError, ValueError) as exc:
        return None, [error_details(exc, "worker_protocol")]


def _parse_journal(root: Path, *, headers=HEADERS, filename="urls.csv") -> tuple[dict, list[dict]]:
    journal = root / "rows.jsonl"
    if not journal.exists():
        journal.touch(exist_ok=False)
    summary = {"complete_rows": 0, "malformed_frames": [], "incomplete_trailing_frame": False,
               "incomplete_trailing_bytes": 0}
    errors = []
    with journal.open("rb") as incoming, (root / filename).open("x", encoding="utf-8", newline="") as outgoing:
        writer = csv.writer(outgoing)
        writer.writerow(headers)
        for number, line in enumerate(incoming, 1):
            if not line.endswith(b"\n"):
                summary["incomplete_trailing_frame"] = True
                summary["incomplete_trailing_bytes"] = len(line)
                continue
            try:
                values = validate_row(json.loads(line.decode("utf-8")))
                writer.writerow(values)
                summary["complete_rows"] += 1
            except (UnicodeError, ValueError, TypeError, csv.Error) as exc:
                summary["malformed_frames"].append(number)
                detail = error_details(exc, "journal_protocol")
                detail["message"] = f"frame {number}: {detail['message']}"
                errors.append(detail)
    if summary["incomplete_trailing_frame"]:
        errors.append({"stage": "journal_protocol", "type": "IncompleteTrailingFrame",
                       "message": "ignored unterminated trailing journal frame",
                       "sqlite_errorcode": None, "sqlite_errorname": None})
    return summary, errors


def _provenance(before: dict, after: dict) -> dict:
    return {
        "size_bytes": before["size_bytes"],
        "size_bytes_after": after["size_bytes"],
        "sha256_before": before["sha256"], "sha256_after": after["sha256"],
        "header_before": before["header"], "header_after": after["header"],
        "sidecars_before": before["sidecars"], "sidecars_after": after["sidecars"],
        "file_identity_before": before["file_identity"], "file_identity_after": after["file_identity"],
    }


def _payload_hashes(root: Path) -> dict:
    return {path.relative_to(root).as_posix(): {"sha256": sha256(path), "size_bytes": path.stat().st_size}
            for path in sorted(root.rglob("*")) if path.is_file()}


def _extract_sqlite(
    database_path: Path, output_dir: Path, *, attempt_id: str | None = None,
    expected_sha256: str | None = None, timeout_seconds: float = 30.0, method_key: str,
) -> SQLiteExtractionResult:
    """Extract one standalone database, publishing outcomes but never scores.

    Request/safety/preservation errors raise and publish no attempt. Query and
    worker failures publish diagnostics and any complete observed rows instead.
    """
    method = METHODS[method_key]
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not (
        math.isfinite(timeout_seconds) and 0 < timeout_seconds <= 300
    ):
        raise ValueError("timeout_seconds must be finite, greater than 0 and at most 300")
    timeout_seconds = float(timeout_seconds)
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ValueError("expected_sha256 must contain exactly 64 hexadecimal characters")
        expected_sha256 = expected_sha256.lower()
    if attempt_id is None:
        attempt_id = f"EXTRACT-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8].upper()}"
    if not isinstance(attempt_id, str) or not _ATTEMPT_ID.fullmatch(attempt_id):
        raise ValueError("attempt_id must be EXTRACT- followed by 1-40 uppercase letters, digits, _ or -")
    source = _checked_path(database_path)
    output = _checked_path(output_dir)
    if output.is_relative_to(source.parent):
        raise SynthDFBenchError("store extraction output outside the database containing directory")
    if output.exists() and not output.is_dir():
        raise SynthDFBenchError("extraction output root must be a directory")
    for target in (output / ".locks", output / ".locks" / attempt_id, output / attempt_id):
        _checked_path(target)
    source_before = _snapshot(source)
    if expected_sha256 is not None and expected_sha256 != source_before["sha256"]:
        raise SynthDFBenchError("source SHA-256 does not match expected_sha256")
    attempt_started_at = utc_now()
    attempt_started = time.perf_counter()
    logger = logging.getLogger("synthdfbench.sqlite_extraction")
    with staged_directory(output, attempt_id, kind="SQLite extraction") as (root, destination):
        implementation = _archive_implementation(root)
        worker_source = (root / "implementation" / "sqlite_extraction_worker.py").resolve()
        with tempfile.TemporaryDirectory(prefix=".sqlite-work-", dir=root.parent) as temporary:
            work = Path(temporary).resolve()
            copied = work / "input.sqlite"
            shutil.copyfile(source, copied)
            copy_before = _snapshot(copied)
            if (copy_before["size_bytes"], copy_before["sha256"]) != (
                source_before["size_bytes"], source_before["sha256"]
            ):
                raise SynthDFBenchError("isolated input copy does not match the source")
            _unchanged(source_before, _snapshot(source), "source input")
            result_file = work / "worker-result.json"
            command = [sys.executable, "-I", "-B", str(worker_source), "--database", str(copied),
                       "--rows", str((root / "rows.jsonl").resolve()), "--result", str(result_file)]
            if method_key != "urls":
                command.extend(["--method", method_key])
            worker_started_at = utc_now()
            worker_started = time.perf_counter()
            exit_code = None
            timed_out = False
            interrupted = False
            errors = []
            with (root / "worker.stdout.txt").open("xb") as stdout, (root / "worker.stderr.txt").open("xb") as stderr:
                try:
                    process = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, stdout=stdout,
                                             stderr=stderr, timeout=timeout_seconds, shell=False, check=False)
                    exit_code = process.returncode
                except subprocess.TimeoutExpired as exc:
                    # subprocess.run kills and waits before raising, including on Windows.
                    timed_out = True
                    errors.append(error_details(exc, "worker_timeout"))
                except KeyboardInterrupt:
                    # subprocess.run's exception path kills/waits before returning control.
                    interrupted = True
                    errors.append({"stage": "worker_interrupted", "type": "KeyboardInterrupt",
                                   "message": "extraction interrupted; only complete journal rows are usable",
                                   "sqlite_errorcode": None, "sqlite_errorname": None})
                except OSError as exc:
                    errors.append(error_details(exc, "worker_start"))
            worker_duration = time.perf_counter() - worker_started
            worker_ended_at = utc_now()
            # Never parse or publish a result whose original or private copy changed.
            source_after = _snapshot(source)
            copy_after = _snapshot(copied)
            _unchanged(source_before, source_after, "source input")
            _unchanged(copy_before, copy_after, "isolated input copy")
            worker_result, protocol_errors = _read_worker_result(result_file)
            errors.extend(protocol_errors)
            journal, journal_errors = _parse_journal(root, headers=method["headers"], filename=method["filename"])
            errors.extend(journal_errors)
            worker_result = worker_result or {}
            if worker_result.get("error") is not None:
                errors.append(worker_result["error"])
            reported_count = worker_result.get("row_count")
            completed = worker_result.get("completed") is True
            if completed and reported_count != journal["complete_rows"]:
                errors.append({"stage": "worker_protocol", "type": "RowCountMismatch",
                               "message": "worker completion count differs from complete journal rows",
                               "sqlite_errorcode": None, "sqlite_errorname": None})
            if completed and worker_result.get("controls") != READ_ONLY_CONTROLS:
                errors.append({"stage": "worker_protocol", "type": "UnconfirmedControls",
                               "message": "worker did not confirm the fixed read-only controls",
                               "sqlite_errorcode": None, "sqlite_errorname": None})
            if exit_code != 0 and not errors:
                errors.append({"stage": "worker_exit", "type": "WorkerExit",
                               "message": f"worker exited with code {exit_code}",
                               "sqlite_errorcode": None, "sqlite_errorname": None})
            if not completed and not errors:
                errors.append({"stage": "worker_protocol", "type": "IncompleteExecution",
                               "message": "worker did not confirm cursor exhaustion",
                               "sqlite_errorcode": None, "sqlite_errorname": None})
            success = exit_code == 0 and completed and not timed_out and not interrupted and not errors
            row_count = journal["complete_rows"]
            status: Literal["success", "partial", "failed"] = (
                "success" if success else "partial" if row_count else "failed"
            )
            if status == "failed":
                (root / method["filename"]).unlink()
            runtime = worker_result.get("runtime")
            runtime_source = "worker" if isinstance(runtime, dict) else "parent_same_interpreter"
            if runtime_source != "worker":
                runtime = runtime_info()
            settings = {
                "method_id": method["id"], "query": method["query"], "headers": list(method["headers"]), "runtime": runtime,
                "read_only_controls": dict(READ_ONLY_CONTROLS), "timeout_seconds": timeout_seconds,
                "serialization": {"csv_encoding": "utf-8", "csv_dialect": "excel", "csv_newline": "CRLF",
                                  "null": "empty field", "unsupported_blob_or_nonfinite": "error",
                                  "journal_encoding": "utf-8", "journal_framing": "one JSON array per LF line",
                                  "protocol_version": PROTOCOL_VERSION},
                "implementation": {"combined_sha256": implementation["combined_sha256"],
                                   "files": {name: entry["sha256"] for name, entry in implementation["files"].items()}},
            }
            diagnostics = {
                "schema_version": "1.0", "method": {"id": method["id"], "version": method["version"]},
                "attempt_id": attempt_id, "status": status, "row_count": row_count,
                "input": {"path": str(source), "expected_sha256": expected_sha256,
                          **_provenance(source_before, source_after)},
                "isolated_copy": _provenance(copy_before, copy_after),
                "tool": {"name": method["name"], "version": method["version"], "settings": settings},
                "implementation": implementation,
                "worker": {"exit_code": exit_code, "timed_out": timed_out, "interrupted": interrupted,
                           "completed": completed, "reported_row_count": reported_count,
                           "runtime_source": runtime_source, "reported": worker_result,
                           "invocation": {"python_flags": ["-I", "-B"], "shell": False,
                                          "archived_source": "implementation/sqlite_extraction_worker.py",
                                          "working_directory": "private evidence-copy directory"}},
                "journal": journal,
                "timing": {"attempt_started_at": attempt_started_at, "attempt_ended_at": utc_now(),
                           "attempt_duration_seconds": time.perf_counter() - attempt_started,
                           "worker_started_at": worker_started_at, "worker_ended_at": worker_ended_at,
                           "worker_duration_seconds": worker_duration,
                           "scope": "through extraction and preservation checks; publication excluded"},
                "errors": errors, "outputs": _payload_hashes(root),
                "qualifications": [
                    f"Active ordinary {method['table']}-table query only; no deleted-row recovery, carving or repair.",
                    "Ground truth and expected records are not provided to the extraction service or worker.",
                    "Complete rows are preserved without truth-based filtering or deduplication.",
                    "Execution status is separate from accuracy; this attempt is neither a ToolRun nor a score.",
                    "Process isolation bounds execution; it is not an OS hostile-code security guarantee.",
                    "Hashes detect changes against this inventory; they are not authenticated signatures.",
                ],
            }
        write_json(root / "execution.json", diagnostics)
        hashes = _payload_hashes(root)
        with (root / "checksums.sha256").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write("".join(f"{entry['sha256']}  {name}\n" for name, entry in sorted(hashes.items())))
    logger.log(logging.INFO if status == "success" else logging.WARNING,
               "SQLite extraction %s: %s complete rows; %s", status, row_count, destination)
    for error in errors:
        logger.warning("%s: %s", error["stage"], error["message"])
    return SQLiteExtractionResult(directory=destination, status=status,
                                  csv_path=destination / method["filename"] if status != "failed" else None,
                                  diagnostics_path=destination / "execution.json", row_count=row_count)


def extract_sqlite_urls(
    database_path: Path, output_dir: Path, *, attempt_id: str | None = None,
    expected_sha256: str | None = None, timeout_seconds: float = 30.0,
) -> SQLiteExtractionResult:
    """Extract the fixed active-URLs query using the bounded worker."""
    return _extract_sqlite(database_path, output_dir, attempt_id=attempt_id,
                           expected_sha256=expected_sha256, timeout_seconds=timeout_seconds, method_key="urls")


def extract_sqlite_visits(
    database_path: Path, output_dir: Path, *, attempt_id: str | None = None,
    expected_sha256: str | None = None, timeout_seconds: float = 30.0,
) -> SQLiteExtractionResult:
    """Extract the fixed active-visits query using the same bounded worker."""
    return _extract_sqlite(database_path, output_dir, attempt_id=attempt_id,
                           expected_sha256=expected_sha256, timeout_seconds=timeout_seconds, method_key="visits")
