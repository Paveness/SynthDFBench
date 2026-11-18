"""User-facing run interpretation checks with independently constructed CSV fixtures."""
import csv
import importlib.util
import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from test_export_normalization import malformed_export
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.experiments import generate_experiment
from synthdfbench.export_normalization import AUTOPSY_SQLITE_TITLE_QUOTES
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.plugins.registry import default_registry
from synthdfbench.plugins.result_evaluators import GenericCSVEvaluator
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src/synthdfbench/dashboard_assets"
HARNESS = Path(__file__).with_name("dashboard_run_meaning.test.cjs")


class LimitedDiagnosticEvaluator(GenericCSVEvaluator):
    """Store a valid score with only the repeated-key diagnostic available."""

    name = "limited-diagnostic-csv"

    def evaluate(self, ctx, truth, results_path, options):
        result = super().evaluate(ctx, truth, results_path, options)
        return replace(result, diagnostics={"duplicate_result_rows": result.diagnostics["duplicate_result_rows"]})


def check_frontend(scenario, payload=None):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is unavailable for dashboard behavior checks")
    result = subprocess.run(
        [node, str(HARNESS), str(ASSETS), scenario], input=json.dumps(payload or {}),
        encoding="utf-8", capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def dashboard_view(root, experiment_id):
    store = DashboardStore(root)
    view = store.load(experiment_id)
    assert view["run_error"] is None
    return {"view": view, "catalog": store.list_experiments()}


@pytest.fixture(scope="module")
def report_workspace(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("Node.js is unavailable for dashboard behavior checks")
    root = tmp_path_factory.mktemp("meaning")
    exp = generate_experiment(
        RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 8}),
                  mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
        root / "experiments", severities=[.25], experiment_id="EXP-MEANING",
    )
    control = exp / "cases/CASE-MEANING-CONTROL"
    variant = exp / "cases/CASE-MEANING-M001"
    truth = json.loads((control / "ground_truth.json").read_bytes())["records"]
    fields = ["record_id", *truth[0]["fields"]]
    correct = [{"record_id": record["record_id"], **record["fields"]} for record in truth]
    # Separate reasons: omit one identity, alter two fields of another identity,
    # add one unexpected identity, and reuse a correct row's key with different values.
    different = [
        {**correct[1], "title": "synthetic changed title", "visit_count": 999},
        *correct[2:],
        {**correct[2], "record_id": "unknown-test-key"},
        {**correct[3], "title": "synthetic different value under the same key"},
    ]
    wrong_url = "https://scratch.invalid/changed-key"
    wrong_key = [{**correct[0], "url": wrong_url}, *correct[1:]]
    for name, rows in (("control", correct), ("variant", different),
                       ("legacy", different[:-1]), ("header-only", []), ("wrong-url", wrong_key)):
        with (root / (name + ".csv")).open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    registry = default_registry()
    registry.register("evaluator", LimitedDiagnosticEvaluator())

    def save(run_id, case, export, *, version="1", evaluator="generic-csv", options=None,
             input_kind="artifact", status="success", error=None):
        evaluation = None if evaluator is None else PluginSelection(name=evaluator, options=options or {})
        tool = ToolDetails(name="Synthetic fixture reader", version=version,
                           settings={"method": "synthetic CSV fixture"} if version else None)
        return record_tool_run(
            case, RunObservation(tool=tool, status=status, error=error), input_kind=input_kind,
            results_path=root / (export + ".csv") if export else None,
            evaluate=evaluation is not None, evaluator=evaluation,
            output_dir=root / "results/EXP-MEANING/runs", run_id="RUN-" + run_id,
            registry=registry,
        )

    options = {"duplicate_policy": "count-fp"}
    save("CONTROL", control, "control", options=options)
    save("DIFFERENCES", variant, "variant", options=options)
    save("NO-CONTROL", variant, "variant", options=options, input_kind="evidence")
    save("NO-METADATA", variant, "variant", options=options, version=None)
    save("DUP-CONTROL-A", control, "control", options=options, version="2")
    save("DUP-CONTROL-B", control, "control", options=options, version="2")
    save("AMBIGUOUS", variant, "variant", options=options, version="2")
    save("LEGACY", variant, "legacy", evaluator="demo-csv")
    save("FAILED", variant, None, evaluator=None, status="failed", error="Synthetic read error")
    save("UNSCORED", variant, "variant", evaluator=None)
    save("EMPTY-PARTIAL", variant, "header-only", options=options, status="partial", error="Synthetic header-only output")
    save("KEY-ONLY-NO-SAMPLES", variant, "variant", options={
        **options, "match_fields": ["record_id", "url"], "compare_fields": [], "diagnostic_limit": 0,
    })
    save("WRONG-URL", variant, "wrong-url", options={
        "match_fields": ["url"], "compare_fields": ["title", "visit_count", "visited_at"],
    })
    save("LIMITED-ZERO", variant, "legacy", options=options, evaluator=LimitedDiagnosticEvaluator.name)
    save("LIMITED-REPEAT", variant, "variant", options=options, evaluator=LimitedDiagnosticEvaluator.name)

    return {**dashboard_view(root, "EXP-MEANING"), "missing": correct[0]["record_id"],
            "changed": correct[1]["record_id"], "fields": fields,
            "expected_url": correct[0]["url"], "wrong_url": wrong_url}


