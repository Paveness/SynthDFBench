"""Verify restored study packages using local paths, preserving source metadata.

Saved absolute paths remain historical provenance. This verifier resolves each
experiment/case/run under the supplied extracted project root and passes the
existing validated relocation overrides; it never rewrites an original record.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from pydantic import TypeAdapter

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiment_models import ExperimentID
from synthdfbench.experiments import validate_experiment
from synthdfbench.models import CaseID, Name
from synthdfbench.reports import collect_experiment_report
from synthdfbench.storage import sha256


def verify_restored_study(project_root: Path, *, study_id: str = "member5-study-20261118",
                          experiment_ids: list[str] | None = None) -> dict:
    root = Path(project_root).resolve(strict=True)
    study_id = TypeAdapter(Name).validate_python(study_id)
    study = root / "results" / study_id
    preparation_path = study / "preparation.json"
    summary_path = study / "final-summary.json"
    preparation = json.loads(preparation_path.read_text(encoding="utf-8"))
    saved_summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if preparation.get("study_id") != study_id:
        raise ValueError("preparation study ID disagrees with the selected study")
    expected = {}
    for entry in preparation["cases"]:
        experiment = TypeAdapter(ExperimentID).validate_python(entry["experiment_id"])
        case = TypeAdapter(CaseID).validate_python(entry["case_id"])
        if case in expected:
            raise ValueError("duplicate case ID in saved preparation")
        expected[case] = {"experiment_id": experiment, "manifest_sha256": entry["manifest_sha256"]}
    available = sorted({item["experiment_id"] for item in expected.values()})
    selected = (sorted(TypeAdapter(list[ExperimentID]).validate_python(experiment_ids))
                if experiment_ids is not None else available)
    if not selected or len(selected) != len(set(selected)) or set(selected) - set(available):
        raise ValueError("select unique experiment IDs present in the saved preparation")
    methods = list(saved_summary["methods"])
    if not methods or any(not isinstance(name, str) or not name.strip() for name in methods):
        raise ValueError("saved summary must declare nonempty method names")
    if len({name.casefold() for name in methods}) != len(methods):
        raise ValueError("saved summary method names must be unique ignoring case")
    attempts, sources, coverage = [], [], []
    for identifier in selected:
        experiment_dir = root / "experiments" / identifier
        manifest = validate_experiment(experiment_dir)
        if manifest.experiment_id != identifier:
            raise ValueError("restored experiment ID disagrees with its directory")
        cases = {entry.case_id: entry for entry in manifest.cases}
        expected_cases = {case for case, item in expected.items() if item["experiment_id"] == identifier}
        if set(cases) != expected_cases:
            raise ValueError("restored experiment cases disagree with the saved preparation")
        for case_id, case in cases.items():
            if sha256(experiment_dir / case.case_path / "manifest.json") != expected[case_id]["manifest_sha256"]:
                raise ValueError("restored case manifest differs from the prepared snapshot")
        runs_dir = root / "results" / identifier / "runs"
        # The collector passes the relocated experiment/case roots to run and
        # correction validation; original record.directory values are retained.
        report = collect_experiment_report(experiment_dir, runs_dir=runs_dir,
                                           report_id="REPORT-RESTORE-VERIFY")
        for row in report.rows:
            if row.run is None:
                continue
            run = row.run
            attempts.append({
                "experiment_id": identifier, "case_id": row.case_id, "run_id": run.run_id,
                "tool": run.tool.name, "status": run.status, "scored": row.evaluation is not None,
                "input_kind": run.input_kind, "run_sha256": row.run_sha256,
                "resolved_run_directory": row.run_directory,
                "resolved_case_directory": str(experiment_dir / cases[row.case_id].case_path),
                "original_case_directory": run.case.directory,
                "original_experiment_directory": run.experiment.directory if run.experiment else None,
                "attribution_corrections": len(row.attribution_corrections),
            })
        for case_id in cases:
            for method in methods:
                count = sum(item["case_id"] == case_id and item["tool"].casefold() == method.casefold()
                            for item in attempts)
                coverage.append({"case_id": case_id, "method": method, "recorded_attempts": count})
        sources.append({"experiment_id": identifier, "resolved_directory": str(experiment_dir),
                        "experiment_sha256": sha256(experiment_dir / "experiment.json")})
    missing = [item for item in coverage if item["recorded_attempts"] == 0]
    if missing:
        raise ValueError("restored study has missing declared observations: " + json.dumps(missing))
    if selected == available:
        if (len(attempts) != saved_summary["recorded_attempts"]
                or len(coverage) != saved_summary["expected_case_method_combinations"]
                or sum(item["scored"] for item in attempts) != saved_summary["scored_attempts"]):
            raise ValueError("restored run/score counts disagree with the frozen final summary")
    return {
        "status": "verified", "scope": "Integrity and linkage at relocated local paths; no new external-tool execution or cross-host reproduction claim.",
        "project_root": str(root), "study_id": study_id,
        "selection": "complete saved study" if selected == available else "explicit experiment subset",
        "experiments": sources, "case_count": len({item["case_id"] for item in coverage}),
        "declared_case_method_combinations": len(coverage), "recorded_attempts": len(attempts),
        "scored_attempts": sum(item["scored"] for item in attempts),
        "statuses": dict(Counter(item["status"] for item in attempts)), "missing_combinations": 0,
        "preparation_sha256": sha256(preparation_path), "final_summary_sha256": sha256(summary_path),
        "attempts": attempts,
        "qualification": "Original absolute paths and exports remain unchanged. Autopsy native-case image links may still need to be relinked through Autopsy after restoration.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_root", type=Path, help="extracted SynthDFBench directory containing experiments/ and results/")
    parser.add_argument("--study-id", default="member5-study-20261118")
    parser.add_argument("--experiment-id", action="append", dest="experiment_ids")
    parser.add_argument("--output", type=Path, help="optional NEW JSON report outside original experiment/run trees")
    args = parser.parse_args()
    try:
        result = verify_restored_study(args.project_root, study_id=args.study_id, experiment_ids=args.experiment_ids)
        if args.output:
            output = args.output.resolve()
            root = args.project_root.resolve()
            if output.is_relative_to(root / "experiments") or any(
                output.is_relative_to(root / "results" / item["experiment_id"] / "runs") for item in result["experiments"]
            ):
                raise ValueError("store the verification report outside original experiment and run trees")
            with output.open("x", encoding="utf-8") as stream:
                json.dump(result, stream, indent=2)
                stream.write("\n")
        print(json.dumps({key: value for key, value in result.items() if key != "attempts"}, indent=2))
    except (OSError, ValueError, KeyError, SynthDFBenchError) as error:
        print(f"restore verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
