import base64
import csv
import io
import json
import sqlite3
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import test_dashboard as http_fixtures
import test_reports as fixtures
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_recording import RecordingConflict, RecordingJobs, MAX_REQUEST_BYTES
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.plugins.builtin import DemoCSVEvaluator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.storage import sha256
from synthdfbench.tool_runs import validate_tool_run


def file(name, data):
    return {"name": name, "content_base64": base64.b64encode(data).decode("ascii")}


def wait_done(jobs):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        job = jobs.latest()
        if job and job["status"] != "running":
            return job
        time.sleep(.01)
    raise AssertionError("recording did not finish")


class RecordingTests(unittest.TestCase):
    case = fixtures.ReportTests.case
    hashes = fixtures.ReportTests.hashes

    def setUp(self):
        fixtures.ReportTests.setUp(self)
        self.store = DashboardStore(self.root)
        self.jobs = RecordingJobs(self.store)
        self.addCleanup(self.jobs.close)

    def payload(self, label="CONTROL", **changes):
        stream = io.StringIO(newline="")
        with closing(sqlite3.connect(self.case(label) / "artifacts/mutated/history.sqlite")) as connection:
            cursor = connection.execute("SELECT * FROM visits ORDER BY record_id")
            writer = csv.writer(stream)
            writer.writerow([column[0] for column in cursor.description])
            writer.writerows(cursor)
        return {"request_id": str(uuid4()), "experiment_key": "EXP-REPORT",
                "case_id": self.case(label).name, "input_kind": "artifact",
                "observation": {"tool": self.tool.model_dump(), "status": "success"},
                "results": file("export.csv", stream.getvalue().encode("utf-8")),
                "evaluator": {"name": "demo-csv"}, **changes}

    def run_payload(self, payload):
        self.jobs.start(payload)
        result = wait_done(self.jobs)
        self.assertEqual(result["status"], "succeeded", result["message"])
        root = Path(result["directory"])
        return root, validate_tool_run(root)

    def test_success_captures_exact_uploads_scores_and_refreshes_without_changing_evidence(self):
        before = self.hashes(self.experiment)
        payload = self.payload("M002", attachments=[file("observations.txt", b"Table exported")])
        root, run = self.run_payload(payload)
        self.assertEqual(run.metrics.f1, .8)
        self.assertEqual(run.tool, self.tool)
        self.assertEqual(run.case.case_id, "CASE-REPORT-M002")
        self.assertEqual(run.experiment.experiment_id, "EXP-REPORT")
        self.assertEqual((root / run.results.path).read_bytes(), base64.b64decode(payload["results"]["content_base64"]))
        self.assertEqual((root / run.attachments[0].path).read_bytes(), b"Table exported")
        self.assertFalse(Path(run.results.source_path).exists())
        self.assertIn("temporary browser copies", run.notes)
        self.assertEqual(before, self.hashes(self.experiment))
        rows = self.store.load("EXP-REPORT")["report"]["rows"]
        self.assertEqual([row["run"]["run_id"] for row in rows if row["run"]], [run.run_id])

    def test_generic_evaluator_options_and_diagnostics_are_preserved(self):
        payload = self.payload(evaluator={"name": "generic-csv", "options": {
            "match_fields": ["url"], "compare_fields": ["title"]}})
        root, run = self.run_payload(payload)
        report = json.loads((root / "evaluation.json").read_text())
        self.assertEqual(run.metrics.f1, 1)
        self.assertEqual(report["parameters"]["match_fields"], ["url"])
        self.assertTrue(report["diagnostics"]["partial_field_comparison"])

    def test_failed_attempt_archives_diagnostic_but_has_no_export_or_score(self):
        payload = self.payload(results=None, evaluator=None, observation={
            "tool": {"name": "Autopsy"}, "status": "failed", "error": "Table list empty"},
            attachments=[file("error.log", b"NullPointerException")])
        root, run = self.run_payload(payload)
        self.assertIsNone(run.results)
        self.assertIsNone(run.metrics)
        self.assertIsNone(run.evaluation)
        self.assertIsNone(run.tool.settings)
        self.assertIsNone(run.performed_at)
        self.assertFalse((root / "evaluation.json").exists())

    def test_unscored_success_and_partial_zero_remain_distinct(self):
        _, unscored = self.run_payload(self.payload(evaluator=None, input_kind="evidence"))
        self.assertIsNone(unscored.metrics)
        self.assertEqual(unscored.input_kind, "evidence")
        self.assertEqual(unscored.input_bundle.format, "zip")
        payload = self.payload(observation={"tool": self.tool.model_dump(), "status": "partial",
            "error": "Only the header could be exported"},
            results=file("empty.csv", b"record_id,url,title,visit_count,visited_at\r\n"))
        _, partial = self.run_payload(payload)
        self.assertEqual(partial.metrics.f1, 0)
        self.assertEqual(partial.status, "partial")

    def test_request_retry_returns_same_run_and_different_payload_conflicts(self):
        payload = self.payload()
        first = self.jobs.start(payload)
        self.assertEqual(self.jobs.start(payload)["run_id"], first["run_id"])
        self.assertEqual(wait_done(self.jobs)["status"], "succeeded")
        self.assertEqual(self.jobs.start(payload)["status"], "succeeded")
        self.assertEqual(len(list(self.runs.glob("RUN-*"))), 1)
        with self.assertRaises(RecordingConflict):
            self.jobs.start({**payload, "input_kind": "evidence"})
        status = self.jobs.latest(payload["request_id"])
        status["status"] = "bad"
        self.assertEqual(self.jobs.latest(payload["request_id"])["status"], "succeeded")

    def test_invalid_observations_plugins_and_uploads_do_not_publish(self):
        for changes in [
            {"results": None}, {"evaluator": {"name": "not-registered"}},
            {"evaluator": {"name": "demo-csv", "options": {"unexpected": True}}},
            {"run_id": "../escape"}, {"output_dir": str(self.root.parent)},
            {"results": file("../export.csv", b"data")}, {"results": file("C:\\export.csv", b"data")},
            {"results": file("CON.csv", b"data")}, {"results": file("export.csv:stream", b"data")},
            {"results": {"name": "export.csv", "content_base64": "bad!"}},
            {"attachments": [file("note.txt", b"a")] * 6},
            {"observation": {"tool": {"name": "Autopsy"}, "status": "failed", "error": "Fail"}},
            {"observation": {"tool": {"name": "Autopsy"}, "status": "partial"}},
            {"observation": {"tool": {"name": "Autopsy"}, "status": "success", "performed_at": "2999-01-01T00:00:00Z"}},
        ]:
            with self.subTest(changes=changes), self.assertRaises((ValueError, SynthDFBenchError)):
                self.jobs.start(self.payload(**changes))
        self.assertFalse(self.runs.exists())
        self.assertIsNone(self.jobs.latest())
        with patch("synthdfbench.dashboard_recording.MAX_UPLOAD_BYTES", 3):
            with self.assertRaisesRegex(ValueError, "10 MiB"):
                self.jobs.start(self.payload())

    def test_bad_case_and_invalid_evidence_fail_without_run(self):
        for changes in [{"experiment_key": "../outside"}, {"case_id": "CASE-OTHER"}]:
            with self.assertLogs("synthdfbench", level="ERROR"):
                self.jobs.start(self.payload(**changes))
                self.assertEqual(wait_done(self.jobs)["status"], "failed")
        payload = self.payload()
        (self.case("CONTROL") / "artifacts/mutated/history.sqlite").write_bytes(b"tampered")
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(payload)
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertFalse(self.runs.exists())

    def test_evaluator_failure_does_not_publish_and_can_be_saved_unscored(self):
        payload = self.payload(results=file("bad.csv", b"wrong,headers\na,b\n"))
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(payload)
            failed = wait_done(self.jobs)
        self.assertEqual(failed["status"], "failed")
        self.assertFalse((self.runs / failed["run_id"]).exists())
        _, run = self.run_payload({**payload, "request_id": str(uuid4()), "evaluator": None})
        self.assertIsNone(run.metrics)

    def test_existing_run_is_preserved(self):
        payload = self.payload(run_id="RUN-EXISTING")
        root, _ = self.run_payload(payload)
        before = self.hashes(root)
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start({**payload, "request_id": str(uuid4())})
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertEqual(self.hashes(root), before)

    def test_custom_results_root_and_registered_evaluator(self):
        class Alternate(DemoCSVEvaluator):
            name = "another-csv"
        registry = default_registry()
        registry.register("evaluator", Alternate())
        custom = self.root / "custom-results"
        self.jobs.close()
        self.jobs = RecordingJobs(DashboardStore(self.root, results_dir=custom), registry=registry)
        self.addCleanup(self.jobs.close)
        self.assertIn("another-csv", [p["name"] for p in self.jobs.options()["evaluators"]])
        root, run = self.run_payload(self.payload(evaluator={"name": "another-csv"}))
        self.assertTrue(root.is_relative_to(custom))
        self.assertEqual(run.metrics.f1, 1)
        self.assertFalse(self.runs.exists())

    def test_active_job_prevents_parallel_submission_and_shutdown_waits(self):
        entered, release = threading.Event(), threading.Event()
        original = self.jobs.record
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test release timed out")
            return original(*args, **kwargs)
        self.jobs.record = slow
        try:
            self.jobs.start(self.payload())
            self.assertTrue(entered.wait(3))
            with self.assertRaises(RecordingConflict):
                self.jobs.start(self.payload())
        finally:
            release.set()
        self.jobs.close()
        self.assertEqual(self.jobs.latest()["status"], "succeeded")

    def test_symlink_output_is_rejected_even_when_target_is_missing(self):
        self.store.results_dir.mkdir()
        target = self.root / "outside-missing"
        link = self.store.results_dir / "EXP-REPORT"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(self.payload())
            self.assertEqual(wait_done(self.jobs)["status"], "failed")
        self.assertFalse(target.exists())


