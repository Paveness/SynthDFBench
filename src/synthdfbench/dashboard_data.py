"""Read-only view of any experiment using the current SynthDFBench contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .errors import SynthDFBenchError
from .experiment_models import ExperimentManifest
from .experiments import validate_experiment
from .models import GroundTruth, Manifest, relative_path
from .report_models import ExperimentReport
from .reports import collect_experiment_report
from .storage import read_model, safe_file, sha256


def child_directory(root: Path, name: str) -> Path:
    relative_path(name)
    if "/" in name:
        raise ValueError("choose a directory from the experiment list")
    path = root / name
    if path.is_symlink() or not path.is_dir() or not path.resolve().is_relative_to(root.resolve()):
        raise SynthDFBenchError("directory is missing or outside the selected workspace")
    return path.resolve()


class DashboardStore:
    def __init__(self, project_dir: Path, *, experiments_dir: Path | None = None,
                 results_dir: Path | None = None):
        self.project_dir = project_dir.resolve(strict=True)
        if not self.project_dir.is_dir():
            raise ValueError("project directory must be a folder")
        self.experiments_dir = (experiments_dir or self.project_dir / "experiments").resolve()
        self.results_dir = (results_dir or self.project_dir / "results").resolve()

    def list_experiments(self) -> dict:
        entries = []
        if self.experiments_dir.is_dir():
            for path in sorted(self.experiments_dir.iterdir()):
                if path.name.startswith(".") or not path.is_dir():
                    continue
                if not (path / "experiment.json").exists():
                    continue
                item = {"key": path.name, "experiment_id": path.name, "case_count": None, "error": None}
                try:
                    root = child_directory(self.experiments_dir, path.name)
                    manifest = read_model(safe_file(root, "experiment.json"), ExperimentManifest)
                    item.update(experiment_id=manifest.experiment_id, case_count=len(manifest.cases))
                except (OSError, ValueError, SynthDFBenchError) as error:
                    item["error"] = str(error)
                entries.append(item)
        return {"project_dir": str(self.project_dir), "experiments_dir": str(self.experiments_dir),
                "results_dir": str(self.results_dir), "experiments": entries}

    def _experiment(self, key: str) -> tuple[Path, ExperimentManifest]:
        root = child_directory(self.experiments_dir, key)
        return root, read_model(safe_file(root, "experiment.json"), ExperimentManifest)

    def _result_root(self, experiment_id: str) -> Path:
        path = self.results_dir / experiment_id
        if not path.exists():
            return path
        return child_directory(self.results_dir, experiment_id)

    def _runs_root(self, experiment_id: str) -> Path:
        result = self._result_root(experiment_id)
        return child_directory(result, "runs") if (result / "runs").exists() else result / "runs"

    def load(self, key: str) -> dict:
        root, experiment = self._experiment(key)
        data = {"key": key, "experiment": experiment.model_dump(mode="json"),
                "experiment_dir": str(root), "checked_at": datetime.now(timezone.utc).isoformat(),
                "integrity": "invalid", "integrity_error": None, "cases": [], "report": None,
                "run_error": None, "saved_reports": [], "saved_reports_error": None}
        try:
            validate_experiment(root)
        except (OSError, ValueError, SynthDFBenchError) as error:
            data["integrity_error"] = str(error)
            # A readable manifest is not enough to trust its scores or open its input files.
            return data
        data["integrity"] = "verified"
        if (experiment.mode == "extraction"
                and experiment.plugins.generator.name == "sqlite-extraction-fixture"):
            from .plugins.sqlite_extraction import test_description, verify_database
            try:
                verify_database(safe_file(root, experiment.cases[0].artifact_path))
            except (OSError, ValueError, SynthDFBenchError) as error:
                data.update(integrity="invalid", integrity_error=str(error))
                return data
            data["extraction_test"] = test_description()
        for case in experiment.cases:
            case_root = safe_file(root, f"{case.case_path}/manifest.json").parent
            manifest = read_model(case_root / "manifest.json", Manifest)
            truth = read_model(safe_file(case_root, "ground_truth.json"), GroundTruth)
            data["cases"].append({**case.model_dump(mode="json"), "record_count": len(truth.records),
                "artifact_file": str(safe_file(root, case.artifact_path)),
                "artifact_files": [str(safe_file(case_root, name)) for name in manifest.mutated.files],
                "evidence_file": str(safe_file(root, case.evidence_path)),
                "artifact_format": manifest.mutated.format})
            if experiment.plugins.generator.name == "sqlite-chrome-wal":
                from .wal_expectations import validate_expected_results
                from .plugins.sqlite_wal import EVALUATOR
                expected = validate_expected_results(case_root, manifest)
                data["cases"][-1]["wal_task"] = {
                    "task_id": expected.task_id, "evaluator": EVALUATOR,
                    "retained_commits": expected.retained_commits, "total_commits": expected.total_commits,
                    "expected_rows": len(expected.expected_records),
                    "expected_sha256": sha256(case_root / "expected_results.json"),
                    "wal_file": str(safe_file(case_root, "artifacts/mutated/history.sqlite-wal")),
                    "scope": "Extract active URL rows from this committed WAL prefix; this does not test deleted-record carving."}
            if experiment.plugins.generator.name == "sqlite-chrome-visits":
                from .plugins.chrome_visits import test_description
                try:
                    description = test_description(truth, manifest.config.generator.options.get("records"))
                    if "chrome_visits_test" in data and data["chrome_visits_test"] != description:
                        raise SynthDFBenchError("Chrome visit task descriptions differ across cases")
                    data["chrome_visits_test"] = description
                except (TypeError, ValueError, SynthDFBenchError) as error:
                    data.update(integrity="invalid", integrity_error=str(error), cases=[])
                    return data
        try:
            runs = self._runs_root(experiment.experiment_id)
            candidates = [] if not runs.is_dir() else [path for path in runs.iterdir()
                if not path.name.startswith(".") and path.is_dir()
                and ((path / "run.json").exists() or path.name.startswith("RUN-"))]
            if candidates:
                data["report"] = collect_experiment_report(root, runs_dir=runs).model_dump(mode="json")
        except (OSError, ValueError, SynthDFBenchError) as error:
            data["run_error"] = str(error)
        try:
            report_root = self._result_root(experiment.experiment_id) / "reports"
            if report_root.exists():
                report_root = child_directory(report_root.parent, "reports")
                for path in sorted(report_root.iterdir()):
                    if path.name.startswith(".") or not path.is_dir():
                        continue
                    item = {"key": path.name, "report_id": path.name, "status": "invalid",
                            "created_at": None, "error": None}
                    try:
                        saved = self.read_saved_report(key, path.name)
                        live = data["report"]
                        current = None if data["run_error"] else {
                            row["run"]["run_id"]: (row["run_sha256"], tuple(
                                item["sha256"] for item in row.get("attribution_corrections", [])
                            )) for row in (live["rows"] if live else [])
                            if row["run"] and (saved.tool_filter is None
                                or row["run"]["tool"]["name"].casefold() == saved.tool_filter.casefold())
                                and (saved.case_filter is None or row["case_id"] in saved.case_filter)}
                        previous = {row.run.run_id: (row.run_sha256, tuple(
                            item.sha256 for item in row.attribution_corrections
                        )) for row in saved.rows if row.run}
                        item.update(report_id=saved.report_id, created_at=saved.created_at.isoformat(),
                                    status="current" if previous == current else "snapshot",
                                    case_filter=saved.case_filter,
                                    selected_case_count=len(saved.case_filter) if saved.case_filter is not None else len(experiment.cases),
                                    total_case_count=len(experiment.cases))
                    except (OSError, ValueError, SynthDFBenchError) as error:
                        item["error"] = str(error)
                    data["saved_reports"].append(item)
        except (OSError, ValueError, SynthDFBenchError) as error:
            data["saved_reports_error"] = str(error)
        return data

    def read_saved_report(self, key: str, report_key: str) -> ExperimentReport:
        root, experiment = self._experiment(key)
        report_parent = child_directory(self._result_root(experiment.experiment_id), "reports")
        folder = child_directory(report_parent, report_key)
        names = ("report.csv", "report.json", "report.md")
        expected = "".join(f"{sha256(safe_file(folder, name))}  {name}\n" for name in names)
        if safe_file(folder, "checksums.sha256").read_text(encoding="utf-8") != expected:
            raise SynthDFBenchError("saved report files do not match their checksums")
        report = read_model(safe_file(folder, "report.json"), ExperimentReport)
        if (report.experiment.experiment_id != experiment.experiment_id
                or report.experiment_sha256 != sha256(safe_file(root, "experiment.json"))):
            raise SynthDFBenchError("saved report belongs to different experiment contents")
        return report

    def folder(self, key: str, target: str, case_id: str | None = None) -> Path:
        root, experiment = self._experiment(key)
        if target == "experiment":
            return root
        if target == "reports":
            return child_directory(self._result_root(experiment.experiment_id), "reports")
        if target in {"artifact", "evidence"}:
            validate_experiment(root)
            case = next((case for case in experiment.cases if case.case_id == case_id), None)
            if case is None:
                raise ValueError("select a case from this experiment")
            relative = case.artifact_path if target == "artifact" else case.evidence_path
            return safe_file(root, relative).parent
        raise ValueError("unknown folder action")
