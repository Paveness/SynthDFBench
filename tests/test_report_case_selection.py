"""Independent case-selection checks; all generated observations are synthetic fixtures."""
from __future__ import annotations

import csv
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from uuid import uuid4

import pytest
from pydantic import ValidationError

import test_reports as existing
from synthdfbench.dashboard import DashboardServer
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_reporting import ReportingConflict, ReportingJobs
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.report_models import ExperimentReport
from synthdfbench.reports import collect_experiment_report, generate_experiment_report
from synthdfbench.robustness import RobustnessReport
from synthdfbench.storage import sha256
from synthdfbench.tool_run_models import ToolDetails

REPOSITORY = Path(__file__).resolve().parents[1]
CONTROL = "CASE-REPORT-CONTROL"
M001 = "CASE-REPORT-M001"
M002 = "CASE-REPORT-M002"
M003 = "CASE-REPORT-M003"
ALL_CASES = [CONTROL, M001, M002, M003]


class Workspace(unittest.TestCase):
    case = existing.ReportTests.case
    record = existing.ReportTests.record
    all_runs = existing.ReportTests.all_runs
    collect = existing.ReportTests.collect
    generate = existing.ReportTests.generate
    hashes = existing.ReportTests.hashes

    def setUp(self):
        existing.ReportTests.setUp(self)
        self.tool = ToolDetails(name="Synthetic case reader", version="1", settings={"fixture": True})


@pytest.fixture
def workspace():
    fixture = Workspace()
    fixture.setUp()
    try:
        yield fixture
    finally:
        fixture.doCleanups()


def wait_done(jobs, request_id=None):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = jobs.latest(request_id)
        if result and result["status"] != "running":
            return result
        time.sleep(.01)
    raise AssertionError("The synthetic report job did not finish")


def request(**changes):
    return {"request_id": str(uuid4()), "experiment_key": "EXP-REPORT", **changes}