def test_reopened_saved_runs_explain_match_categories_and_control_status(report_workspace):
    check_frontend("meaning", report_workspace)


def test_value_key_examples_identify_the_key_which_was_missing(report_workspace):
    check_frontend("url-key", report_workspace)


@pytest.mark.parametrize("scenario", ["limited-zero", "limited-repeat"])
def test_partial_diagnostic_does_not_hide_unmatched_totals(report_workspace, scenario):
    check_frontend(scenario, report_workspace)


@pytest.mark.parametrize("scenario", ["manual-save", "prepared-save"])
def test_save_immediately_explains_exact_run(report_workspace, scenario):
    check_frontend(scenario, report_workspace)


@pytest.mark.parametrize("scenario", ["late-verification", "unavailable-verification"])
def test_committed_save_survives_changed_navigation_or_unavailable_verification(report_workspace, scenario):
    check_frontend(scenario, report_workspace)


def test_create_dismisses_only_on_deliberate_backdrop_gesture():
    check_frontend("backdrop")


def test_help_dismisses_on_outside_click_or_tap_and_returns_focus():
    check_frontend("help-backdrop")


@pytest.mark.parametrize("dialog", ["report", "robustness", "record", "extraction"])
def test_workflow_dialog_dismisses_only_on_deliberate_backdrop_gesture(report_workspace, dialog):
    check_frontend(dialog + "-backdrop", report_workspace)


@pytest.mark.parametrize("dialog", ["report", "robustness"])
def test_saved_report_viewer_and_help_both_allow_backdrop_dismissal(report_workspace, dialog):
    check_frontend(dialog + "-viewer", report_workspace)


def test_recording_reopens_while_dismissed_options_are_still_pending(report_workspace):
    check_frontend("record-reopen", report_workspace)


def test_backdrop_dismissal_keeps_accepted_extraction_in_the_background(report_workspace):
    check_frontend("extraction-background", report_workspace)


def test_derived_score_is_for_the_derived_values_and_clean_extraction(tmp_path):
    exp = generate_experiment(RunConfig(generator=PluginSelection(name="sqlite-extraction-fixture")),
                              tmp_path / "experiments", severities=[], mode="extraction", experiment_id="EXP-DERIVED")
    case = exp / "cases/CASE-DERIVED-CONTROL"
    export = tmp_path / "synthetic-unescaped-quotes.csv"
    export.write_bytes(malformed_export())
    record_tool_run(
        case, RunObservation(tool=ToolDetails(name="Synthetic quote fixture"), status="partial",
                             error="Synthetic unescaped title quotes"), results_path=export,
        evaluate=True, evaluator=PluginSelection(name="sqlite-extraction-csv"),
        normalization=AUTOPSY_SQLITE_TITLE_QUOTES, output_dir=tmp_path / "results/EXP-DERIVED/runs",
        run_id="RUN-DERIVED",
    )
    check_frontend("derived", dashboard_view(tmp_path, "EXP-DERIVED"))


