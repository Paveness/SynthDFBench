"""Consolidated, descriptive study analysis of validated saved observations.

Generation defines coverage. Only published ToolRuns supply observations. Repeated
attempts remain visible and are never treated as independent generated datasets.
"""

from __future__ import annotations

import csv
import hashlib
import html
import json
import platform
import statistics
import textwrap
from collections import Counter, defaultdict
from pathlib import Path

from . import __version__
from .errors import SynthDFBenchError
from .experiments import validate_experiment
from .models import Metrics
from .reports import collect_experiment_report
from .storage import sha256, staged_directory, write_json


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _conditions(source, group, row):
    config, plugins = source.experiment.baseline_config, source.experiment.plugins
    conditions = {
        kind: {**getattr(plugins, kind).model_dump(mode="json"), "options": getattr(config, kind).options}
        for kind in ("generator", "mutator")
    }
    evaluation = row.evaluation
    conditions.update(
        experiment_mode=source.experiment.mode,
        tool={**group.tool.model_dump(mode="json"), "name": group.tool.name.casefold()},
        input_kind=group.input_kind,
        result_processing=group.result_processing,
        evaluator=({**evaluation.evaluator.model_dump(mode="json"),
                    "parameters": evaluation.parameters, "matching_policy": evaluation.matching_policy,
                    "expected_task": evaluation.expected_results.task_id if evaluation.expected_results else None}
                   if evaluation else None),
    )
    if group.input_kind == "evidence":
        conditions["image_builder"] = {
            **plugins.image_builder.model_dump(mode="json"), "options": config.image_builder.options}
    if group.tool.version is None or group.tool.settings is None:
        conditions["unknown_metadata_scope"] = {
            "experiment_sha256": source.experiment_sha256, "run_sha256": row.run_sha256}
    return conditions


def _summary(attempts, conditions):
    buckets = defaultdict(list)
    for attempt in attempts:
        buckets[(attempt["conditions_sha256"], attempt["severity"], attempt["role"])].append(attempt)
    output = []
    for (digest, severity, role), rows in sorted(buckets.items()):
        scored = [row for row in rows if row["f1"] is not None]
        cases = defaultdict(list)
        for row in rows:
            cases[(row["experiment_id"], row["case_id"])].append(row)
        scored_cases = [[row for row in values if row["f1"] is not None] for values in cases.values()]
        scored_cases = [values for values in scored_cases if values]
        micro = (Metrics.from_counts(*[sum(row[key] for row in scored) for key in ("tp", "fp", "fn")])
                 if scored else None)
        condition = conditions[digest]
        tool = condition["tool"]
        entry = {
            "group_id": "GROUP-" + digest[:12].upper(), "conditions_sha256": digest,
            "generator": condition["generator"]["name"], "mutator": condition["mutator"]["name"],
            "tool": tool["name"], "tool_version": tool["version"],
            "input_kind": condition["input_kind"], "result_processing": condition["result_processing"],
            "evaluator": condition["evaluator"]["name"] if condition["evaluator"] else None,
            "expected_task": condition["evaluator"]["expected_task"] if condition["evaluator"] else None,
            "severity": severity, "role": role,
            "experiment_ids": sorted({row["experiment_id"] for row in rows}),
            "seeds": sorted({row["seed"] for row in rows}),
            "recorded_cases": len(cases), "scored_cases": len(scored_cases),
            "recorded_attempts": len(rows), "scored_attempts": len(scored),
            "repeated_attempts": sum(max(0, len(values) - 1) for values in cases.values()),
            "cases_with_repeated_attempts": sum(len(values) > 1 for values in cases.values()),
            "success_attempts": sum(row["status"] == "success" for row in rows),
            "partial_attempts": sum(row["status"] == "partial" for row in rows),
            "failed_attempts": sum(row["status"] == "failed" for row in rows),
            "unscored_attempts": len(rows) - len(scored),
            "micro_precision": micro.precision if micro else None,
            "micro_recall": micro.recall if micro else None,
            "micro_f1": micro.f1 if micro else None,
            "comparison_counts": dict(sorted(Counter(row["comparison"] for row in rows).items())),
        }
        for metric in ("precision", "recall", "f1"):
            values = [row[metric] for row in scored]
            # Averaging each case first stops extra reruns changing its weight.
            per_case = [statistics.mean(row[metric] for row in values) for values in scored_cases]
            entry.update({f"attempt_macro_{metric}": statistics.mean(values) if values else None,
                          f"case_macro_{metric}": statistics.mean(per_case) if per_case else None,
                          f"minimum_{metric}": min(values) if values else None,
                          f"maximum_{metric}": max(values) if values else None})
        output.append(entry)
    return output