def check_integrity(root):
    for line in (root / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        expected, name = line.split("  ", 1)
        assert sha256(root / name) == expected


def make_legacy_report(ws, version):
    """Author the old raw field set explicitly, without new report serialization."""
    ws.all_runs()
    experiment = json.loads((ws.experiment / "experiment.json").read_text(encoding="utf-8"))
    records = {}
    for path in ws.runs.glob("*/run.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        records[record["case"]["case_id"]] = (path.parent, record)
    control_id = records[CONTROL][1]["run_id"]
    rows = []
    for case in experiment["cases"]:
        directory, run = records[case["case_id"]]
        evaluation = json.loads((directory / run["evaluation"]["path"]).read_text(encoding="utf-8"))
        rows.append({
            "group_id": "GROUP-001", "case_id": case["case_id"], "role": case["role"],
            "severity": case["severity"], "status": run["status"],
            "run_directory": str(directory), "run_sha256": sha256(directory / "run.json"),
            "run": run, "evaluation": evaluation, "control_run_id": control_id,
            "f1_change_from_control": round(run["metrics"]["f1"] - 1.0, 12),
            "comparison": "matched_control",
        })
    report_id = "REPORT-LEGACY-" + version.replace(".", "")
    document = {
        "schema_version": version, "report_id": report_id,
        "created_at": "2026-01-01T00:00:00Z", "framework_version": "0.1.0",
        "experiment_directory": str(ws.experiment),
        "experiment_sha256": sha256(ws.experiment / "experiment.json"),
        "experiment": experiment, "runs_directory": str(ws.runs), "tool_filter": None,
        "selection_policy": "all_recorded_attempts",
        "groups": [{"group_id": "GROUP-001", "tool": records[CONTROL][1]["tool"],
                    "input_kind": "artifact", "result_processing": None}],
        "rows": rows, "interpretation": ["Explicit synthetic legacy all-case fixture."],
    }
    folder = ws.root / "results/EXP-REPORT/reports" / report_id
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
    (folder / "report.md").write_text("Synthetic legacy all-case snapshot.\n", encoding="utf-8")
    (folder / "report.csv").write_text("legacy_fixture\ntrue\n", encoding="utf-8")
    (folder / "checksums.sha256").write_text(
        "".join(f"{sha256(folder / name)}  {name}\n"
                for name in ("report.csv", "report.json", "report.md")),
        encoding="utf-8", newline="\n",
    )
    return folder, document


def test_omitted_case_filter_preserves_all_case_metrics_and_coverage(workspace):
    ws = workspace
    ws.all_runs()
    result = ws.collect()
    assert result.schema_version == "1.2"
    assert result.case_filter is None
    assert [row.case_id for row in result.rows] == ALL_CASES
    assert [row.evaluation.metrics.f1 for row in result.rows] == [1, .9, .8, .6]
    assert [row.f1_change_from_control for row in result.rows] == [0, -.1, -.2, -.4]


@pytest.mark.parametrize("chosen,canonical", [
    ([CONTROL], [CONTROL]),
    ([M001], [M001]),
    ([M003, M001, CONTROL], [CONTROL, M001, M003]),
    ([M003, M002, M001, CONTROL], ALL_CASES),
])
def test_explicit_subsets_have_only_selected_rows_in_experiment_order(workspace, chosen, canonical):
    ws = workspace
    ws.all_runs()
    result = ws.collect(case_ids=chosen)
    assert result.case_filter == canonical
    assert [row.case_id for row in result.rows] == canonical
    assert [case.case_id for case in result.experiment.cases] == ALL_CASES
    assert result.experiment_sha256 == sha256(ws.experiment / "experiment.json")
    if CONTROL not in canonical:
        assert all(row.control_run_id is None and row.f1_change_from_control is None
                   and row.comparison == "no_matching_scored_control" for row in result.rows)
        assert any("CONTROL" in note and "not selected" in note for note in result.interpretation)


def test_repeated_selected_attempts_are_retained_and_outside_control_is_never_used(workspace):
    ws = workspace
    ws.record("CONTROL")
    ws.record("M001")
    ws.record("M001", suffix="RETRY", status="failed")
    result = ws.collect(case_ids=[M001])
    assert [row.run.run_id for row in result.rows] == ["RUN-M001-001", "RUN-M001-RETRY"]
    assert [row.status for row in result.rows] == ["success", "failed"]
    assert result.rows[0].evaluation.metrics.f1 == .9
    assert result.rows[1].evaluation is None
    assert all(row.control_run_id is None and row.f1_change_from_control is None for row in result.rows)


@pytest.mark.parametrize("status,scored,empty,expected_score", [
    ("failed", False, False, None),
    ("success", False, False, None),
    ("partial", True, True, 0),
])
def test_failed_unscored_and_genuine_zero_selected_reports_remain_distinct(
        workspace, status, scored, empty, expected_score):
    ws = workspace
    ws.record("CONTROL")
    ws.record("M001", status=status, scored=scored, empty=empty)
    result = ws.collect(case_ids=[M001])
    assert len(result.rows) == 1
    row = result.rows[0]
    assert row.status == status
    assert (row.evaluation.metrics.f1 if row.evaluation else None) == expected_score


def test_selected_missing_case_gets_a_missing_row_but_deselected_cases_do_not(workspace):
    ws = workspace
    ws.record("CONTROL")
    result = ws.collect(case_ids=[M003, CONTROL])
    assert [row.case_id for row in result.rows] == [CONTROL, M003]
    assert [row.status for row in result.rows] == ["success", "not_recorded"]
    assert result.rows[1].run is None and result.rows[1].evaluation is None
    assert result.rows[1].f1_change_from_control is None


def test_entirely_unrecorded_case_selection_is_rejected_without_publication(workspace):
    ws = workspace
    ws.record("CONTROL")
    with pytest.raises((ValueError, SynthDFBenchError), match="matching"):
        ws.generate(case_ids=[M003])
    assert not ws.output.exists()


@pytest.mark.parametrize("selection", [
    [], [M001, M001], ["CASE-UNKNOWN"], ["CASE-FOREIGN-CONTROL"], ["../other"],
    M001, 123, True, {}, [None], [5], (M001,),
])
def test_invalid_case_selection_never_falls_back_to_all_cases(workspace, selection):
    ws = workspace
    ws.record("CONTROL")
    with pytest.raises((ValueError, SynthDFBenchError)):
        ws.collect(case_ids=selection)


def test_tool_filter_intersects_cases_and_keeps_versions_separate(workspace):
    ws = workspace
    ws.record("CONTROL")
    ws.record("M001")
    ws.record("M001", suffix="V2", tool=ToolDetails(
        name="Synthetic case reader", version="2", settings={"fixture": True}))
    ws.record("M001", suffix="OTHER", tool=ToolDetails(
        name="Other synthetic reader", version="1", settings={"fixture": True}))
    result = ws.collect(case_ids=[M001, M002], tool="SYNTHETIC CASE READER")
    assert len(result.groups) == 2
    assert {group.tool.version for group in result.groups} == {"1", "2"}
    assert {row.case_id for row in result.rows} == {M001, M002}
    assert sum(row.run is not None for row in result.rows) == 2
    assert sum(row.status == "not_recorded" for row in result.rows) == 2
    assert all(row.control_run_id is None for row in result.rows)


def test_case_and_tool_with_no_matching_attempt_is_rejected(workspace):
    ws = workspace
    ws.record("CONTROL")
    ws.record("M001", tool=ToolDetails(name="Another synthetic reader", version="1", settings={}))
    with pytest.raises((ValueError, SynthDFBenchError), match="matching"):
        ws.collect(case_ids=[M001], tool=ws.tool.name)


def test_tampered_deselected_run_is_still_rejected(workspace):
    ws = workspace
    ws.record("CONTROL")
    outside = ws.record("M001")
    (outside / "run.sha256").write_text("bad checksum", encoding="utf-8")
    with pytest.raises(SynthDFBenchError, match="disagrees"):
        ws.collect(case_ids=[CONTROL])


def test_foreign_deselected_run_cannot_be_hidden_by_filter(workspace):
    ws = workspace
    ws.record("CONTROL")
    outside = ws.record("M001")
    path = outside / "run.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["experiment"]["experiment_id"] = "EXP-FOREIGN"
    path.write_text(json.dumps(raw), encoding="utf-8")
    (outside / "run.sha256").write_text(f"{sha256(path)}  run.json\n", encoding="utf-8")
    with pytest.raises(SynthDFBenchError, match="does not belong"):
        ws.collect(case_ids=[CONTROL])


def test_duplicate_deselected_run_ids_cannot_be_hidden(workspace):
    ws = workspace
    outside = ws.record("CONTROL")
    ws.record("M001")
    shutil.copytree(outside, ws.runs / "copied-run")
    with pytest.raises(SynthDFBenchError, match="duplicate run"):
        ws.collect(case_ids=[M001])


def test_filtered_model_rejects_an_excluded_row(workspace):
    ws = workspace
    ws.all_runs()
    full = ws.collect().model_dump(mode="json")
    full["case_filter"] = [CONTROL]
    with pytest.raises(ValidationError):
        ExperimentReport.model_validate(full)


def test_filtered_model_requires_every_selected_case_in_every_group(workspace):
    ws = workspace
    ws.all_runs()
    raw = ws.collect(case_ids=[CONTROL, M001]).model_dump(mode="json")
    raw["rows"] = raw["rows"][:1]
    with pytest.raises(ValidationError):
        ExperimentReport.model_validate(raw)


def test_filtered_model_cannot_reference_a_hidden_control(workspace):
    ws = workspace
    ws.all_runs()
    raw = ws.collect(case_ids=[M001]).model_dump(mode="json")
    row = raw["rows"][0]
    row.update(comparison="matched_control", control_run_id="RUN-CONTROL-001",
               f1_change_from_control=-.1)
    with pytest.raises(ValidationError, match="control"):
        ExperimentReport.model_validate(raw)


@pytest.mark.parametrize("selection", [[], [M001, M001], ["CASE-UNKNOWN"]])
def test_filtered_saved_contract_rejects_invalid_selection(workspace, selection):
    ws = workspace
    ws.all_runs()
    raw = ws.collect(case_ids=[M001]).model_dump(mode="json")
    raw["case_filter"] = selection
    with pytest.raises(ValidationError):
        ExperimentReport.model_validate(raw)


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_explicit_legacy_raw_reports_are_readable_all_case_and_never_rewritten(workspace, version):
    ws = workspace
    folder, raw = make_legacy_report(ws, version)
    assert "case_filter" not in raw
    before = ws.hashes(folder)
    store = DashboardStore(ws.root)
    result = store.read_saved_report("EXP-REPORT", folder.name)
    assert result.schema_version == version and result.case_filter is None
    assert [row.case_id for row in result.rows] == ALL_CASES
    assert store.load("EXP-REPORT")["saved_reports"][0]["status"] == "current"
    assert ws.hashes(folder) == before
    raw["case_filter"] = ALL_CASES
    with pytest.raises(ValidationError, match="1.2"):
        ExperimentReport.model_validate(raw)


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_legacy_all_case_snapshot_changes_for_any_new_case_attempt(workspace, version):
    ws = workspace
    folder, _ = make_legacy_report(ws, version)
    before = ws.hashes(folder)
    ws.record("M003", suffix="AGAIN")
    saved = DashboardStore(ws.root).load("EXP-REPORT")["saved_reports"]
    assert saved[0]["status"] == "snapshot"
    assert ws.hashes(folder) == before


def test_new_report_formats_have_visible_scope_and_unchanged_full_manifest(workspace):
    ws = workspace
    ws.all_runs()
    before = (ws.hashes(ws.experiment), ws.hashes(ws.runs))
    folder = ws.generate(case_ids=[M001, CONTROL])
    raw = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert raw["schema_version"] == "1.2" and raw["case_filter"] == [CONTROL, M001]
    assert raw["experiment"] == json.loads((ws.experiment / "experiment.json").read_text(encoding="utf-8"))
    assert {row["case_id"] for row in raw["rows"]} == {CONTROL, M001}
    markdown = (folder / "report.md").read_text(encoding="utf-8")
    assert "Selected cases: 2 of 4" in markdown
    assert CONTROL in markdown and M001 in markdown
    assert M002 not in markdown and M003 not in markdown
    with (folder / "report.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert all(json.loads(row["case_filter_json"]) == [CONTROL, M001]
               and row["selected_case_count"] == "2" and row["total_case_count"] == "4"
               for row in rows)
    assert {row["case_id"] for row in rows} == {CONTROL, M001}
    check_integrity(folder)
    assert (ws.hashes(ws.experiment), ws.hashes(ws.runs)) == before


def test_subset_freshness_ignores_unselected_additions_but_detects_selected_additions(workspace):
    ws = workspace
    ws.all_runs()
    output = ws.root / "results/EXP-REPORT/reports"
    folder = ws.generate(case_ids=[CONTROL, M001], output_dir=output, report_id="REPORT-SUBSET")
    before = ws.hashes(folder)
    store = DashboardStore(ws.root)
    assert store.load("EXP-REPORT")["saved_reports"][0]["status"] == "current"
    ws.record("M002", suffix="OUTSIDE")
    assert store.load("EXP-REPORT")["saved_reports"][0]["status"] == "current"
    ws.record("M001", suffix="INCLUDED")
    assert store.load("EXP-REPORT")["saved_reports"][0]["status"] == "snapshot"
    assert ws.hashes(folder) == before


def test_subset_freshness_ignores_new_attempt_for_excluded_tool(workspace):
    ws = workspace
    ws.all_runs()
    output = ws.root / "results/EXP-REPORT/reports"
    folder = ws.generate(case_ids=[M001], tool=ws.tool.name, output_dir=output)
    before = ws.hashes(folder)
    ws.record("M001", suffix="OTHER", tool=ToolDetails(
        name="Another synthetic reader", version="1", settings={}))
    saved = DashboardStore(ws.root).load("EXP-REPORT")["saved_reports"]
    assert saved[0]["status"] == "current"
    assert ws.hashes(folder) == before


def test_filter_cannot_hide_invalid_other_run_when_checking_freshness(workspace):
    ws = workspace
    ws.all_runs()
    folder = ws.generate(case_ids=[CONTROL], output_dir=ws.root / "results/EXP-REPORT/reports")
    (ws.runs / "RUN-M003-001/run.sha256").write_text("bad checksum", encoding="utf-8")
    state = DashboardStore(ws.root).load("EXP-REPORT")
    assert state["run_error"] and state["saved_reports"][0]["status"] == "snapshot"
    assert folder.is_dir()


def test_report_options_count_cases_and_each_tool_without_losing_unrecorded_cases(workspace):
    ws = workspace
    ws.record("CONTROL")
    ws.record("CONTROL", suffix="OTHER", tool=ToolDetails(
        name="Other synthetic reader", version="1", settings={}))
    ws.record("M001")
    ws.record("M001", suffix="FAIL", status="failed")
    jobs = ReportingJobs(DashboardStore(ws.root))
    try:
        options = jobs.options("EXP-REPORT")
    finally:
        jobs.close()
    assert options["mode"] == "corruption" and options["case_count"] == 4
    cases = {case["case_id"]: case for case in options["cases"]}
    assert list(cases) == ALL_CASES
    assert (cases[CONTROL]["attempts"], cases[CONTROL]["scored"]) == (2, 2)
    assert (cases[M001]["attempts"], cases[M001]["scored"]) == (2, 1)
    assert (cases[M002]["attempts"], cases[M002]["scored"]) == (0, 0)
    assert cases[CONTROL]["role"] == "control" and cases[M001]["role"] == "corrupted"
    tools = {tool["name"]: tool for tool in cases[M001]["tools"]}
    assert tools[ws.tool.name]["attempts"] == 2 and tools[ws.tool.name]["scored"] == 1
    assert tools["Other synthetic reader"]["attempts"] == 0


@pytest.mark.parametrize("selection", [[], [M001, M001], ["CASE-FOREIGN-CONTROL"], M001, [None]])
def test_reporting_request_rejects_invalid_case_ids_before_scheduling(workspace, selection):
    ws = workspace
    ws.record("CONTROL")
    jobs = ReportingJobs(DashboardStore(ws.root))
    try:
        with pytest.raises((ValueError, SynthDFBenchError)):
            jobs.start(request(case_ids=selection))
        assert jobs.latest() is None
    finally:
        jobs.close()
    assert not (ws.root / "results/EXP-REPORT/reports").exists()


def test_reporting_request_passes_selection_to_core_and_retry_is_order_insensitive(workspace):
    ws = workspace
    ws.all_runs()
    jobs = ReportingJobs(DashboardStore(ws.root))
    payload = request(case_ids=[M001, CONTROL], report_id="REPORT-RETRY")
    try:
        jobs.start(payload)
        result = wait_done(jobs)
        assert result["status"] == "succeeded", result
        jobs.start({**payload, "case_ids": [CONTROL, M001]})
        assert jobs.latest()["report_id"] == result["report_id"]
        with pytest.raises(ReportingConflict):
            jobs.start({**payload, "case_ids": [M001]})
        folder = Path(result["directory"])
        report = DashboardStore(ws.root).read_saved_report("EXP-REPORT", folder.name)
        assert report.case_filter == [CONTROL, M001]
        assert [row.case_id for row in report.rows] == [CONTROL, M001]
        assert len(list(folder.parent.glob("REPORT-*"))) == 1
    finally:
        jobs.close()


def test_cli_repeatable_case_option_and_invalid_selection_publish_only_requested_scope(workspace):
    ws = workspace
    ws.all_runs()
    env = dict(os.environ, PYTHONPATH=str(REPOSITORY / "src"))
    argv = [sys.executable, "-B", "-m", "synthdfbench", "report-experiment", str(ws.experiment),
            "--runs-dir", str(ws.runs), "--report-id", "REPORT-CLI-CASES",
            "--case-id", M001, "--case-id", CONTROL]
    result = subprocess.run(argv, cwd=ws.root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    folder = Path(result.stdout.strip())
    raw = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert raw["case_filter"] == [CONTROL, M001]
    assert {row["case_id"] for row in raw["rows"]} == {CONTROL, M001}
    before = ws.hashes(folder)
    again = subprocess.run(argv, cwd=ws.root, env=env, capture_output=True, text=True)
    assert again.returncode == 1 and "Traceback" not in again.stderr
    assert ws.hashes(folder) == before
    wrong = [*argv[:], "--case-id", "CASE-FOREIGN-CONTROL"]
    wrong[wrong.index("REPORT-CLI-CASES")] = "REPORT-CLI-INVALID"
    invalid = subprocess.run(wrong, cwd=ws.root, env=env, capture_output=True, text=True)
    assert invalid.returncode == 1 and "Traceback" not in invalid.stderr
    assert not (folder.parent / "REPORT-CLI-INVALID").exists()


def test_updated_schema_snapshots_include_selection_and_new_robustness_version(workspace):
    ws = workspace
    ws.all_runs()
    report = ws.collect()
    experiment_schema = json.loads((REPOSITORY / "schemas/experiment_report.schema.json").read_text(encoding="utf-8"))
    robustness_schema = json.loads((REPOSITORY / "schemas/robustness_report.schema.json").read_text(encoding="utf-8"))
    assert "case_filter" in experiment_schema["properties"]
    assert experiment_schema["properties"]["schema_version"]["default"] == "1.2"
    assert robustness_schema["properties"]["schema_version"]["default"] == "1.2"
    document = {
        "schema_version": "1.2", "report_id": "REPORT-SYNTHETIC-ROBUST",
        "created_at": "2026-01-01T00:00:00Z", "framework_version": "0.1.0",
        "tool_filter": None, "selection_policy": "all_recorded_attempts", "seeds": [1],
        "sources": [report.model_dump(mode="json")], "summaries": [], "interpretation": [],
    }
    assert RobustnessReport.model_validate(document).schema_version == "1.2"


@pytest.fixture
def http_server(workspace):
    ws = workspace
    server = DashboardServer(DashboardStore(ws.root))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield ws, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def http(server, path, *, method="GET", body=None):
    headers = {"X-Dashboard-Token": server.token}
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_http_case_membership_preview_submission_and_saved_scope(http_server):
    ws, server = http_server
    ws.record("CONTROL")
    ws.record("M001")
    status, body = http(server, "/api/report-options?key=EXP-REPORT")
    assert status == 200
    options = json.loads(body)
    assert [case["case_id"] for case in options["cases"]] == ALL_CASES
    for bad in [[], [M001, M001], ["CASE-FOREIGN-CONTROL"]]:
        status, _ = http(server, "/api/generate-report", method="POST",
                         body=json.dumps(request(case_ids=bad)))
        assert status == 400
    assert server.reporting.latest() is None
    payload = request(case_ids=[M001], report_id="REPORT-HTTP-CASES")
    status, _ = http(server, "/api/generate-report", method="POST", body=json.dumps(payload))
    assert status == 202
    result = wait_done(server.reporting)
    assert result["status"] == "succeeded", result
    status, body = http(server, "/api/report?key=EXP-REPORT&report=REPORT-HTTP-CASES")
    assert status == 200
    report = json.loads(body)
    assert report["case_filter"] == [M001]
    assert [row["case_id"] for row in report["rows"]] == [M001]
    assert report["rows"][0]["control_run_id"] is None
    assert report["rows"][0]["f1_change_from_control"] is None


NODE_HARNESS = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const plain=value=>JSON.parse(JSON.stringify(value));
const deferred=()=>{let resolve,reject;const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});return {promise,resolve,reject};};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
class Element {
 constructor(tag='div',id=''){this.tagName=tag.toUpperCase();this.id=id;this.value='';this.textContent='';this.checked=false;this.hidden=false;this.disabled=false;this.open=false;this.children=[];this.events={};this.attributes={};}
 addEventListener(name,action){(this.events[name] ||= []).push(action);}
 async fire(name){for(const action of this.events[name]||[])await action({target:this,preventDefault(){}});}
 setAttribute(name,value){this.attributes[name]=value;}
 append(...nodes){this.children.push(...nodes);}
 prepend(...nodes){this.children.unshift(...nodes);}
 replaceChildren(...nodes){this.children=[...nodes];if(this.tagName==='SELECT')this.value=nodes[0]?.value||'';}
 get firstChild(){return this.children[0];}
 reportValidity(){return true;}
 showModal(){this.open=true;}
 close(){this.open=false;for(const action of this.events.close||[])action({target:this});}
 reset(){this.onReset?.();}
}
function harness(filename,initialRoute=async()=>null){
 const nodes=new Map(),calls=[],navigated=[],notices=[],opened=[];
 const get=id=>{if(!nodes.has(id))nodes.set(id,new Element(id==='report-tool'?'select':'div',id));return nodes.get(id);};
 const el=(tag,cls='',text='')=>{const node=new Element(tag);node.className=cls;node.textContent=text;return node;};
 let route=initialRoute,serial=0;
 const context={window:{},document:{createElement:tag=>new Element(tag)},console,Date,Intl,URL,
  state:{key:'EXP-A',data:null},$:get,el,add:(node,...children)=>{node.append(...children);return node;},
  button:(text,action)=>{const node=el('button','',text);node.addEventListener('click',action);return node;},
  crypto:{randomUUID:()=>'00000000-0000-4000-8000-'+String(++serial).padStart(12,'0')},
  setTimeout:()=>1,clearTimeout:()=>{},
  notice:message=>notices.push(message),
  api:async(path,body)=>{calls.push({path,body:body?plain(body):null});return route(path,body);},
  selectExperiment:async key=>{navigated.push(key);context.state.key=key;},
  openReport:async(...args)=>opened.push(args),
 };
 get('report-form').onReset=()=>{get('report-tool').value='';get('new-report-id').value='';};
 vm.createContext(context);vm.runInContext(fs.readFileSync(filename,'utf8'),context,{filename});
 return {context,get,calls,navigated,notices,opened,setRoute:value=>route=value};
}
function choices(key='EXP-A'){
 const prefix=key.slice(4),reader='Synthetic reader',other='Other reader';
 return {key,experiment_id:key,case_count:3,mode:'corruption',attempts:4,scored:3,
  blocked_reason:null,output_directory:'results/'+key+'/reports',
  tools:[{name:reader,attempts:3,scored:2},{name:other,attempts:1,scored:1}],
  cases:[
   {case_id:'CASE-'+prefix+'-CONTROL',role:'control',severity:0,attempts:1,scored:1,tools:[{name:reader,attempts:1,scored:1},{name:other,attempts:0,scored:0}]},
   {case_id:'CASE-'+prefix+'-M001',role:'corrupted',severity:.25,attempts:2,scored:1,tools:[{name:reader,attempts:2,scored:1},{name:other,attempts:0,scored:0}]},
   {case_id:'CASE-'+prefix+'-M002',role:'corrupted',severity:.5,attempts:1,scored:1,tools:[{name:reader,attempts:0,scored:0},{name:other,attempts:1,scored:1}]},
  ]};
}
const inputs=h=>h.get('report-cases').children.map(label=>label.children.find(node=>node.type==='checkbox'));
const ids=h=>inputs(h).map(input=>input.attributes['aria-label'].replace(/^Include /,''));
const box=(h,id)=>inputs(h).find(input=>input.attributes['aria-label']==='Include '+id);
const activeJob=payload=>({request_id:payload.request_id,key:payload.experiment_key,report_id:'REPORT-SYNTHETIC',status:'running',message:'Synthetic running'});
function routeChoices(h){h.setRoute(async(path,payload)=>path.startsWith('/api/report-options')?choices(new URL(path,'http://local').searchParams.get('key')):path==='/api/generate-report'?activeJob(payload):null);}
"""


def run_reporting_frontend(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable for bounded synthetic DOM behavior checks")
    code = NODE_HARNESS + "\n(async()=>{\n" + script + "\n})().catch(error=>{console.error(error);process.exitCode=1;});"
    result = subprocess.run([node, "-e", code, str(REPOSITORY / "src/synthdfbench/dashboard_assets/reporting.js")],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_frontend_defaults_all_clear_selection_and_selected_counts():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();routeChoices(h);
await h.context.window.openReportForm('EXP-A');
assert.deepEqual(ids(h),['CASE-A-CONTROL','CASE-A-M001','CASE-A-M002']);
assert.ok(inputs(h).every(input=>input.checked));
assert.match(h.get('report-summary').textContent,/3 of 3 cases selected; 4 matching recorded attempt\(s\), including 3 scored/);
assert.equal(h.get('submit-report').disabled,false);
assert.equal(h.get('report-control-warning').hidden,true);
await h.get('report-clear-selection').fire('click');
assert.ok(inputs(h).every(input=>!input.checked));
assert.equal(h.get('submit-report').disabled,true);
assert.match(h.get('report-selection-help').textContent,/at least one/);
await h.get('report-form').fire('submit');
assert.equal(h.calls.filter(call=>call.path==='/api/generate-report').length,0);
box(h,'CASE-A-M001').checked=true;await box(h,'CASE-A-M001').fire('change');
assert.match(h.get('report-summary').textContent,/1 of 3 cases selected; 2 matching recorded attempt\(s\), including 1 scored/);
assert.equal(h.get('submit-report').disabled,false);
assert.equal(h.get('report-control-warning').hidden,false);
assert.match(h.get('report-control-warning').textContent,/CONTROL.*not selected/);
await h.get('report-select-all').fire('click');
assert.ok(inputs(h).every(input=>input.checked));
assert.equal(h.get('report-control-warning').hidden,true);
""")


