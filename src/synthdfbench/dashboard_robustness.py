"""GUI choices and saved snapshots around the existing robustness report service."""

from __future__ import annotations

import logging
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import UUID

from pydantic import Field, StringConstraints, ValidationError, field_validator

from .dashboard_creation import validation_message
from .dashboard_data import DashboardStore, child_directory
from .errors import SynthDFBenchError
from .models import Contract, relative_path
from .report_models import ExperimentReport, ReportID
from .reports import collect_experiment_report
from .robustness import RobustnessReport, generate_robustness_report
from .storage import read_model, safe_file, sha256


def _selection(value: str) -> str:
    relative_path(value)
    if "/" in value:
        raise ValueError("Choose an experiment or report from the workspace list.")
    return value


class RobustnessConflict(SynthDFBenchError):
    """A duplicate submission changed choices, or another job is active."""


class RobustnessRequest(Contract):
    request_id: UUID
    experiment_keys: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        min_length=2, max_length=50)
    report_id: ReportID | None = None
    tool: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None

    @field_validator("experiment_keys")
    @classmethod
    def unique_choices(cls, values):
        for value in values:
            _selection(value)
        if len(values) != len(set(values)):
            raise ValueError("Select each experiment only once.")
        return sorted(values)


def report_counts(report: RobustnessReport) -> dict:
    """Describe coverage without adding the per-condition unique-case counts."""
    rows = [row for source in report.sources for row in source.rows]
    recorded = [row for row in rows if row.run is not None]
    return {
        "experiments": len(report.sources), "seeds": report.seeds,
        "unique_cases": len({(source.experiment.experiment_id, case.case_id)
                             for source in report.sources for case in source.experiment.cases}),
        "recordings": len(recorded), "scored": sum(row.evaluation is not None for row in recorded),
        "successful": sum(row.status == "success" for row in recorded),
        "partial": sum(row.status == "partial" for row in recorded),
        "failed": sum(row.status == "failed" for row in recorded),
        "unscored": sum(row.status in {"success", "partial"} and row.evaluation is None
                        for row in recorded),
        "missing": sum(row.status == "not_recorded" for row in rows),
    }


def _recording_fingerprints(report: ExperimentReport) -> dict:
    """Include the ordered chain that determines each attempt's effective input."""
    return {
        row.run.run_id: (row.run_sha256, tuple(item.sha256 for item in row.attribution_corrections))
        for row in report.rows
        if row.run is not None
    }