def test_wal_score_is_bound_to_the_retained_committed_state(tmp_path_factory):
    if not importlib.util.find_spec("faker"):
        pytest.skip("Install Member 3 dependencies to generate the WAL fixture")
    # Keep SQLite's temporary WAL and sibling journal paths short on Windows.
    tmp_path = tmp_path_factory.mktemp("wal")
    exp = generate_experiment(RunConfig(
        generator=PluginSelection(name="sqlite-chrome-wal", options={"records": 8, "transactions": 4}),
        mutator=PluginSelection(name="sqlite-wal-tail-truncate"),
    ), tmp_path / "experiments", severities=[.5], experiment_id="EXP-WAL")
    case = exp / "cases/CASE-WAL-M001"
    copied = tmp_path / "reader"
    shutil.copytree(case / "artifacts/mutated", copied)
    export = tmp_path / "wal-urls.csv"
    with closing(sqlite3.connect(copied / "history.sqlite")) as connection, export.open("x", newline="", encoding="utf-8") as stream:
        cursor = connection.execute("SELECT id,url,title,visit_count,last_visit_time FROM urls ORDER BY id")
        writer = csv.writer(stream)
        writer.writerow([field[0] for field in cursor.description])
        writer.writerows(cursor)
    record_tool_run(
        case, RunObservation(tool=ToolDetails(name="Scratch Python SQLite WAL readback", version=sqlite3.sqlite_version,
                                             settings={"table": "urls"}), status="success"),
        results_path=export, evaluate=True, evaluator=PluginSelection(name="sqlite-wal-urls-csv"),
        output_dir=tmp_path / "results/EXP-WAL/runs", run_id="RUN-WAL",
    )
    check_frontend("wal", dashboard_view(tmp_path, "EXP-WAL"))


def test_member3_wal_damage_score_uses_original_final_state(tmp_path_factory):
    if not importlib.util.find_spec("faker"):
        pytest.skip("Install Member 3 dependencies to generate the WAL damage fixture")
    tmp_path = tmp_path_factory.mktemp("damage")
    exp = generate_experiment(RunConfig(
        seed=12345,
        generator=PluginSelection(name="sqlite-chrome-wal-damage",
                                  options={"records": 8, "transactions": 4, "workload": "title-updates"}),
        mutator=PluginSelection(name="member3-wal-tail-truncation"),
    ), tmp_path / "experiments", severities=[1.0], experiment_id="EXP-DAMAGE")
    case = exp / "cases/CASE-DAMAGE-M001"
    copied = tmp_path / "reader"
    shutil.copytree(case / "artifacts/mutated", copied)
    export = tmp_path / "damaged-wal-titles.csv"
    with closing(sqlite3.connect(copied / "history.sqlite")) as connection, export.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["record_id", "title"])
        writer.writerows(connection.execute("SELECT id,title FROM urls ORDER BY id"))
    record_tool_run(
        case, RunObservation(tool=ToolDetails(name="Scratch Python SQLite damage readback",
                                             version=sqlite3.sqlite_version, settings={"table": "urls"}), status="success"),
        results_path=export, evaluate=True,
        evaluator=PluginSelection(name="generic-csv", options={"compare_fields": ["title"]}),
        output_dir=tmp_path / "results/EXP-DAMAGE/runs", run_id="RUN-WAL-DAMAGE",
    )
    check_frontend("wal-damage", dashboard_view(tmp_path, "EXP-DAMAGE"))