def test_frontend_tool_intersection_preserves_case_choices_and_blocks_zero_matching_attempts():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();routeChoices(h);
await h.context.window.openReportForm('EXP-A');
await h.get('report-clear-selection').fire('click');
box(h,'CASE-A-M001').checked=true;await box(h,'CASE-A-M001').fire('change');
h.get('report-tool').value='Other reader';await h.get('report-tool').fire('change');
assert.ok(box(h,'CASE-A-M001').checked);
assert.equal(h.get('submit-report').disabled,true);
assert.match(h.get('report-summary').textContent,/1 of 3 cases selected; 0 matching recorded/);
assert.match(h.get('report-selection-help').textContent,/No recorded attempts match/);
box(h,'CASE-A-M002').checked=true;await box(h,'CASE-A-M002').fire('change');
assert.ok(box(h,'CASE-A-M001').checked&&box(h,'CASE-A-M002').checked);
assert.equal(h.get('submit-report').disabled,false);
assert.match(h.get('report-summary').textContent,/2 of 3 cases selected; 1 matching recorded attempt\(s\), including 1 scored/);
""")


def test_frontend_submission_uses_captured_experiment_and_exact_selected_case_ids():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();routeChoices(h);
await h.context.window.openReportForm('EXP-A');
await h.get('report-clear-selection').fire('click');
box(h,'CASE-A-M001').checked=true;await box(h,'CASE-A-M001').fire('change');
h.context.state.key='EXP-NAVIGATED';
await h.get('report-form').fire('submit');
const sent=h.calls.find(call=>call.path==='/api/generate-report');
assert.equal(sent.body.experiment_key,'EXP-A');
assert.deepEqual(sent.body.case_ids,['CASE-A-M001']);
assert.equal(h.get('report-fields').disabled,true);
""")


