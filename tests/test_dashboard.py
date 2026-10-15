import http.client
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_reports as fixtures
from synthdfbench.cli import main
from synthdfbench.dashboard import DashboardServer
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.reports import generate_experiment_report
from synthdfbench.tool_run_models import ToolDetails


class DashboardDataTests(unittest.TestCase):
    # Reuse the existing real-generation and CSV-export fixtures, not their tests.
    setUp = fixtures.ReportTests.setUp
    case = fixtures.ReportTests.case
    record = fixtures.ReportTests.record
    all_runs = fixtures.ReportTests.all_runs
    hashes = fixtures.ReportTests.hashes

    def store(self):
        return DashboardStore(self.root)

    def test_discovers_other_experiment_ids_mutators_and_case_counts(self):
        generate_experiment(RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 8}),
            mutator=PluginSelection(name="sqlite-tail-truncate")), self.root / "experiments",
            severities=[.3], experiment_id="EXP-DIFFERENT")
        store = self.store()
        self.assertEqual({entry["experiment_id"] for entry in store.list_experiments()["experiments"]},
                         {"EXP-DIFFERENT", "EXP-REPORT"})
        data = store.load("EXP-DIFFERENT")
        self.assertEqual(len(data["cases"]), 2)
        self.assertEqual(data["cases"][0]["record_count"], 8)
        self.assertEqual(data["experiment"]["baseline_config"]["mutator"]["name"], "sqlite-tail-truncate")
        self.assertIsNone(data["report"])
        self.assertEqual(data["integrity"], "verified")

    def test_empty_workspace_and_malformed_experiment(self):
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(DashboardStore(empty).list_experiments()["experiments"], [])
        bad = self.root / "experiments" / "broken"
        bad.mkdir()
        (bad / "experiment.json").write_text("{broken", encoding="utf-8")
        entries = self.store().list_experiments()["experiments"]
        self.assertTrue(next(entry for entry in entries if entry["key"] == "broken")["error"])
        self.assertEqual(self.store().load("EXP-REPORT")["integrity"], "verified")

    def test_reading_live_and_saved_reports_does_not_change_source_files(self):
        self.all_runs()
        generate_experiment_report(self.experiment, runs_dir=self.runs,
            output_dir=self.root / "results/EXP-REPORT/reports", report_id="REPORT-SAVED")
        before = self.hashes(self.root)
        data = self.store().load("EXP-REPORT")
        self.assertEqual([row["run"]["metrics"]["f1"] for row in data["report"]["rows"]], [1, .9, .8, .6])
        self.assertEqual(data["saved_reports"][0]["status"], "current")
        self.assertEqual(self.store().read_saved_report("EXP-REPORT", "REPORT-SAVED").report_id, "REPORT-SAVED")
        self.assertEqual(self.hashes(self.root), before)

    def test_failed_missing_unscored_and_zero_are_distinct(self):
        self.record("CONTROL", scored=False)
        self.record("M001", status="failed")
        self.record("M002", status="partial", empty=True)
        rows = self.store().load("EXP-REPORT")["report"]["rows"]
        self.assertIsNone(rows[0]["run"]["metrics"])
        self.assertEqual(rows[1]["status"], "failed")
        self.assertEqual(rows[2]["run"]["metrics"]["f1"], 0)
        self.assertEqual(rows[3]["status"], "not_recorded")

    def test_multiple_attempts_and_settings_are_preserved(self):
        self.record("CONTROL")
        self.record("CONTROL", suffix="002")
        self.record("M001", tool=ToolDetails(name="Another tool", version="2", settings={}))
        report = self.store().load("EXP-REPORT")["report"]
        self.assertEqual(len(report["groups"]), 2)
        self.assertEqual(len([r for r in report["rows"] if r["run"]]), 3)

    def test_tampered_evidence_hides_results(self):
        self.all_runs()
        (self.case("M001") / "artifacts/mutated/history.sqlite").write_bytes(b"tampered")
        data = self.store().load("EXP-REPORT")
        self.assertEqual(data["integrity"], "invalid")
        self.assertTrue(data["integrity_error"])
        self.assertIsNone(data["report"])
        self.assertEqual(data["cases"], [])

    def test_tampered_run_hides_scores_without_hiding_valid_cases(self):
        run = self.record("CONTROL")
        (run / "run.sha256").write_text("bad", encoding="utf-8")
        data = self.store().load("EXP-REPORT")
        self.assertEqual(data["integrity"], "verified")
        self.assertTrue(data["run_error"])
        self.assertIsNone(data["report"])
        self.assertEqual(len(data["cases"]), 4)

    def test_saved_snapshot_is_labeled_after_new_attempt_and_checks_tampering(self):
        self.record("CONTROL")
        saved = generate_experiment_report(self.experiment, runs_dir=self.runs,
            output_dir=self.root / "results/EXP-REPORT/reports", report_id="REPORT-SAVED")
        self.record("M001")
        self.assertEqual(self.store().load("EXP-REPORT")["saved_reports"][0]["status"], "snapshot")
        (saved / "report.md").write_text("changed", encoding="utf-8")
        self.assertEqual(self.store().load("EXP-REPORT")["saved_reports"][0]["status"], "invalid")
        with self.assertRaises(SynthDFBenchError):
            self.store().read_saved_report("EXP-REPORT", "REPORT-SAVED")

    def test_paths_and_folder_actions_are_scoped(self):
        store = self.store()
        expected = (self.case("M001") / "artifacts/mutated").resolve()
        self.assertEqual(store.folder("EXP-REPORT", "artifact", "CASE-REPORT-M001"), expected)
        for key in ("../EXP-REPORT", "..\\EXP-REPORT", str(self.root), ""):
            with self.subTest(key=key), self.assertRaises((ValueError, SynthDFBenchError)):
                store.load(key)
        with self.assertRaises(ValueError):
            store.folder("EXP-REPORT", "artifact", "CASE-OTHER")
        with self.assertRaises(ValueError):
            store.folder("EXP-REPORT", "arbitrary-path")


class DashboardHttpTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.server = DashboardServer(DashboardStore(self.root))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(self, path="/api/experiments", *, headers=None, method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_assets_and_no_filesystem_server(self):
        for path, marker in (("/", b"SynthDFBench"), ("/style.css", b".sidebar"), ("/app.js", b"refresh")):
            status, headers, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn(marker, body)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.request("/../pyproject.toml")[0], 404)

    def test_api_requires_session_and_local_host_and_origin(self):
        self.assertEqual(self.request()[0], 403)
        token = {"X-Dashboard-Token": self.server.token}
        status, _, body = self.request(headers=token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["experiments"], [])
        self.assertEqual(self.request(headers={**token, "Host": "attacker.example"})[0], 403)
        self.assertEqual(self.request(headers={**token, "Origin": "https://attacker.example"})[0], 403)

    def test_folder_endpoint_uses_selection_and_never_raw_paths(self):
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        with patch.object(self.server.store, "folder", return_value=self.root) as selected, \
             patch.object(self.server, "folder_opener") as opened:
            status, _, _ = self.request("/api/open-folder", headers=headers, method="POST",
                body=json.dumps({"key": "EXP-OTHER", "target": "artifact", "case_id": "CASE-X"}))
            self.assertEqual(status, 200)
            selected.assert_called_once_with("EXP-OTHER", "artifact", "CASE-X")
            opened.assert_called_once_with(self.root)
        self.assertEqual(self.request("/api/open-folder", headers=headers, method="POST",
            body=json.dumps({"path": str(self.root)}))[0], 400)
        self.assertEqual(self.request("/api/generate", headers=headers, method="POST", body="{}")[0], 404)

    def test_cli_dispatches_dashboard_without_starting_server(self):
        with patch("synthdfbench.dashboard.run_dashboard") as run:
            self.assertEqual(main(["dashboard", "--project-dir", str(self.root), "--port", "0", "--no-browser"]), 0)
            run.assert_called_once_with(self.root, experiments_dir=None, results_dir=None, port=0, browser=False)


if __name__ == "__main__":
    unittest.main()
