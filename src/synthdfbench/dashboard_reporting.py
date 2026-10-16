"""GUI report requests delegated to the existing experiment-report service."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Lock
from typing import Annotated
from uuid import UUID

from pydantic import Field, StringConstraints, ValidationError

from .dashboard_creation import validation_message
from .dashboard_data import DashboardStore, child_directory
from .errors import SynthDFBenchError
from .models import Contract
from .report_models import ReportID
from .reports import generate_experiment_report


class ReportingConflict(SynthDFBenchError):
    """An active job or reused submission prevents starting another report."""


class ReportingRequest(Contract):
    request_id: UUID
    experiment_key: Annotated[str, Field(min_length=1, max_length=100)]
    report_id: ReportID | None = None
    tool: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None


class ReportingJobs:
    def __init__(self, store: DashboardStore, *, generator=None):
        self.store = store
        self.generate = generator or generate_experiment_report
        self._lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synthdfbench-report")
        self._jobs: dict[str, dict] = {}
        self._requests: dict[str, ReportingRequest] = {}
        self._latest: str | None = None

    def options(self, key: str) -> dict:
        data = self.store.load(key)
        report = data["report"]
        rows = [row for row in report["rows"] if row["run"]] if report else []
        names = {}
        for row in rows:
            name = row["run"]["tool"]["name"]
            item = names.setdefault(name.casefold(), {"name": name, "attempts": 0, "scored": 0})
            item["attempts"] += 1
            item["scored"] += row["evaluation"] is not None
        blocked = (f"Experiment validation failed: {data['integrity_error']}"
                   if data["integrity"] != "verified" else
                   f"Run validation failed: {data['run_error']}" if data["run_error"] else
                   "Record at least one tool attempt before generating a report." if not rows else None)
        return {"key": key, "experiment_id": data["experiment"]["experiment_id"],
                "case_count": len(data["cases"]), "attempts": len(rows),
                "scored": sum(row["evaluation"] is not None for row in rows),
                "tools": [names[name] for name in sorted(names)], "blocked_reason": blocked,
                "output_directory": str(self.store.results_dir / data["experiment"]["experiment_id"] / "reports")}

    def latest(self, request_id: str | None = None) -> dict | None:
        with self._lock:
            key = str(UUID(request_id)) if request_id else self._latest
            return dict(self._jobs[key]) if key in self._jobs else None

    def start(self, payload: dict) -> dict:
        try:
            request = ReportingRequest.model_validate(payload)
        except ValidationError as error:
            raise ValueError(validation_message(error)) from error
        key = str(request.request_id)
        with self._lock:
            if key in self._jobs:
                if request != self._requests[key]:
                    raise ReportingConflict("This submission ID was already used for different report choices.")
                return dict(self._jobs[key])
            if self._latest and self._jobs[self._latest]["status"] == "running":
                raise ReportingConflict("A report is being generated. Wait for it to finish.")
            job = {"request_id": key, "key": request.experiment_key, "report_id": request.report_id,
                   "tool": request.tool, "status": "running", "directory": None,
                   "message": "Verifying recorded attempts and generating the report…",
                   "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None}
            self._jobs[key], self._requests[key], self._latest = job, request, key
            try:
                self._executor.submit(self._generate, key, request)
            except Exception:
                del self._jobs[key], self._requests[key]
                self._latest = None
                raise
            return dict(job)

    def _locations(self, request):
        root, experiment = self.store._experiment(request.experiment_key)
        # Browser requests select an experiment, never filesystem paths. Reject
        # symlinks/junctions in output descendants, including broken links.
        result = self.store.results_dir / experiment.experiment_id
        for path in (result, result / "runs", result / "reports", result / "reports/.locks"):
            if path.is_symlink() or path.resolve() != path.absolute():
                raise ValueError("The results folders must not be links to another directory.")
            if path.exists() and not path.is_dir():
                raise ValueError("A results folder is occupied by a file.")
        # Recheck the selected root independently of display data cached by the UI.
        child_directory(self.store.experiments_dir, request.experiment_key)
        return root, result / "runs", result / "reports"

    def _generate(self, key, request):
        try:
            root, runs, output = self._locations(request)
            destination = self.generate(root, runs_dir=runs, tool=request.tool,
                                        output_dir=output, report_id=request.report_id)
            result = {"status": "succeeded", "report_id": destination.name, "directory": str(destination),
                      "message": f"Saved {destination.name}: Markdown, CSV, JSON and checksums."}
        except Exception as error:
            logging.getLogger("synthdfbench.dashboard").exception("report generation failed")
            result = {"status": "failed", "directory": None, "message": f"Report not saved: {error}"}
        with self._lock:
            self._jobs[key].update(**result, finished_at=datetime.now(timezone.utc).isoformat())

    def close(self):
        self._executor.shutdown(wait=True)