def test_frontend_reopening_resets_all_cases_and_late_options_cannot_replace_new_context():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();const a=deferred(),b=deferred();
h.setRoute(async path=>path.startsWith('/api/report-options')?(path.includes('EXP-A')?a.promise:b.promise):null);
const openingA=h.context.window.openReportForm('EXP-A');
assert.equal(h.get('submit-report').disabled,true);
h.get('report-dialog').close();
const openingB=h.context.window.openReportForm('EXP-B');
assert.equal(inputs(h).length,0);
b.resolve(choices('EXP-B'));await openingB;
a.resolve(choices('EXP-A'));await openingA;
assert.equal(h.get('report-experiment').textContent,'EXP-B');
assert.deepEqual(ids(h),['CASE-B-CONTROL','CASE-B-M001','CASE-B-M002']);
assert.ok(inputs(h).every(input=>input.checked));
await h.get('report-clear-selection').fire('click');
h.get('report-dialog').close();routeChoices(h);
await h.context.window.openReportForm('EXP-A');
assert.ok(inputs(h).every(input=>input.checked));
assert.deepEqual(ids(h),['CASE-A-CONTROL','CASE-A-M001','CASE-A-M002']);
""")


def test_frontend_mismatched_or_closed_options_do_not_enable_submission():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();
h.setRoute(async path=>path.startsWith('/api/report-options')?choices('EXP-FOREIGN'):null);
await h.context.window.openReportForm('EXP-A');
assert.equal(inputs(h).length,0);
assert.equal(h.get('submit-report').disabled,true);
assert.match(h.get('report-error').textContent,/do not belong/);
h.get('report-dialog').close();const late=deferred();
h.setRoute(async path=>path.startsWith('/api/report-options')?late.promise:null);
const opening=h.context.window.openReportForm('EXP-A');h.get('report-dialog').close();
late.resolve(choices('EXP-A'));await opening;
assert.equal(inputs(h).length,0);
assert.equal(h.get('submit-report').disabled,true);
""")