def collect_study_analysis(
    experiment_dirs: list[Path], *, results_root: Path = Path("results"),
    runs_dirs: list[Path] | None = None, tool: str | None = None,
    expected_tools: list[str] | None = None,
) -> dict:
    """Validate source cases/runs, retain every attempt and describe missing work.

    expected_tools declares the intended tool-by-case coverage; it creates no
    observations. Without it coverage is reported for any selected recorded tool.
    Each runs_dirs entry, when supplied, corresponds to one experiment directory.
    """
    if not experiment_dirs:
        raise ValueError("provide at least one experiment")
    paths = [Path(path).resolve() for path in experiment_dirs]
    if len(set(paths)) != len(paths):
        raise ValueError("experiment directories must be unique")
    if runs_dirs is not None and len(runs_dirs) != len(paths):
        raise ValueError("runs_dirs must have one directory per experiment")
    if tool is not None and not tool.strip():
        raise ValueError("tool filter must not be empty")
    expected_tools = [name.strip() for name in expected_tools or []]
    if any(not name for name in expected_tools) or len({name.casefold() for name in expected_tools}) != len(expected_tools):
        raise ValueError("expected tool names must be nonempty and unique ignoring case")
    if tool is not None and expected_tools and any(name.casefold() != tool.strip().casefold() for name in expected_tools):
        raise ValueError("expected tools must agree with a single-tool filter")
    snapshots, attempts, coverage, conditions = [], [], [], {}
    seen_experiments = set()
    for index, directory in enumerate(paths):
        experiment = validate_experiment(directory)
        if experiment.experiment_id in seen_experiments:
            raise ValueError("experiment IDs must be unique; duplicate copies would double count observations")
        seen_experiments.add(experiment.experiment_id)
        run_root = (Path(runs_dirs[index]) if runs_dirs is not None else
                    Path(results_root) / experiment.experiment_id / "runs").resolve()
        report = None
        if run_root.exists():
            if not run_root.is_dir() or run_root.is_symlink():
                raise SynthDFBenchError(f"unsafe runs directory: {run_root}")
            try:
                report = collect_experiment_report(directory, runs_dir=run_root, tool=tool,
                                                   report_id="REPORT-STUDY-SNAPSHOT")
            except SynthDFBenchError as error:
                # The collector validates published inputs before reporting no
                # matching observations. All other errors must stop analysis.
                if not str(error).startswith("no matching recorded runs for the selected cases and tool"):
                    raise
        snapshot = {"experiment_directory": str(directory),
                    "experiment_sha256": sha256(directory / "experiment.json"),
                    "experiment": experiment.model_dump(mode="json"),
                    "runs_directory": str(run_root),
                    "report": report.model_dump(mode="json") if report else None}
        snapshots.append(snapshot)
        if report:
            groups = {group.group_id: group for group in report.groups}
            for row in report.rows:
                if row.run is None:
                    continue
                run, evaluation = row.run, row.evaluation
                condition = _conditions(report, groups[row.group_id], row)
                digest = _digest(condition)
                conditions[digest] = condition
                metrics = evaluation.metrics if evaluation else None
                # Keep correction details from the validated source row, without
                # duplicating the effective ToolRun as another observed attempt.
                source_row = row.model_dump(mode="json")
                attribution = {key: value for key, value in source_row.items()
                               if "attribution" in key or "correction" in key}
                correction_chain = getattr(row, "attribution_corrections", [])
                attempts.append({
                    "experiment_id": experiment.experiment_id, "seed": experiment.baseline_config.seed,
                    "case_id": row.case_id, "role": row.role, "severity": row.severity,
                    "generator": experiment.plugins.generator.name, "mutator": experiment.plugins.mutator.name,
                    "run_id": run.run_id, "run_directory": row.run_directory, "run_sha256": row.run_sha256,
                    "tool": run.tool.name, "tool_version": run.tool.version, "tool_settings": run.tool.settings,
                    "input_kind": run.input_kind, "status": run.status,
                    "performed_at": run.performed_at.isoformat() if run.performed_at else None,
                    "result_processing": groups[row.group_id].result_processing,
                    "score_qualification": ("Derived CSV values; raw CSV required quote normalization"
                                            if run.result_processing else "Raw export values"),
                    "scoring_basis": ("Declared mutation-aware expected task" if evaluation and evaluation.expected_results
                                      else "Original semantic ground truth" if evaluation else None),
                    "expected_task": evaluation.expected_results.task_id if evaluation and evaluation.expected_results else None,
                    "conditions_sha256": digest, "group_id": "GROUP-" + digest[:12].upper(),
                    "tp": metrics.true_positives if metrics else None,
                    "fp": metrics.false_positives if metrics else None,
                    "fn": metrics.false_negatives if metrics else None,
                    "precision": metrics.precision if metrics else None, "recall": metrics.recall if metrics else None,
                    "f1": metrics.f1 if metrics else None, "comparison": row.comparison,
                    "control_run_id": row.control_run_id, "f1_change_from_control": row.f1_change_from_control,
                    "error": run.error, "notes": run.notes, "attribution": attribution,
                    "attribution_correction_count": len(correction_chain),
                    "original_input_kind": correction_chain[0].correction.before.input_kind if correction_chain else run.input_kind,
                })
        names = expected_tools or ([tool.strip()] if tool else ["*"])
        for case in experiment.cases:
            for name in names:
                matching = [row for row in attempts if row["experiment_id"] == experiment.experiment_id
                            and row["case_id"] == case.case_id
                            and (name == "*" or row["tool"].casefold() == name.casefold())]
                scored = sum(row["f1"] is not None for row in matching)
                coverage.append({
                    "experiment_id": experiment.experiment_id, "seed": experiment.baseline_config.seed,
                    "generator": experiment.plugins.generator.name, "mutator": experiment.plugins.mutator.name,
                    "case_id": case.case_id, "role": case.role, "severity": case.severity,
                    "expected_tool": name, "recorded_attempts": len(matching), "scored_attempts": scored,
                    "repeated_attempts": max(0, len(matching) - 1),
                    "condition_groups": sorted({row["group_id"] for row in matching}),
                    "success_attempts": sum(row["status"] == "success" for row in matching),
                    "partial_attempts": sum(row["status"] == "partial" for row in matching),
                    "failed_attempts": sum(row["status"] == "failed" for row in matching),
                    "coverage_status": "scored" if scored else "recorded_unscored" if matching else "not_recorded",
                })
    attempts.sort(key=lambda row: (row["experiment_id"], row["severity"], row["tool"].casefold(), row["run_id"]))
    failures = [row for row in attempts if row["status"] in {"partial", "failed"}]
    failure_counts = Counter((row["group_id"], row["severity"], row["status"], row["error"]) for row in failures)
    return {
        "schema_version": "1.0", "framework_version": __version__,
        "analysis_environment": {"python": platform.python_version(), "platform": platform.platform()},
        "selection_policy": "all_recorded_attempts", "tool_filter": tool,
        "expected_tools": expected_tools, "sources": snapshots, "conditions": conditions,
        "attempts": attempts, "coverage": coverage, "summaries": _summary(attempts, conditions),
        "failures": failures,
        "failure_summary": [{"group_id": key[0], "severity": key[1], "status": key[2],
                             "error": key[3], "attempts": count}
                            for key, count in sorted(failure_counts.items())],
        "interpretation": [
            "Only validated published tool-run records are observations. Generated cases without a run are coverage gaps.",
            "All selected attempts are retained. Repeated attempts of one case are not independent generated datasets or new seeds.",
            "Micro metrics pool attempt counts; attempt-macro metrics weight each scored attempt equally. Case-macro metrics first average repeats within each case, then weight scored cases equally.",
            "Failed, unscored and unrecorded outcomes have no numeric score. A scored empty export can be a measured zero.",
            "Condition groups require matching generator/mutator options, tool version/settings, input kind, processing and evaluator/task. Unknown tool metadata never establishes compatible conditions.",
            "F1 measures the declared matching task. Original-value fidelity, active-row extraction, WAL committed-state expectations and deleted-data recovery are different tasks.",
            "Severity is specific to each mutation operator and is not the percentage of lost records. Cross-operator or cross-task scores do not establish a tool ranking.",
            "Saved input_kind and attribution statements describe reported provenance; integrity validation cannot prove what an external GUI examined.",
            "Plots show case-macro observed scores and attempt min/max ranges, not confidence intervals. Missing observations are gaps; no extrapolation is made.",
        ],
    }


