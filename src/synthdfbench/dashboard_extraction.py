"""Case-bound GUI adapter for the bounded active-URLs and active-visits extractors.

Execution publishes an extraction attempt only. Recording preparation returns
verified browser uploads; the ordinary recording service still requires Save.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import logging
import math
import re
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import Field, ValidationError, field_validator

from .dashboard_creation import validation_message
from .dashboard_data import DashboardStore, child_directory
from .dashboard_recording import BrowserFile, MAX_UPLOAD_BYTES
from .errors import SynthDFBenchError
from .experiments import validate_experiment
from .models import CaseID, Contract, Manifest, relative_path
from .sqlite_extraction_runner import extract_sqlite_urls, extract_sqlite_visits
from .sqlite_extraction_worker import (
    METHODS, READ_ONLY_CONTROLS, validate_row,
)
from .storage import read_model, safe_file, sha256
from .tool_run_models import RunObservation

# Explicit mapping for the saved sqlite-chrome-history/chrome-history boundary.
# Keep equal to examples/chrome-extraction-options.json; never load a workspace
# example at runtime. typed_count and hidden stay in the original, unscored CSV.
CHROME_EVALUATOR_OPTIONS = {
    "column_map": {"record_id": "id", "url": "url", "title": "title",
                   "visit_count": "visit_count", "timestamp": "last_visit_time"},
    "match_fields": ["record_id"],
    "compare_fields": ["url", "title", "visit_count", "timestamp"],
    "timestamp_fields": {"timestamp": {"truth_format": "iso8601", "result_format": "chrome_us",
                                       "naive_timezone": "UTC"}},
    "field_types": {"visit_count": "integer"}, "duplicate_policy": "count-fp",
}
PROVENANCE_FILES = (
    "execution.json", "rows.jsonl", "worker.stdout.txt", "worker.stderr.txt",
    "implementation/sqlite_extraction_runner.py", "implementation/sqlite_extraction_worker.py",
    "checksums.sha256",
)
SCOPE = "Active ordinary urls-table query only; no deleted-row recovery, carving or repair."
_SUPPORTED_PROFILES = {
    ("sqlite-chrome-history", "chrome-history"): "urls",
    ("sqlite-chrome-visits", "chrome-visits-v1"): "visits",
}


def _method(key: str) -> dict:
    definition = METHODS[key]
    return {"key": key, **{name: definition[name] for name in
            ("id", "name", "version", "table", "query", "filename")},
            "headers": list(definition["headers"]),
            "scope": f"Active ordinary {definition['table']}-table query only; no deleted-row recovery, carving or repair."}


class ExtractionConflict(SynthDFBenchError):
    """An active extraction or changed retry prevents another submission."""


class ExtractionRequest(Contract):
    request_id: UUID
    experiment_key: Annotated[str, Field(min_length=1, max_length=100)]
    case_id: CaseID
    timeout_seconds: float = 30.0

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def bounded_timeout(cls, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (
            math.isfinite(value) and 0 < value <= 300
        ):
            raise ValueError("timeout_seconds must be finite, greater than 0 and at most 300")
        return float(value)


class _AttemptSelection(Contract):
    request_id: UUID


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _identity(value: dict) -> str:
    return _digest(json.dumps(value, sort_keys=True, separators=(",", ":"),
                              allow_nan=False).encode("utf-8"))


def _unlinked(path: Path) -> Path:
    """Check before resolving so Windows junctions and dangling links stay visible."""
    absolute = path.absolute()
    for item in reversed((absolute, *absolute.parents)):
        try:
            details = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or (
            getattr(details, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise ValueError(f"Extraction paths must not contain links or reparse points: {item}")
    return absolute.resolve()


def _json(data: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Extraction diagnostics contain duplicate JSON fields.")
            result[key] = value
        return result
    value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("Extraction diagnostics must be an object.")
    return value


class ExtractionJobs:
    def __init__(self, store: DashboardStore, *, extractor=None):
        self.store = store
        # The optional override is retained for isolated integration testing.
        self.extract = extractor
        self._lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synthdfbench-extract")
        self._jobs: dict[str, dict] = {}
        self._requests: dict[str, ExtractionRequest] = {}
        self._completed: dict[str, dict] = {}
        self._latest: str | None = None

    def _selection(self, key: str, case_id: str, *, require_eligible=True) -> dict:
        root = child_directory(_unlinked(self.store.experiments_dir), key)
        _unlinked(root)
        experiment = validate_experiment(root)
        case = next((item for item in experiment.cases if item.case_id == case_id), None)
        if case is None:
            raise ValueError("Choose a case belonging to the selected experiment.")
        manifest_path = _unlinked(safe_file(root, f"{case.case_path}/manifest.json"))
        manifest = read_model(manifest_path, Manifest)
        source = _unlinked(safe_file(manifest_path.parent, manifest.mutated.primary))
        if source != _unlinked(safe_file(root, case.artifact_path)):
            raise ValueError("The selected input differs from the case's mutated primary artifact.")
        truth = _json(safe_file(manifest_path.parent, "ground_truth.json").read_bytes())
        generator = experiment.plugins.generator.name
        method_key = _SUPPORTED_PROFILES.get((generator, truth.get("profile")))
        method = _method(method_key) if method_key else None
        reason = None
        if (method is None or manifest.plugins.generator.name != generator
                or truth.get("artifact_type") != "sqlite" or manifest.mutated.format != "sqlite"):
            reason = ("The built-in standalone extractor does not support database/WAL pairs; use an external tool and preserve both files."
                      if manifest.mutated.format == "sqlite-wal" else
                      "SQLite extraction supports saved sqlite-chrome-history/chrome-history or sqlite-chrome-visits/chrome-visits-v1 SQLite cases.")
        elif manifest.mutated.files != [manifest.mutated.primary]:
            reason = "This method requires a standalone, single-file mutated SQLite bundle."
        if require_eligible and reason:
            raise ValueError(reason)
        declared = next(entry for entry in manifest.files if entry.path == manifest.mutated.primary)
        output = _unlinked(self.store.results_dir) / experiment.experiment_id / "sqlite-extractions"
        for path in (output.parent, output, output / ".locks"):
            _unlinked(path)
            if path.exists() and not path.is_dir():
                raise ValueError("An extraction output folder is occupied by a file.")
        if output.is_relative_to(root):
            raise ValueError("Store extraction output outside the selected experiment.")
        return {"key": key, "experiment_id": experiment.experiment_id, "case_id": case_id,
                "experiment_dir": str(root), "case_dir": str(manifest_path.parent),
                "experiment_sha256": sha256(safe_file(root, "experiment.json")),
                "case_manifest_sha256": sha256(manifest_path), "reason": reason, "method": method,
                "input": {"path": str(source), "relative_path": manifest.mutated.primary,
                          "sha256": declared.sha256, "size_bytes": declared.size_bytes,
                          "format": manifest.mutated.format},
                "case": {"case_id": case_id, "role": case.role, "severity": case.severity,
                         "artifact_file": str(source),
                         "evidence_file": str(safe_file(root, case.evidence_path))},
                "output_directory": str(output)}

    def options(self, key: str, case_id: str) -> dict:
        selection = self._selection(key, case_id, require_eligible=False)
        return {**selection, "eligible": selection["reason"] is None,
                "timeout_seconds": 30, "max_timeout_seconds": 300}

    def latest(self, request_id: str | None = None) -> dict | None:
        key = str(UUID(request_id)) if request_id else None
        with self._lock:
            return deepcopy(self._jobs.get(key or self._latest))

    def start(self, payload: dict) -> dict:
        try:
            request = ExtractionRequest.model_validate(payload)
        except ValidationError as error:
            raise ValueError(validation_message(error)) from error
        key = str(request.request_id)
        with self._lock:
            if key in self._jobs:
                if request != self._requests[key]:
                    raise ExtractionConflict("This submission ID was used for different extraction choices.")
                return deepcopy(self._jobs[key])
            if self._latest and self._jobs[self._latest]["status"] == "running":
                raise ExtractionConflict("A SQLite extraction is running. Wait for it to finish.")
            attempt_id = f"EXTRACT-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8].upper()}"
            job = {"request_id": key, "key": request.experiment_key, "experiment_id": None,
                   "case_id": request.case_id, "attempt_id": attempt_id, "status": "running",
                   "phase": "validating", "message": "Verifying the selected case and mutated input…",
                   "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None,
                   "directory": None, "extraction_status": None, "row_count": None,
                   "csv_available": False, "errors": [], "service_error": None}
            self._jobs[key], self._requests[key], self._latest = job, request, key
            try:
                self._executor.submit(self._run, key, request, attempt_id)
            except Exception:
                del self._jobs[key], self._requests[key]
                self._latest = None
                raise
            return deepcopy(job)

    def _update(self, key, **changes):
        with self._lock:
            self._jobs[key].update(changes)

    def _read_attempt(self, selection, attempt_id, result=None) -> tuple[dict, dict[str, bytes]]:
        folder = _unlinked(Path(selection["output_directory"]) / attempt_id)
        if not folder.is_dir():
            raise ValueError("The extractor did not publish its expected attempt directory.")
        if result is not None and (Path(result.directory).absolute() != folder
                or Path(result.diagnostics_path).absolute() != folder / "execution.json"):
            raise ValueError("The extractor returned an unexpected output directory or diagnostics file.")
        checksum = _unlinked(safe_file(folder, "checksums.sha256")).read_bytes()
        hashes = {}
        for line in checksum.decode("utf-8").splitlines():
            match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
            if not match:
                raise ValueError("Invalid extraction checksum inventory.")
            digest, name = match.groups()
            relative_path(name)
            if name in hashes:
                raise ValueError("Duplicate extraction checksum entry.")
            hashes[name] = digest
        expected = set(PROVENANCE_FILES) - {"checksums.sha256"}
        method = selection["method"]
        diagnostic = _json(_unlinked(safe_file(folder, "execution.json")).read_bytes())
        status, count = diagnostic.get("status"), diagnostic.get("row_count")
        if status not in {"success", "partial", "failed"} or type(count) is not int or count < 0:
            raise ValueError("Invalid extraction status or complete-row count.")
        if status != "failed":
            expected.add(method["filename"])
        if set(hashes) != expected:
            raise ValueError("Extraction checksum inventory omits or adds payloads.")
        files = {"checksums.sha256": checksum}
        for name, digest in hashes.items():
            files[name] = _unlinked(safe_file(folder, name)).read_bytes()
            if _digest(files[name]) != digest:
                raise ValueError(f"Extraction payload no longer matches its checksum: {name}")
        actual = set()
        for item in folder.rglob("*"):
            _unlinked(item)
            if item.is_file():
                actual.add(item.relative_to(folder).as_posix())
        if actual != set(files):
            raise ValueError("Unexpected extraction payloads are present.")
        if diagnostic != _json(files["execution.json"]):
            raise ValueError("Extraction diagnostics changed during verification.")
        source = diagnostic.get("input", {})
        errors = diagnostic.get("errors")
        if (diagnostic.get("attempt_id") != attempt_id
                or diagnostic.get("method") != {"id": method["id"], "version": method["version"]}
                or source.get("path") != selection["input"]["path"]
                or any(source.get(name) != selection["input"]["sha256"]
                       for name in ("expected_sha256", "sha256_before", "sha256_after"))
                or not isinstance(errors, list)
                or any(not isinstance(item, dict) or not all(isinstance(item.get(name), str)
                           for name in ("stage", "type", "message")) for item in errors)
                or (status == "success" and errors) or (status != "success" and not errors)
                or (status == "failed" and count != 0) or (status == "partial" and count == 0)):
            raise ValueError("Extraction diagnostics are inconsistent with the selected input or outcome.")
        tool = diagnostic.get("tool", {})
        settings = tool.get("settings", {})
        request_timeout = self._requests_by_attempt_timeout(attempt_id)
        if (tool.get("name") != method["name"] or tool.get("version") != method["version"]
                or settings.get("method_id") != method["id"] or settings.get("query") != method["query"]
                or settings.get("headers") != method["headers"]
                or settings.get("read_only_controls") != READ_ONLY_CONTROLS
                or settings.get("timeout_seconds") != request_timeout):
            raise ValueError("Extraction tool settings do not match the fixed method and accepted timeout.")
        for provenance in (source, diagnostic.get("isolated_copy", {})):
            if (any(provenance.get(name) != selection["input"]["sha256"]
                    for name in ("sha256_before", "sha256_after"))
                    or any(provenance.get(name) != selection["input"]["size_bytes"]
                           for name in ("size_bytes", "size_bytes_after"))
                    or any(provenance.get(name) != {"-wal": False, "-shm": False, "-journal": False}
                           for name in ("sidecars_before", "sidecars_after"))):
                raise ValueError("Extraction source or isolated-copy provenance is inconsistent.")
        timing = diagnostic.get("timing", {})
        for name in ("attempt_duration_seconds", "worker_duration_seconds"):
            value = timing.get(name)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError("Extraction duration metadata is invalid.")
        dates = [datetime.fromisoformat(timing[name]) for name in
                 ("attempt_started_at", "worker_started_at", "worker_ended_at", "attempt_ended_at")]
        if (any(value.tzinfo is None or value.utcoffset() is None for value in dates)
                or dates != sorted(dates) or not isinstance(timing.get("scope"), str) or not timing["scope"]):
            raise ValueError("Extraction timing metadata is invalid.")
        RunObservation.model_validate({"tool": tool, "status": status, "performed_at": dates[0],
            "error": None if status == "success" else "\n".join(
                f"{item['stage']} ({item['type']}): {item['message']}" for item in errors)})
        output_hashes = diagnostic.get("outputs")
        if not isinstance(output_hashes, dict) or set(output_hashes) != expected - {"execution.json"}:
            raise ValueError("Extraction diagnostic output inventory is inconsistent.")
        for name, entry in output_hashes.items():
            if entry != {"sha256": _digest(files[name]), "size_bytes": len(files[name])}:
                raise ValueError("Extraction diagnostic payload hashes are inconsistent.")
        implementation = diagnostic.get("implementation", {})
        identities = {}
        for name in ("sqlite_extraction_runner.py", "sqlite_extraction_worker.py"):
            path = f"implementation/{name}"
            identities[name] = _digest(files[path])
            if implementation.get("files", {}).get(name) != {
                "path": path, "sha256": identities[name], "size_bytes": len(files[path])
            }:
                raise ValueError("Extraction implementation inventory is inconsistent.")
        combined = _identity(identities)
        if (implementation.get("combined_sha256") != combined or settings.get("implementation") != {
            "combined_sha256": combined, "files": identities
        }):
            raise ValueError("Extraction implementation identity is inconsistent.")
        # Verify complete observed rows against the preserved CSV, without truth
        # data or a SQLite query. Malformed/unfinished frames remain diagnostics.
        csv_buffer = io.StringIO(newline="")
        writer = csv.writer(csv_buffer)
        writer.writerow(method["headers"])
        rows, malformed, trailing = 0, [], 0
        for number, line in enumerate(io.BytesIO(files["rows.jsonl"]), 1):
            if not line.endswith(b"\n"):
                trailing = len(line)
                continue
            try:
                values = validate_row(json.loads(line.decode("utf-8")))
            except (UnicodeError, ValueError, TypeError):
                malformed.append(number)
                continue
            writer.writerow(values)
            rows += 1
        if (diagnostic.get("journal") != {"complete_rows": rows, "malformed_frames": malformed,
                "incomplete_trailing_frame": bool(trailing), "incomplete_trailing_bytes": trailing}
                or rows != count or (status != "failed" and files[method["filename"]] != csv_buffer.getvalue().encode("utf-8"))):
            raise ValueError("The complete-row journal, CSV and diagnostics disagree.")
        if result is not None and (result.status != status or result.row_count != count
                or result.csv_path != (folder / method["filename"] if status != "failed" else None)):
            raise ValueError("The extractor result differs from its preserved diagnostics.")
        return diagnostic, files

    def _requests_by_attempt_timeout(self, attempt_id):
        with self._lock:
            key = next(key for key, job in self._jobs.items() if job["attempt_id"] == attempt_id)
            return self._requests[key].timeout_seconds

    def _run(self, key, request, attempt_id):
        try:
            selected = self._selection(request.experiment_key, request.case_id)
            method = selected["method"]
            self._update(key, experiment_id=selected["experiment_id"], phase="extracting",
                         method=deepcopy(method),
                         message=f"Querying the active {method['table']} table in a verified private copy…")
            extractor = self.extract or (extract_sqlite_urls if method["key"] == "urls" else extract_sqlite_visits)
            result = extractor(Path(selected["input"]["path"]), Path(selected["output_directory"]),
                               attempt_id=attempt_id, expected_sha256=selected["input"]["sha256"],
                               timeout_seconds=request.timeout_seconds)
            self._update(key, phase="verifying", message="Verifying the preserved export and execution diagnostics…")
            current = self._selection(request.experiment_key, request.case_id)
            if current != selected:
                raise ValueError("The selected case identity changed during extraction.")
            diagnostic, files = self._read_attempt(selected, attempt_id, result)
            pinned = {"selection": selected, "payloads": {name: _digest(data) for name, data in files.items()}}
            with self._lock:
                self._completed[key] = pinned
            self._update(key, status="succeeded", phase="finished", directory=str(result.directory),
                         finished_at=datetime.now(timezone.utc).isoformat(),
                         extraction_status=diagnostic["status"], row_count=diagnostic["row_count"],
                         csv_available=result.csv_path is not None, errors=deepcopy(diagnostic["errors"]),
                         message=f"Extraction {diagnostic['status']}: {diagnostic['row_count']} complete rows. Review separately before recording or scoring.")
        except Exception as error:
            logging.getLogger("synthdfbench.dashboard").exception("SQLite extraction adapter failed")
            self._update(key, status="failed", phase="failed", service_error=str(error),
                         finished_at=datetime.now(timezone.utc).isoformat(),
                         message=f"Extraction could not be verified: {error}")

    def _completed_attempt(self, payload):
        try:
            key = str(_AttemptSelection.model_validate(payload).request_id)
        except ValidationError as error:
            raise ValueError(validation_message(error)) from error
        with self._lock:
            job, pinned = deepcopy(self._jobs.get(key)), deepcopy(self._completed.get(key))
        if not job or job["status"] != "succeeded" or not pinned:
            raise ValueError("Choose a completed, verified extraction from this dashboard session.")
        return key, job, pinned

    def prepare_recording(self, payload: dict) -> dict:
        key, job, pinned = self._completed_attempt(payload)
        selected = self._selection(job["key"], job["case_id"])
        if selected != pinned["selection"]:
            raise ValueError("The extraction's source or case identity changed; recording is blocked.")
        diagnostic, files = self._read_attempt(selected, job["attempt_id"])
        if {name: _digest(data) for name, data in files.items()} != pinned["payloads"]:
            raise ValueError("The original extraction payloads changed; recording is blocked.")
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for name in PROVENANCE_FILES:
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o100644 << 16
                package.writestr(info, files[name])
        method = selected["method"]
        csv_data = files.get(method["filename"])
        if len(archive.getvalue()) + len(csv_data or b"") > MAX_UPLOAD_BYTES:
            raise ValueError("Extraction is saved, but its original CSV and provenance ZIP exceed the 10 MiB recording limit. Open the extraction folder to inspect all files.")
        def browser_file(name, data):
            return BrowserFile(name=name, content_base64=base64.b64encode(data).decode("ascii")).model_dump(mode="json")
        reason = None if diagnostic["status"] == "success" else "\n".join(
            f"{item['stage']} ({item['type']}): {item['message']}" for item in diagnostic["errors"])
        timing = diagnostic["timing"]
        observation = RunObservation.model_validate({
            "tool": diagnostic["tool"], "status": diagnostic["status"],
            "performed_at": timing["attempt_started_at"], "error": reason,
            "notes": f"SQLite extraction attempt {job['attempt_id']}\nOutput: {job['directory']}\n"
                     f"Source SHA-256: {selected['input']['sha256']}\n"
                     f"Attempt duration: {timing['attempt_duration_seconds']} seconds; worker duration: {timing['worker_duration_seconds']} seconds. "
                     f"Timing scope: {timing['scope']}.\n{method['scope']}\n"
                     "Prepared from verified original extraction files for supervised manual recording. "
                     "Execution and preparation created no ToolRun or score; Save records this observation explicitly.",
        }).model_dump(mode="json")
        # Preserve the original timestamp spelling/precision for the form handoff.
        observation["performed_at"] = timing["attempt_started_at"]
        return {"request_id": key, "identity": _identity(pinned), "context": deepcopy(selected),
                "recording": {"experiment_key": selected["key"], "case_id": selected["case_id"],
                    "input_kind": "artifact", "observation": observation,
                    "results": browser_file(method["filename"], csv_data) if csv_data is not None else None,
                    "attachments": [browser_file(f"{job['attempt_id']}-provenance.zip", archive.getvalue())],
                    "evaluator": ({"name": "generic-csv", "options": deepcopy(CHROME_EVALUATOR_OPTIONS)}
                                  if method["key"] == "urls" else {"name": "chrome-visits-csv", "options": {}})
                                 if csv_data is not None else None, "normalization": None}}

    def folder(self, payload: dict) -> Path:
        _, job, pinned = self._completed_attempt(payload)
        folder = _unlinked(Path(pinned["selection"]["output_directory"]) / job["attempt_id"])
        if str(folder) != job["directory"] or not folder.is_dir():
            raise ValueError("The extraction folder is missing or its location changed.")
        return folder

    def close(self):
        self._executor.shutdown(wait=True)
