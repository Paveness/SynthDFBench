import json
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import test_dashboard as http_fixtures
import test_reports as fixtures
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_reporting import ReportingConflict, ReportingJobs
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import RunConfig, PluginSelection
from synthdfbench.experiments import generate_experiment
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


def request(**changes):
    return {"request_id": str(uuid4()), "experiment_key": "EXP-REPORT", **changes}


def wait_done(jobs):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        job = jobs.latest()
        if job and job["status"] != "running":
            return job
        time.sleep(.01)
    raise AssertionError("report generation did not finish")


class ReportingTests(unittest.TestCase):
    case = fixtures.ReportTests.case
    record = fixtures.ReportTests.record
    all_runs = fixtures.ReportTests.all_runs
    hashes = fixtures.ReportTests.hashes

    def setUp(self):
        fixtures.ReportTests.setUp(self)
        self.store = DashboardStore(self.root)
        self.jobs = ReportingJobs(self.store)
        self.addCleanup(self.jobs.close)

    def generate_gui(self, **options):
        self.jobs.start(request(**options))
        job = wait_done(self.jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        return job, self.store.read_saved_report("EXP-REPORT", job["report_id"])

    def test_real_report_preserves_inputs_matches_core_metrics_and_is_readable(self):
        self.all_runs()
        before_cases, before_runs = self.hashes(self.experiment), self.hashes(self.runs)
        job, report = self.generate_gui(report_id="REPORT-GUI")
        root = Path(job["directory"])
        self.assertEqual(root, self.root / "results/EXP-REPORT/reports/REPORT-GUI")
        self.assertEqual({p.name for p in root.iterdir()}, {"report.json", "report.csv", "report.md", "checksums.sha256"})
        self.assertEqual([row.evaluation.metrics.f1 for row in report.rows], [1, .9, .8, .6])
        self.assertEqual([row.f1_change_from_control for row in report.rows], [0, -.1, -.2, -.4])
        self.assertEqual(self.hashes(self.experiment), before_cases)
        self.assertEqual(self.hashes(self.runs), before_runs)
        self.assertEqual(self.store.load("EXP-REPORT")["saved_reports"][0]["status"], "current")

    def test_catalog_filter_and_versions_keep_all_selected_attempts(self):
        self.record("CONTROL")
        self.record("M001")
        self.record("CONTROL", suffix="OTHER-VERSION", tool=ToolDetails(name="Autopsy", version="99", settings={}))
        self.record("CONTROL", suffix="OTHER-TOOL", tool=ToolDetails(name="Another tool", version="2", settings={}))
        options = self.jobs.options("EXP-REPORT")
        self.assertEqual(options["attempts"], 4)
        self.assertEqual(options["scored"], 4)
        self.assertEqual({item["name"]: item["attempts"] for item in options["tools"]}, {"Autopsy": 3, "Another tool": 1})
        _, report = self.generate_gui(tool="autopsy")
        self.assertEqual(len(report.groups), 2)
        self.assertEqual(sum(row.run is not None for row in report.rows), 3)
        self.assertTrue(all(group.tool.name == "Autopsy" for group in report.groups))
        _, all_report = self.generate_gui()
        self.assertEqual(sum(row.run is not None for row in all_report.rows), 4)

    def test_failed_unscored_partial_and_missing_remain_distinct(self):
        self.record("CONTROL", scored=False)
        self.record("M001", status="failed")
        self.record("M002", status="partial", empty=True)
        _, report = self.generate_gui()
        self.assertEqual([row.status for row in report.rows], ["success", "failed", "partial", "not_recorded"])
        self.assertEqual([row.evaluation.metrics.f1 if row.evaluation else None for row in report.rows], [None, None, 0, None])
        self.assertEqual(self.jobs.options("EXP-REPORT")["scored"], 1)

    def test_failed_only_report_allowed_but_no_runs_blocked(self):
        self.assertIn("Record at least one", self.jobs.options("EXP-REPORT")["blocked_reason"])
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(request())
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertFalse((self.root / "results/EXP-REPORT/reports").exists())
        self.record("CONTROL", status="failed")
        self.assertIsNone(self.jobs.options("EXP-REPORT")["blocked_reason"])
        _, report = self.generate_gui()
        self.assertTrue(all(row.evaluation is None for row in report.rows))

    def test_retries_generate_one_automatic_id_and_existing_report_is_preserved(self):
        self.record("CONTROL")
        payload = request()
        self.jobs.start(payload)
        first = wait_done(self.jobs)
        self.assertEqual(first["status"], "succeeded")
        self.assertEqual(self.jobs.start(payload)["report_id"], first["report_id"])
        self.assertEqual(len(list((self.root / "results/EXP-REPORT/reports").glob("REPORT-*"))), 1)
        with self.assertRaises(ReportingConflict):
            self.jobs.start({**payload, "tool": "Autopsy"})
        before = self.hashes(Path(first["directory"]))
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(request(report_id=first["report_id"]))
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertEqual(self.hashes(Path(first["directory"])), before)

    def test_invalid_requests_and_arbitrary_paths_are_rejected(self):
        for fields in ({"report_id": "../other"}, {"tool": " "}, {"request_id": "not-a-uuid"},
                       {"output_dir": str(self.root.parent)}, {"runs_dir": str(self.root.parent)}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.jobs.start(request(**fields))
        self.assertIsNone(self.jobs.latest())
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(request(experiment_key="../outside"))
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertFalse((self.root / "results").exists())

    def test_unknown_tool_and_tampered_run_do_not_publish(self):
        run = self.record("CONTROL")
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(request(tool="Unrecorded tool"))
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        (run / "run.sha256").write_text("bad checksum")
        self.assertIn("Run validation failed", self.jobs.options("EXP-REPORT")["blocked_reason"])
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(request())
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertFalse((self.root / "results/EXP-REPORT/reports").exists())

    def test_custom_roots_and_later_runs_leave_older_snapshot_unchanged(self):
        custom = self.root / "custom-results"
        self.runs = custom / "EXP-REPORT/runs"
        self.store = DashboardStore(self.root, results_dir=custom)
        self.jobs.close()
        self.jobs = ReportingJobs(self.store)
        self.addCleanup(self.jobs.close)
        self.record("CONTROL")
        job, _ = self.generate_gui()
        before = self.hashes(Path(job["directory"]))
        self.record("M001")
        saved = self.store.load("EXP-REPORT")["saved_reports"]
        self.assertEqual(saved[0]["status"], "snapshot")
        self.assertEqual(self.hashes(Path(job["directory"])), before)
        self.assertTrue(Path(job["directory"]).is_relative_to(custom))
        self.assertFalse((self.root / "results").exists())

    def test_worker_failure_and_one_active_job_with_shutdown_wait(self):
        entered, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test timed out")
            raise RuntimeError("test rendering failure")
        self.jobs.generate = slow
        with self.assertLogs("synthdfbench", level="ERROR"):
            try:
                payload = request()
                self.jobs.start(payload)
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.jobs.start(payload)["status"], "running")
                with self.assertRaises(ReportingConflict):
                    self.jobs.start(request())
                snapshot = self.jobs.latest(payload["request_id"])
                snapshot["status"] = "bad"
                self.assertEqual(self.jobs.latest()["status"], "running")
            finally:
                release.set()
            self.jobs.close()
        self.assertEqual(self.jobs.latest()["status"], "failed")
        self.assertFalse((self.root / "results").exists())


class ReportingHttpTests(unittest.TestCase):
    setUp = http_fixtures.DashboardHttpTests.setUp
    stop = http_fixtures.DashboardHttpTests.stop
    request = http_fixtures.DashboardHttpTests.request

    def test_generate_poll_and_read_saved_report_through_http(self):
        exp = generate_experiment(RunConfig(mutator=PluginSelection(name="sqlite-tail-truncate")),
            self.root / "experiments", severities=[.2], experiment_id="EXP-HTTP")
        record_tool_run(exp / "cases/CASE-HTTP-CONTROL", RunObservation(
            tool=ToolDetails(name="Test reader"), status="failed", error="Synthetic test failure"),
            output_dir=self.root / "results/EXP-HTTP/runs")
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        self.assertEqual(self.request("/reporting.js")[0], 200)
        status, _, body = self.request("/api/report-options?key=EXP-HTTP", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["tools"][0]["name"], "Test reader")
        payload = request(experiment_key="EXP-HTTP", report_id="REPORT-HTTP")
        status, _, _ = self.request("/api/generate-report", method="POST", headers=headers, body=json.dumps(payload))
        self.assertEqual(status, 202)
        self.assertEqual(wait_done(self.server.reporting)["status"], "succeeded")
        status, _, body = self.request("/api/reporting?request_id=" + payload["request_id"], headers=headers)
        self.assertEqual(json.loads(body)["report_id"], "REPORT-HTTP")
        status, _, body = self.request("/api/report?key=EXP-HTTP&report=REPORT-HTTP", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["rows"][0]["status"], "failed")

    def test_report_actions_require_local_session_and_valid_request(self):
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        for altered in ({}, {**headers, "Origin": "https://example.com"}, {**headers, "Host": "example.com"}):
            self.assertEqual(self.request("/api/generate-report", method="POST", headers=altered, body="{}")[0], 403)
        for body in ("{", "[]", json.dumps(request(output_dir="elsewhere"))):
            self.assertEqual(self.request("/api/generate-report", method="POST", headers=headers, body=body)[0], 400)
        self.assertIsNone(self.server.reporting.latest())
        self.assertEqual(self.request("/api/report-options?key=EXP-HTTP")[0], 403)