def test_frontend_uncertain_retry_uses_cached_payload_and_does_not_replace_context():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();let posts=0;
h.setRoute(async(path,payload)=>{
 if(path.startsWith('/api/report-options'))return choices(new URL(path,'http://local').searchParams.get('key'));
 if(path==='/api/generate-report'){if(++posts===1){const error=Error('Synthetic connection loss');error.status=503;throw error;}return activeJob(payload);}
 return null;
});
await h.context.window.openReportForm('EXP-A');
await h.get('report-clear-selection').fire('click');
box(h,'CASE-A-M001').checked=true;await box(h,'CASE-A-M001').fire('change');
h.get('new-report-id').value='REPORT-ORIGINAL';
await h.get('report-form').fire('submit');
assert.equal(h.get('submit-report').textContent,'Retry same report request');
assert.equal(h.get('report-fields').disabled,true);
const original=h.calls.find(call=>call.path==='/api/generate-report').body;
h.get('new-report-id').value='REPORT-CHANGED';
box(h,'CASE-A-CONTROL').checked=true;
h.get('report-dialog').close();await h.context.window.openReportForm('EXP-B');
assert.equal(h.calls.filter(call=>call.path.startsWith('/api/report-options')&&call.path.includes('EXP-B')).length,0);
assert.equal(h.get('report-experiment').textContent,'EXP-A');
await h.get('report-form').fire('submit');
const sent=h.calls.filter(call=>call.path==='/api/generate-report');
assert.equal(sent.length,2);
assert.deepEqual(sent[1].body,original);
assert.deepEqual(sent[1].body.case_ids,['CASE-A-M001']);
assert.equal(sent[1].body.report_id,'REPORT-ORIGINAL');
""")


def test_frontend_active_job_cannot_be_replaced_with_another_experiment():
    run_reporting_frontend(r"""
