"""Browser uploads adapted to the existing manual tool-run service.

No evaluation rules or saved contracts live here. Uploads are temporary inputs;
record_tool_run owns validation, archival, evaluation and atomic publication.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, ValidationError, model_validator

from .dashboard_creation import validation_message
from .dashboard_data import DashboardStore, child_directory
from .errors import SynthDFBenchError
from .experiments import validate_experiment
from .models import CaseID, Contract, PluginSelection, RelativePath
from .plugins.registry import Registry, default_registry
from .storage import safe_file
from .tool_run_models import RunID, RunObservation
from .tool_runs import new_run_id, record_tool_run

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_REQUEST_BYTES = 15 * 1024 * 1024
MAX_ATTACHMENTS = 5


class RecordingConflict(SynthDFBenchError):
    """A duplicate ID or active recording prevents starting another job."""


class BrowserFile(Contract):
    name: RelativePath = Field(max_length=180)
    content_base64: str = Field(max_length=4 * ((MAX_UPLOAD_BYTES + 2) // 3))

    @model_validator(mode="after")
    def basename_only(self):
        if "/" in self.name:
            raise ValueError("upload names must be file names, not paths")
        return self

    def decode(self) -> bytes:
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except (ValueError, binascii.Error) as error:
            raise ValueError(f"Could not read uploaded file: {self.name}") from error


class RecordingRequest(Contract):
    request_id: UUID
    experiment_key: Annotated[str, Field(min_length=1, max_length=100)]
    case_id: CaseID
    run_id: RunID | None = None
    observation: RunObservation
    input_kind: Literal["artifact", "evidence"]
    results: BrowserFile | None = None
    attachments: list[BrowserFile] = Field(default_factory=list, max_length=MAX_ATTACHMENTS)
    evaluator: PluginSelection | None = None
    normalization: Literal["autopsy-sqlite-title-quotes-v1"] | None = None

    @model_validator(mode="after")
    def valid_outcome(self):
        if self.observation.status == "failed":
            if self.results is not None or self.evaluator is not None or self.normalization is not None:
                raise ValueError("failed attempts have no usable export or score; attach diagnostics instead")
        elif self.results is None:
            raise ValueError("completed and partial attempts require an exported results file")
        if (self.observation.performed_at is not None
                and self.observation.performed_at > datetime.now(timezone.utc)):
            raise ValueError("the time of the tool run cannot be in the future")
        return self


class RecordingJobs:
    def __init__(self, store: DashboardStore, *, registry: Registry | None = None, recorder=None):
        self.store = store
        self.registry = registry or default_registry()
        self.record = recorder or record_tool_run
        self._lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synthdfbench-record")
        self._jobs: dict[str, dict] = {}
        self._fingerprints: dict[str, str] = {}
        self._latest: str | None = None

    def options(self) -> dict:
        return {"evaluators": self.registry.describe()["evaluator"],
                "normalizations": [{
                    "name": "autopsy-sqlite-title-quotes-v1",
                    "version": "1.0.0",
                    "description": "Create a derived five-column CSV by escaping isolated title quotes; preserve the raw upload.",
                }],
                "results_dir": str(self.store.results_dir), "max_upload_bytes": MAX_UPLOAD_BYTES,
                "max_attachments": MAX_ATTACHMENTS}

    def latest(self, request_id: str | None = None) -> dict | None:
        with self._lock:
            key = str(UUID(request_id)) if request_id else self._latest
            return dict(self._jobs[key]) if key in self._jobs else None

    def _selection(self, request: RecordingRequest):
        root = child_directory(self.store.experiments_dir, request.experiment_key)
        experiment = validate_experiment(root)
        case = next((c for c in experiment.cases if c.case_id == request.case_id), None)
        if case is None:
            raise ValueError("Choose a case belonging to the selected experiment.")
        case_dir = safe_file(root, f"{case.case_path}/manifest.json").parent
        # Keep writes under the configured results root, including when a broken
        # symlink or junction occupies a directory that does not yet exist.
        output = self.store.results_dir
        for name in (experiment.experiment_id, "runs", ".locks"):
            output = output / name
            if output.is_symlink() or output.resolve() != output.absolute():
                raise ValueError("The run output folders must not be links to another directory.")
            if output.exists() and not output.is_dir():
                raise ValueError("The run output location is occupied by a file.")
        return root, case_dir, output.parent

    def start(self, payload: dict) -> dict:
        try:
            request = RecordingRequest.model_validate(payload)
            evaluator = None
            if request.evaluator is not None:
                plugin, options = self.registry.resolve("evaluator", request.evaluator)
                evaluator = PluginSelection(name=plugin.name, options=options.model_dump(mode="json"))
        except ValidationError as error:
            raise ValueError(validation_message(error)) from error
        uploaded = ([request.results] if request.results else []) + request.attachments
        contents = [file.decode() for file in uploaded]
        if sum(map(len, contents)) > MAX_UPLOAD_BYTES:
            raise ValueError("Choose files totalling no more than 10 MiB.")
        # Retain only a digest for retry protection, never the uploaded file data.
        fingerprint_data = request.model_dump(mode="json", exclude={"request_id", "results", "attachments"})
        fingerprint_data["files"] = [{"name": file.name, "sha256": hashlib.sha256(data).hexdigest()}
                                     for file, data in zip(uploaded, contents)]
        fingerprint = hashlib.sha256(json.dumps(fingerprint_data, sort_keys=True,
                                                allow_nan=False).encode("utf-8")).hexdigest()
        key = str(request.request_id)
        with self._lock:
            if key in self._jobs:
                if self._fingerprints[key] != fingerprint:
                    raise RecordingConflict("This submission ID was used for different run details.")
                return dict(self._jobs[key])
            if self._latest and self._jobs[self._latest]["status"] == "running":
                raise RecordingConflict("A tool run is being saved. Wait for it to finish.")
            run_id = request.run_id or new_run_id()
            # The worker performs the expensive case checks before any output
            # publication, so status requests stay responsive during validation.
            job = {"request_id": key, "run_id": run_id, "key": request.experiment_key,
                   "case_id": request.case_id, "status": "running", "directory": None,
                   "message": "Checking the case, preserving uploads and recording your observation…",
                   "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None}
            self._jobs[key], self._fingerprints[key], self._latest = job, fingerprint, key
            try:
                self._executor.submit(self._record, key, request, run_id, evaluator, contents)
            except Exception:
                del self._jobs[key], self._fingerprints[key]
                self._latest = None
                raise
            return dict(job)

    def _record(self, key, request, run_id, evaluator, contents):
        try:
            root, case_dir, output = self._selection(request)
            # The browser does not disclose the source file's original full path.
            # Preserve its basename and exact bytes; explain the temporary source
            # path in the observation without modifying the shared run schema.
            note = "Recorded through the local dashboard. Upload source paths refer to temporary browser copies; the original full paths were not supplied by the browser."
            observation = request.observation.model_copy(update={
                "notes": "\n\n".join(filter(None, [request.observation.notes, note]))})
            with tempfile.TemporaryDirectory(prefix="synthdfbench-upload-", ignore_cleanup_errors=True) as temp:
                uploaded = ([request.results] if request.results else []) + request.attachments
                paths = []
                for index, (file, data) in enumerate(zip(uploaded, contents)):
                    path = Path(temp) / str(index) / file.name
                    path.parent.mkdir()
                    path.write_bytes(data)
                    paths.append(path)
                result_path = paths[0] if request.results else None
                attachments = paths[1:] if request.results else paths
                destination = self.record(
                    case_dir, observation, results_path=result_path, attachments=attachments,
                    evaluate=evaluator is not None, evaluator=evaluator, input_kind=request.input_kind,
                    output_dir=output, run_id=run_id, experiment_dir=root, registry=self.registry,
                    normalization=request.normalization)
            result = {"status": "succeeded", "directory": str(destination),
                      "message": f"Saved {run_id}. " + ("The export was evaluated with the selected evaluator."
                                  if evaluator else "No evaluation score was assigned.")}
        except Exception as error:
            logging.getLogger("synthdfbench.dashboard").exception("tool-run recording failed")
            result = {"status": "failed", "directory": None,
                      "message": f"Run not saved: {error}"}
        with self._lock:
            self._jobs[key].update(**result, finished_at=datetime.now(timezone.utc).isoformat())

    def close(self):
        self._executor.shutdown(wait=True)
