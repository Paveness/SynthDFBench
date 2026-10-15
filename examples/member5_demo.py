"""Exercise Member 5 using SQLite SELECT exports, not a forensic-tool benchmark.

All exports come from mutated evidence, never from the semantic answer key.
The optional Member 3 mode may record reader failures on damaged databases.
"""

import argparse
import csv
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.robustness import generate_robustness_report
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


def export_rows(database: Path, output: Path, member3: bool) -> None:
    # Read-only access prevents changing the case. A failure is recorded as a failure.
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        if member3:
            rows = connection.execute(
                "SELECT id, url, title, visit_count, last_visit_time FROM urls ORDER BY id"
            ).fetchall()
            epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
            rows = [(i, url, title, visits, (epoch + timedelta(microseconds=stamp)).isoformat())
                    for i, url, title, visits, stamp in rows]
            columns = ["record_id", "url", "title", "visit_count", "timestamp"]
        else:
            cursor = connection.execute("SELECT * FROM visits ORDER BY record_id")
            columns = [column[0] for column in cursor.description]
            rows = cursor.fetchall()
    with output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("demo-output/member5"))
    parser.add_argument("--member3", action="store_true", help="Use integrated Chrome history and page overwrite")
    args = parser.parse_args()
    root = args.output_dir.resolve()
    root.mkdir(parents=True, exist_ok=False)
    tool = ToolDetails(name="SQLite SELECT reader (integration demo)", version=sqlite3.sqlite_version,
                       settings={"reader": "read-only SELECT", "forensic_recovery_tool": False})
    options = {"timestamp_fields": {"timestamp": {"naive_timezone": "UTC"}}} if args.member3 else {}
    evaluator = PluginSelection(name="generic-csv", options=options)
    experiments, runs_dirs = [], []
    for seed in (42, 43):
        config = RunConfig(seed=seed,
            generator=PluginSelection(name="sqlite-chrome-history" if args.member3 else "sqlite-demo",
                                      options={"records": 1000 if args.member3 else 20}),
            mutator=PluginSelection(name="member3-partial-page-overwrite" if args.member3
                                   else "sqlite-demo-title-bitflip"))
        experiment = generate_experiment(config, root / "experiments", severities=[0.1, 0.3, 0.6],
                                         experiment_id=f"EXP-MEMBER5-{seed}")
        experiments.append(experiment)
        runs = root / "runs" / f"SEED-{seed}"
        runs_dirs.append(runs)
        for index, case in enumerate(validate_experiment(experiment).cases):
            case_dir = experiment / case.case_path
            export = root / f"export-{seed}-{index}.csv"
            try:
                export_rows(experiment / case.artifact_path, export, args.member3)
            except (sqlite3.Error, OverflowError, ValueError, TypeError) as error:
                record_tool_run(case_dir, RunObservation(tool=tool, status="failed", error=str(error),
                    notes="SQLite reader smoke test; not a forensic-tool measurement."),
                    run_id=f"RUN-S{seed}-{index}", output_dir=runs)
            else:
                record_tool_run(case_dir, RunObservation(tool=tool, status="success",
                    notes="SQLite reader smoke test; not a forensic-tool measurement."),
                    results_path=export, evaluate=True, evaluator=evaluator,
                    run_id=f"RUN-S{seed}-{index}", output_dir=runs)
    print(generate_robustness_report(experiments, runs_dirs=runs_dirs,
                                    output_dir=root / "reports", report_id="REPORT-MEMBER5-DEMO"))


if __name__ == "__main__":
    main()