class RecordingHttpTests(unittest.TestCase):
    setUp = http_fixtures.DashboardHttpTests.setUp
    stop = http_fixtures.DashboardHttpTests.stop
    request = http_fixtures.DashboardHttpTests.request

    def test_authenticated_upload_creates_real_failed_run_and_status(self):
        exp = generate_experiment(RunConfig(mutator=PluginSelection(name="sqlite-tail-truncate")),
            self.root / "experiments", severities=[.2], experiment_id="EXP-HTTP")
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        self.assertEqual(self.request("/recording.js")[0], 200)
        self.assertEqual(self.request("/api/recording-options", headers=headers)[0], 200)
        payload = {"request_id": str(uuid4()), "experiment_key": exp.name,
            "case_id": "CASE-HTTP-CONTROL", "input_kind": "artifact",
            "observation": {"tool": {"name": "Example tool"}, "status": "failed", "error": "Could not export"},
            "attachments": [file("error.txt", b"failure details")]}
        status, _, _ = self.request("/api/record-run", method="POST", headers=headers, body=json.dumps(payload))
        self.assertEqual(status, 202)
        job = wait_done(self.server.recording)
        self.assertEqual(job["status"], "succeeded", job["message"])
        status, _, body = self.request("/api/recording?request_id=" + payload["request_id"], headers=headers)
        self.assertEqual(json.loads(body)["run_id"], job["run_id"])
        self.assertEqual(validate_tool_run(Path(job["directory"])).status, "failed")

    def test_upload_requires_session_origin_host_and_valid_bounded_body(self):
        token = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        for headers in ({}, {**token, "Origin": "https://example.com"}, {**token, "Host": "example.com"}):
            self.assertEqual(self.request("/api/record-run", method="POST", headers=headers, body="{}")[0], 403)
        for body in ("{", "[]", '{"output_dir":"arbitrary"}'):
            self.assertEqual(self.request("/api/record-run", method="POST", headers=token, body=body)[0], 400)
        self.assertEqual(self.request("/api/record-run", method="POST",
            headers={**token, "Content-Length": str(MAX_REQUEST_BYTES + 1)}, body="{}")[0], 400)
        self.assertIsNone(self.server.recording.latest())
        self.assertFalse((self.root / "results").exists())