const h=harness(process.argv[1]);await tick();let active=null;
h.setRoute(async(path,payload)=>{
 if(path.startsWith('/api/report-options'))return choices(new URL(path,'http://local').searchParams.get('key'));
 if(path==='/api/generate-report'){active=activeJob(payload);return active;}
 if(path.startsWith('/api/reporting'))return active;
 return null;
});
await h.context.window.openReportForm('EXP-A');await h.get('report-form').fire('submit');
h.get('report-dialog').close();await h.context.window.openReportForm('EXP-B');
assert.equal(h.get('report-experiment').textContent,'EXP-A');
assert.equal(h.calls.filter(call=>call.path.startsWith('/api/report-options')&&call.path.includes('EXP-B')).length,0);
await h.get('report-clear-selection').fire('click');
assert.ok(inputs(h).every(input=>input.checked));
""")


def test_frontend_late_initial_poll_does_not_take_over_a_new_selection_form():
    run_reporting_frontend(r"""
const pendingPoll=deferred();
const h=harness(process.argv[1],async()=>pendingPoll.promise);
h.setRoute(async path=>path.startsWith('/api/report-options')?choices('EXP-A'):null);
await h.context.window.openReportForm('EXP-A');
assert.equal(h.get('submit-report').disabled,false);
pendingPoll.resolve({request_id:'older-job',key:'EXP-OLD',status:'running',message:'Old synthetic job'});
await tick();
assert.equal(h.get('report-experiment').textContent,'EXP-A');
assert.equal(h.get('submit-report').disabled,false);
assert.deepEqual(ids(h),['CASE-A-CONTROL','CASE-A-M001','CASE-A-M002']);
""")