class RobustnessJobs:
    def __init__(self, store: DashboardStore, *, generator=None):
        self.store = store
        self.generate = generator or generate_robustness_report
        self._lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synthdfbench-robustness")
        self._jobs: dict[str, dict] = {}
        self._requests: dict[str, RobustnessRequest] = {}
        self._latest: str | None = None

    def _directory(self, root: Path, path: Path, *, required=False) -> Path:
        """Reject linked descendants even when a junction points back inside root."""
        parts = path.relative_to(root).parts
        cursor = root
        for part in parts:
            cursor = cursor / part
            if cursor.is_symlink() or cursor.resolve() != cursor.absolute():
                raise ValueError("Report and source folders must not be links to another directory.")
            if cursor.exists() and not cursor.is_dir():
                raise ValueError("A report or source folder is occupied by a file.")
        if required and not path.is_dir():
            raise ValueError("The selected folder does not exist.")
        return path

    def _output(self, *, required=False) -> Path:
        output = self.store.results_dir / "robustness" / "reports"
        self._directory(self.store.results_dir, output, required=required)
        self._directory(self.store.results_dir, output / ".locks")
        return output

    def _source(self, key: str, *, tool=None):
        _selection(key)
        self._directory(self.store.experiments_dir, self.store.experiments_dir / key, required=True)
        root, experiment = self.store._experiment(key)
        runs = self.store.results_dir / experiment.experiment_id / "runs"
        self._directory(self.store.results_dir, runs, required=True)
        source = collect_experiment_report(root, runs_dir=runs, tool=tool)
        return root, runs, source

    def options(self) -> dict:
        experiments, names = [], {}
        for entry in self.store.list_experiments()["experiments"]:
            item = {"key": entry["key"], "experiment_id": entry["experiment_id"],
                    "case_count": entry["case_count"], "seed": None, "attempts": 0,
                    "scored": 0, "tools": [], "blocked_reason": entry["error"]}
            try:
                _, _, source = self._source(entry["key"])
                tool_counts = {}
                for row in source.rows:
                    if row.run is None:
                        continue
                    name = row.run.tool.name
                    tool_item = tool_counts.setdefault(name.casefold(), {
                        "name": name, "attempts": 0, "scored": 0})
                    names.setdefault(name.casefold(), name)
                    tool_item["attempts"] += 1
                    tool_item["scored"] += row.evaluation is not None
                item.update(case_count=len(source.experiment.cases), seed=source.experiment.baseline_config.seed,
                            attempts=sum(t["attempts"] for t in tool_counts.values()),
                            scored=sum(t["scored"] for t in tool_counts.values()),
                            tools=[tool_counts[k] for k in sorted(tool_counts)], blocked_reason=None)
            except (OSError, ValueError, SynthDFBenchError) as error:
                item["blocked_reason"] = str(error)
            experiments.append(item)
        return {"experiments": experiments, "tools": [names[k] for k in sorted(names)],
                "output_directory": str(self.store.results_dir / "robustness" / "reports")}

    def latest(self, request_id: str | None = None) -> dict | None:
        with self._lock:
            key = str(UUID(request_id)) if request_id else self._latest
            return deepcopy(self._jobs[key]) if key in self._jobs else None

    def start(self, payload: dict) -> dict:
        try:
            request = RobustnessRequest.model_validate(payload)
        except ValidationError as error:
            raise ValueError(validation_message(error)) from error
        key = str(request.request_id)
        with self._lock:
            if key in self._jobs:
                if request != self._requests[key]:
                    raise RobustnessConflict("This submission ID was already used for different report choices.")
                return deepcopy(self._jobs[key])
            if self._latest and self._jobs[self._latest]["status"] == "running":
                raise RobustnessConflict("A combined robustness report is being generated. Wait for it to finish.")
            job = {"request_id": key, "experiment_keys": list(request.experiment_keys),
                   "report_id": request.report_id, "tool": request.tool,
                   "status": "running", "directory": None,
                   "message": "Verifying selected experiments and recorded attempts…",
                   "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None}
            self._jobs[key], self._requests[key], self._latest = job, request, key
            try:
                self._executor.submit(self._generate, key, request)
            except Exception:
                del self._jobs[key], self._requests[key]
                self._latest = None
                raise
            return deepcopy(job)

    def _generate(self, key, request):
        try:
            output = self._output()
            selected = []
            for name in request.experiment_keys:
                try:
                    selected.append(self._source(name, tool=request.tool))
                except (OSError, ValueError, SynthDFBenchError) as error:
                    raise ValueError(f"{name}: {error}") from error
            destination = self.generate([item[0] for item in selected],
                runs_dirs=[item[1] for item in selected], tool=request.tool,
                output_dir=output, report_id=request.report_id)
            result = {"status": "succeeded", "report_id": destination.name,
                      "directory": str(destination),
                      "message": f"Saved {destination.name}: summary, all attempts and checksums."}
        except Exception as error:
            logging.getLogger("synthdfbench.dashboard").exception("robustness report generation failed")
            result = {"status": "failed", "directory": None, "message": f"Report not saved: {error}"}
        with self._lock:
            self._jobs[key].update(**result, finished_at=datetime.now(timezone.utc).isoformat())

    def _read(self, report_key: str) -> RobustnessReport:
        _selection(report_key)
        parent = self._output(required=True)
        folder = parent / report_key
        self._directory(self.store.results_dir, folder, required=True)
        folder = child_directory(parent, report_key)
        names = ("attempts.csv", "report.csv", "report.json", "report.md")
        expected = "".join(f"{sha256(safe_file(folder, name))}  {name}\n" for name in names)
        if safe_file(folder, "checksums.sha256").read_text(encoding="utf-8") != expected:
            raise SynthDFBenchError("Saved robustness report files do not match their checksums.")
        report = read_model(safe_file(folder, "report.json"), RobustnessReport)
        if report.report_id != report_key:
            raise SynthDFBenchError("The saved report ID does not match its folder.")
        return report

    def _current(self, report: RobustnessReport) -> tuple[str, str]:
        try:
            for saved in report.sources:
                # Resolve identities in this configured workspace, never paths from JSON.
                _, _, current = self._source(saved.experiment.experiment_id, tool=report.tool_filter)
                if (saved.experiment_sha256 != current.experiment_sha256
                        or _recording_fingerprints(saved) != _recording_fingerprints(current)):
                    return "snapshot", "Saved snapshot; selected inputs or recordings have changed. Generate a new report to include them."
        except (OSError, ValueError, SynthDFBenchError) as error:
            return "snapshot", f"Saved snapshot; current sources could not be verified: {error}"
        return "current", "Matches the currently verified selected inputs and recordings."

    def read_report(self, report_key: str) -> dict:
        report = self._read(report_key)
        status, message = self._current(report)
        return {"report": report.model_dump(mode="json"), "status": status,
                "status_message": message, "counts": report_counts(report)}

    def list_reports(self) -> dict:
        result = {"reports": [], "error": None,
                  "output_directory": str(self.store.results_dir / "robustness" / "reports")}
        try:
            parent = self._output()
            if not parent.exists():
                return result
            for path in sorted(parent.iterdir(), reverse=True):
                if path.name.startswith("."):
                    continue
                if not path.is_dir() and not path.is_symlink():
                    continue
                item = {"key": path.name, "report_id": path.name, "status": "invalid",
                        "error": None, "created_at": None, "counts": None, "status_message": "Validation failed"}
                try:
                    data = self.read_report(path.name)
                    item.update(status=data["status"], status_message=data["status_message"],
                                created_at=data["report"]["created_at"], counts=data["counts"])
                except (OSError, ValueError, SynthDFBenchError) as error:
                    item["error"] = str(error)
                result["reports"].append(item)
        except (OSError, ValueError, SynthDFBenchError) as error:
            result["error"] = str(error)
        return result

    def folder(self) -> Path:
        return self._output(required=True)

    def close(self):
        self._executor.shutdown(wait=True)