def _write_csv(path, rows, *, empty_fields):
    fields = list(rows[0]) if rows else empty_fields
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _canonical(value) if isinstance(value, (dict, list)) else value
                             for key, value in row.items()})


def _cell(value):
    if value is None:
        return "N/A"
    if isinstance(value, float):
        return f"{value:.3f}"
    return html.escape(str(value), quote=False).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_study_markdown(study, plots):
    attempts, coverage = study["attempts"], study["coverage"]
    lines = ["# Consolidated study analysis", "",
             f"Validated experiments: {len(study['sources'])}. Recorded attempts: {len(attempts)}. "
             f"Scored attempts: {sum(row['f1'] is not None for row in attempts)}.", "",
             f"Declared case/tool coverage: {len(coverage)} combinations; "
             f"{sum(row['coverage_status'] == 'not_recorded' for row in coverage)} without a recorded attempt.", "",
             "The complete observations, repeated attempts and missing combinations are preserved in attempts.csv and coverage.csv.", "",
             "## Observed comparison table", "",
             "Each row belongs to its full condition group in study.json. Case macro F1 weights each scored case equally after averaging its repeats. These are descriptive observations.", "",
             "| Group | Tool/version | Mutator | Severity | Cases scored/recorded | Attempts scored/recorded | Repeats | Partial | Failed | Micro P | Micro R | Micro F1 | Case macro F1 |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for row in study["summaries"]:
        values = [row["group_id"], f"{row['tool']} {row['tool_version'] or '(unknown)'}", row["mutator"], row["severity"],
                  f"{row['scored_cases']}/{row['recorded_cases']}", f"{row['scored_attempts']}/{row['recorded_attempts']}",
                  row["repeated_attempts"], row["partial_attempts"], row["failed_attempts"],
                  row["micro_precision"], row["micro_recall"], row["micro_f1"], row["case_macro_f1"]]
        lines.append("| " + " | ".join(_cell(value) for value in values) + " |")
    if not study["summaries"]:
        lines.extend(["", "No selected observations are recorded. No score or curve is available."])
    lines += ["", "## Failure and limitation analysis", "",
              "Exact recorded error descriptions are retained. A failed attempt has no recovery score; partial attempts retain a score only when a valid export was evaluated.", ""]
    for row in study["failure_summary"]:
        lines.append(f"- {_cell(row['group_id'])}, severity {_cell(row['severity'])}, {_cell(row['status'])}: "
                     f"{row['attempts']} attempt(s). {_cell(row['error'])}")
    if not study["failure_summary"]:
        lines.append("No partial or failed attempt is recorded in the selected inputs; this does not establish that all planned tests succeeded.")
    lines += ["", "## Severity profiles", ""]
    if plots:
        for plot in plots:
            lines += [f"![{plot['group_id']} severity profile]({plot['png']})", "",
                      f"[SVG figure]({plot['svg']}). Condition group: {plot['group_id']}.", ""]
    else:
        lines.append("No figures generated; inspect comparison.csv for available scores and coverage.csv for missing observations.")
    lines += ["", "## Interpretation and limitations", "", *["- " + item for item in study["interpretation"]], "",
              "## Input provenance", ""]
    for source in study["sources"]:
        lines.append(f"- {_cell(source['experiment']['experiment_id'])}: experiment.json SHA-256 "
                     f"`{source['experiment_sha256']}`. Source directory: {_cell(source['experiment_directory'])}.")
    return "\n".join(lines) + "\n"


def _plot_study(study, root):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as error:
        raise SynthDFBenchError("severity plots require matplotlib; install the analysis extra or use --no-plots") from error
    plots = []
    study["analysis_environment"]["matplotlib"] = matplotlib.__version__
    matplotlib.rcParams["svg.hashsalt"] = "synthdfbench-study-analysis-v1"
    scored_groups = sorted({row["conditions_sha256"] for row in study["summaries"] if row["scored_attempts"]})
    if not scored_groups:
        return plots
    directory = root / "figures"
    directory.mkdir()
    for digest in scored_groups:
        condition = study["conditions"][digest]
        rows = {row["severity"]: row for row in study["summaries"] if row["conditions_sha256"] == digest}
        declared = set(rows)
        for source in study["sources"]:
            experiment = source["experiment"]
            config = experiment["baseline_config"]
            if all({**experiment["plugins"][kind], "options": config[kind]["options"]} == condition[kind]
                   for kind in ("generator", "mutator")) and experiment["mode"] == condition["experiment_mode"]:
                declared.update(case["severity"] for case in experiment["cases"])
        levels = sorted(declared)
        figure, axis = plt.subplots(figsize=(8.4, 5.3), constrained_layout=True)
        for metric, color in (("precision", "#7454a4"), ("recall", "#2c8c6b"), ("f1", "#2469a8")):
            values = [rows[level][f"case_macro_{metric}"] if level in rows else None for level in levels]
            means = [float("nan") if value is None else value for value in values]
            axis.plot(levels, means, marker="o", label=metric.capitalize(), color=color, linewidth=1.8)
            low = [rows[level][f"minimum_{metric}"] if level in rows and values[index] is not None else float("nan")
                   for index, level in enumerate(levels)]
            high = [rows[level][f"maximum_{metric}"] if level in rows and values[index] is not None else float("nan")
                    for index, level in enumerate(levels)]
            axis.fill_between(levels, low, high, alpha=.10, color=color)
        group_id = "GROUP-" + digest[:12].upper()
        tool = condition["tool"]
        title = textwrap.fill(f"{tool['name']} {tool['version'] or '(unknown version)'} · {condition['mutator']['name']}", width=82)
        axis.set_title(title + f"\n{group_id} · case means; shaded range of recorded attempts", fontsize=10)
        axis.set_xlabel("Configured severity (operator-specific)")
        axis.set_ylabel("Observed score")
        axis.set_ylim(-.04, 1.08)
        axis.set_xticks(levels)
        axis.grid(alpha=.22)
        axis.legend(loc="best")
        for level, row in rows.items():
            if row["case_macro_f1"] is not None:
                axis.annotate(f"n={row['scored_attempts']}, c={row['scored_cases']}",
                              (level, row["case_macro_f1"]), xytext=(0, 8), textcoords="offset points",
                              ha="center", fontsize=7)
        base = {key: value for key, value in condition.items() if key != "evaluator"}
        for level in levels:
            if level in rows and rows[level]["scored_attempts"]:
                continue
            unscored = [attempt for attempt in study["attempts"]
                        if attempt["severity"] == level and attempt["f1"] is None
                        and {key: value for key, value in study["conditions"][attempt["conditions_sha256"]].items()
                             if key != "evaluator"} == base]
            failed = sum(attempt["status"] == "failed" for attempt in unscored)
            detail = f"{failed} failed" if failed == len(unscored) and failed else (
                f"{len(unscored)} unscored" if unscored else "not recorded for task")
            axis.text(level, .035, f"No score\n{detail}", transform=axis.get_xaxis_transform(),
                      ha="center", va="bottom", fontsize=7, color="#555555")
        png, svg = f"figures/{group_id.lower()}.png", f"figures/{group_id.lower()}.svg"
        figure.savefig(root / png, dpi=180, metadata={"Software": "SynthDFBench study analysis"})
        figure.savefig(root / svg, metadata={"Date": None, "Creator": "SynthDFBench study analysis"})
        plt.close(figure)
        plots.append({"group_id": group_id, "conditions_sha256": digest, "png": png, "svg": svg})
    return plots


def analyze_study(
    experiment_dirs: list[Path], *, output_dir: Path, results_root: Path = Path("results"),
    runs_dirs: list[Path] | None = None, tool: str | None = None,
    expected_tools: list[str] | None = None, plots: bool = True,
) -> Path:
    """Publish a fresh analysis directory atomically; preserve existing outputs."""
    study = collect_study_analysis(experiment_dirs, results_root=results_root,
                                   runs_dirs=runs_dirs, tool=tool, expected_tools=expected_tools)
    output_dir = Path(output_dir).resolve()
    for source in study["sources"]:
        if (output_dir.is_relative_to(Path(source["experiment_directory"]))
                or output_dir.is_relative_to(Path(source["runs_directory"]))):
            raise SynthDFBenchError("store study analyses outside generated experiments and recorded runs")
    with staged_directory(output_dir.parent, output_dir.name, kind="study analysis") as (root, destination):
        figures = _plot_study(study, root) if plots else []
        study["figures"] = figures
        write_json(root / "study.json", study)
        for name, key, empty_fields in (
            ("attempts.csv", "attempts", ["experiment_id", "case_id", "run_id", "status", "f1"]),
            ("coverage.csv", "coverage", ["experiment_id", "case_id", "expected_tool", "coverage_status"]),
            ("comparison.csv", "summaries", ["group_id", "severity", "scored_attempts", "micro_f1", "case_macro_f1"]),
            ("failures.csv", "failures", ["experiment_id", "case_id", "run_id", "status", "error"]),
            ("failure_summary.csv", "failure_summary", ["group_id", "severity", "status", "error", "attempts"]),
        ):
            _write_csv(root / name, study[key], empty_fields=empty_fields)
        (root / "report.md").write_text(render_study_markdown(study, figures), encoding="utf-8", newline="\n")
        files = sorted(path for path in root.rglob("*") if path.is_file())
        (root / "checksums.sha256").write_text("".join(
            f"{sha256(path)}  {path.relative_to(root).as_posix()}\n" for path in files), encoding="utf-8", newline="\n")
        # Plotting and serialization can take time. A snapshot must not silently
        # publish after another run/correction is added or archived bytes change.
        current = collect_study_analysis(experiment_dirs, results_root=results_root,
                                         runs_dirs=runs_dirs, tool=tool, expected_tools=expected_tools)

        def stable_sources(value):
            sources = json.loads(_canonical(value["sources"]))
            for source in sources:
                if source["report"] is not None:
                    source["report"].pop("created_at", None)
            return sources

        if stable_sources(study) != stable_sources(current):
            raise SynthDFBenchError("source experiment or recorded attempts changed while building study analysis")
    return destination
