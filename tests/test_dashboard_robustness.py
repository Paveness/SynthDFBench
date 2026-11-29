"""Independent GUI reporting checks using explicitly synthetic tool responses."""

import csv
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import test_dashboard as http_fixtures
from synthdfbench.corrections import correct_run_attribution
from synthdfbench.dashboard import DashboardServer
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_robustness import RobustnessConflict, RobustnessJobs
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import GroundTruth, PluginSelection, RunConfig
from synthdfbench.reports import generate_experiment_report
from synthdfbench.robustness import RobustnessReport, generate_robustness_report
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run
from synthdfbench.validation import validate_case
from test_dashboard_run_meaning import check_frontend


def submission(**changes):
    return {"request_id": str(uuid4()), "experiment_keys": ["EXP-ALPHA", "EXP-BETA"], **changes}


def completed(jobs):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        job = jobs.latest()
        if job and job["status"] != "running":
            return job
        time.sleep(.01)
    raise AssertionError("The synthetic reporting job did not finish.")


class RobustnessFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.results = self.root / "results"
        self.experiments = {}
        self.tool = ToolDetails(name="Synthetic reader", version="1", settings={"mode": "fixture"})
        self.sequence = 0
        for name, seed in (("ALPHA", 101), ("BETA", 202), ("GAMMA", 303)):
            self.make_experiment(name, seed)
        self.store = DashboardStore(self.root)
        self.jobs = RobustnessJobs(self.store)
        self.addCleanup(self.jobs.close)

    def make_experiment(self, name, seed, *, output=None):
        self.experiments[name] = generate_experiment(
            RunConfig(seed=seed, generator=PluginSelection(name="sqlite-demo", options={"records": 10}),
                      mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
            output or self.root / "experiments", severities=[.2], experiment_id=f"EXP-{name}")

    def runs(self, name):
        return self.results / f"EXP-{name}" / "runs"

    def record(self, name, label="CONTROL", *, scored=True, status="success", empty=False, tool=None):
        self.sequence += 1
        case = self.experiments[name] / "cases" / f"CASE-{name}-{label}"
        run_id = f"RUN-{name}-{label}-{self.sequence}"
        observation = RunObservation(
            tool=tool or self.tool, status=status,
            notes="Synthetic test response only; no external forensic tool was run.",
            error="Synthetic export failure or limitation" if status != "success" else None)
        if status == "failed":
            return record_tool_run(case, observation, run_id=run_id, output_dir=self.runs(name))
        truth = read_model(case / "ground_truth.json", GroundTruth)
        export = self.root / f"{run_id}.csv"
        fields = ["record_id", *truth.records[0].fields]
        with export.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            if not empty:
                writer.writerows({"record_id": row.record_id, **row.fields} for row in truth.records)
        return record_tool_run(case, observation, results_path=export, evaluate=scored,
                               run_id=run_id, output_dir=self.runs(name))

    def study(self):
        for name in ("ALPHA", "BETA", "GAMMA"):
            self.record(name)
            self.record(name, "M001", status="failed")
        self.record("BETA", scored=False)

    def generate(self, **changes):
        self.jobs.start(submission(**changes))
        job = completed(self.jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        return job, self.jobs.read_report(job["report_id"])

    def hashes(self, root):
        return {p.relative_to(root).as_posix(): sha256(p) for p in root.rglob("*") if p.is_file()}

    def rehash_report(self, folder):
        names = ("attempts.csv", "report.csv", "report.json", "report.md")
        (folder / "checksums.sha256").write_text(
            "".join(f"{sha256(folder / name)}  {name}\n" for name in names), encoding="utf-8")

    def directory_link(self, link, target):
        """Exercise real Windows junctions when unprivileged symlinks are unavailable."""
        self.assertTrue(link.absolute().is_relative_to(self.root))
        self.assertTrue(target.resolve().is_relative_to(self.root))
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            link.symlink_to(target, target_is_directory=True)
            self.addCleanup(lambda: link.unlink() if link.is_symlink() else None)
        except OSError:
            if os.name != "nt":
                self.skipTest("Directory link creation is unavailable on this host.")
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                    capture_output=True, text=True)
            if result.returncode:
                self.skipTest("Neither symlinks nor Windows junctions can be created.")
            self.addCleanup(lambda: link.rmdir() if link.exists() else None)


class RobustnessGuiTests(RobustnessFixture):
    def test_six_cases_seven_recordings_and_three_compatible_summary_rows(self):
        self.study()
        before = {name: self.hashes(path) for name, path in self.experiments.items()}
        runs_before = {name: self.hashes(self.runs(name)) for name in self.experiments}
        job, data = self.generate(experiment_keys=["EXP-GAMMA", "EXP-BETA", "EXP-ALPHA"],
                                  tool="synthetic reader", report_id="REPORT-SYNTHETIC")
        self.assertEqual(data["status"], "current")
        self.assertEqual(data["counts"], {"experiments": 3, "seeds": [101, 202, 303],
            "unique_cases": 6, "recordings": 7, "scored": 3, "successful": 4,
            "partial": 0, "failed": 3, "unscored": 1, "missing": 0})
        report = data["report"]
        self.assertEqual(len(report["summaries"]), 3)
        scored = [s for s in report["summaries"] if s["scored_attempts"]]
        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0]["micro"], {"true_positives": 30, "false_positives": 0,
            "false_negatives": 0, "precision": 1.0, "recall": 1.0, "f1": 1.0})
        damaged = next(s for s in report["summaries"] if s["role"] == "corrupted")
        self.assertEqual(damaged["failed_attempts"], 3)
        self.assertIsNone(damaged["micro"])
        self.assertIsNone(damaged["macro_f1"])
        self.assertIsNone(damaged["f1_drop_from_control"])
        self.assertEqual(sum(s["unique_cases"] for s in report["summaries"]), 7)
        self.assertEqual(Path(job["directory"]), self.results / "robustness/reports/REPORT-SYNTHETIC")
        self.assertEqual({p.name for p in Path(job["directory"]).iterdir()},
                         {"report.json", "report.csv", "attempts.csv", "report.md", "checksums.sha256"})
        self.assertEqual({name: self.hashes(path) for name, path in self.experiments.items()}, before)
        self.assertEqual({name: self.hashes(self.runs(name)) for name in self.experiments}, runs_before)

    def test_core_delegation_is_once_per_submission_with_aligned_custom_roots(self):
        experiment_root, result_root = self.root / "custom-inputs", self.root / "custom-results"
        self.results = result_root
        for name, seed in (("DELTA", 404), ("EPSILON", 505)):
            self.make_experiment(name, seed, output=experiment_root)
            self.record(name)
        self.jobs.close()
        self.store = DashboardStore(self.root, experiments_dir=experiment_root, results_dir=result_root)
        calls = []
        def delegate(paths, **kwargs):
            calls.append((list(paths), dict(kwargs)))
            return generate_robustness_report(paths, **kwargs)
        self.jobs = RobustnessJobs(self.store, generator=delegate)
        self.addCleanup(self.jobs.close)
        payload = submission(experiment_keys=["EXP-EPSILON", "EXP-DELTA"], report_id="REPORT-CUSTOM")
        self.jobs.start(payload)
        job = completed(self.jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        self.jobs.start({**payload, "experiment_keys": list(reversed(payload["experiment_keys"]))})
        self.assertEqual(len(calls), 1)
        paths, arguments = calls[0]
        self.assertEqual({p.name for p in paths}, {"EXP-DELTA", "EXP-EPSILON"})
        self.assertEqual([p.name for p in paths], [p.parent.name for p in arguments["runs_dirs"]])
        self.assertEqual(arguments["output_dir"], result_root / "robustness/reports")
        direct = generate_robustness_report(paths, runs_dirs=arguments["runs_dirs"],
            output_dir=self.root / "direct-core", report_id="REPORT-DIRECT")
        actual = self.jobs.read_report(job["report_id"])
        expected = read_model(direct / "report.json", RobustnessReport)
        self.assertEqual(actual["report"]["summaries"], expected.model_dump(mode="json")["summaries"])
        self.assertEqual(self.jobs.folder(), result_root / "robustness/reports")
        self.assertEqual(len(self.jobs.list_reports()["reports"]), 1)
        self.assertFalse((self.root / "results/robustness").exists())

    def test_options_are_generic_and_explain_unrecorded_and_failed_only_inputs(self):
        self.record("ALPHA")
        self.record("BETA", "M001", status="failed")
        options = self.jobs.options()
        items = {item["key"]: item for item in options["experiments"]}
        self.assertEqual(set(items), {"EXP-ALPHA", "EXP-BETA", "EXP-GAMMA"})
        self.assertIsNone(items["EXP-ALPHA"]["blocked_reason"])
        self.assertIsNone(items["EXP-BETA"]["blocked_reason"])
        self.assertEqual(items["EXP-BETA"]["scored"], 0)
        self.assertTrue(items["EXP-GAMMA"]["blocked_reason"])
        self.assertEqual(options["tools"], ["Synthetic reader"])
        _, data = self.generate()
        self.assertEqual(data["counts"]["failed"], 1)
        self.assertEqual(data["counts"]["missing"], 2)

    def test_real_zero_partial_and_unscored_and_missing_are_distinct(self):
        self.record("ALPHA")
        self.record("ALPHA", "M001", status="partial", empty=True)
        self.record("BETA", scored=False)
        _, data = self.generate()
        self.assertEqual(data["counts"]["partial"], 1)
        self.assertEqual(data["counts"]["unscored"], 1)
        self.assertEqual(data["counts"]["missing"], 1)
        rows = [r for source in data["report"]["sources"] for r in source["rows"]]
        partial = next(r for r in rows if r["status"] == "partial")
        self.assertEqual(partial["evaluation"]["metrics"]["f1"], 0)
        self.assertEqual(partial["evaluation"]["metrics"]["false_negatives"], 10)
        self.assertTrue(all(r["evaluation"] is None for r in rows if r["status"] == "not_recorded"))

    def test_different_versions_and_unknown_metadata_do_not_pool_scores(self):
        self.record("ALPHA")
        self.record("BETA", tool=ToolDetails(name="Synthetic reader", version="2", settings={"mode": "fixture"}))
        self.record("GAMMA", tool=ToolDetails(name="Synthetic reader"))
        _, data = self.generate(experiment_keys=["EXP-ALPHA", "EXP-BETA", "EXP-GAMMA"])
        scored = [s for s in data["report"]["summaries"] if s["scored_attempts"]]
        self.assertEqual(len(scored), 3)
        self.assertTrue(all(s["scored_attempts"] == 1 for s in scored))
        self.assertEqual({s["conditions"]["tool"]["version"] for s in scored}, {"1", "2", None})

    def test_invalid_requests_reject_paths_duplicates_and_extra_filesystem_fields(self):
        changes = [{"experiment_keys": []}, {"experiment_keys": ["EXP-ALPHA"]},
            {"experiment_keys": ["EXP-ALPHA", "EXP-ALPHA"]},
            {"experiment_keys": [f"EXP-X{i}" for i in range(51)]},
            {"experiment_keys": ["EXP-ALPHA", "../outside"]},
            {"experiment_keys": ["EXP-ALPHA", "..\\outside"]},
            {"experiment_keys": ["EXP-ALPHA", str(self.root)]},
            {"request_id": "invalid"}, {"report_id": "../outside"}, {"tool": " "},
            {"output_dir": str(self.root.parent)}, {"runs_dirs": []}]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.jobs.start(submission(**change))
        self.assertIsNone(self.jobs.latest())
        self.assertFalse((self.results / "robustness").exists())

    def test_retry_conflicts_and_report_id_collision_preserve_saved_bytes(self):
        self.record("ALPHA")
        self.record("BETA")
        payload = submission(report_id="REPORT-IMMUTABLE")
        self.jobs.start(payload)
        job = completed(self.jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        saved = Path(job["directory"])
        before = self.hashes(saved)
        self.assertEqual(self.jobs.start(payload)["directory"], str(saved))
        with self.assertRaises(RobustnessConflict):
            self.jobs.start({**payload, "tool": "Synthetic reader"})
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(submission(report_id="REPORT-IMMUTABLE"))
            self.assertEqual(completed(self.jobs)["status"], "failed")
        self.assertEqual(self.hashes(saved), before)

    def test_unknown_tool_is_not_silently_dropped_from_one_experiment(self):
        self.record("ALPHA")
        self.record("BETA", tool=ToolDetails(name="Different synthetic reader", version="1", settings={}))
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(submission(tool="Synthetic reader"))
            job = completed(self.jobs)
        self.assertEqual(job["status"], "failed")
        self.assertIn("EXP-BETA", job["message"])
        self.assertFalse((self.results / "robustness/reports").exists())

    def test_tampered_run_blocks_options_and_publication(self):
        self.record("ALPHA")
        run = self.record("BETA")
        (run / "run.sha256").write_text("invalid", encoding="utf-8")
        item = next(i for i in self.jobs.options()["experiments"] if i["key"] == "EXP-BETA")
        self.assertTrue(item["blocked_reason"])
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(submission())
            self.assertEqual(completed(self.jobs)["status"], "failed")
        self.assertFalse((self.results / "robustness/reports").exists())

    def test_tampered_case_prevents_generation_even_after_options_were_loaded(self):
        self.record("ALPHA")
        self.record("BETA")
        self.assertTrue(all(not i["blocked_reason"] for i in self.jobs.options()["experiments"][:2]))
        case = self.experiments["BETA"] / "cases/CASE-BETA-CONTROL/artifacts/mutated/history.sqlite"
        case.write_bytes(b"synthetic tampering")
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(submission())
            self.assertEqual(completed(self.jobs)["status"], "failed")
        self.assertFalse((self.results / "robustness/reports").exists())

    def test_new_recording_marks_snapshot_without_rewriting_report(self):
        self.study()
        job, _ = self.generate()
        saved = Path(job["directory"])
        before = self.hashes(saved)
        self.record("ALPHA", "M001", status="failed")
        data = self.jobs.read_report(job["report_id"])
        self.assertEqual(data["status"], "snapshot")
        self.assertEqual(data["counts"]["recordings"], 5)
        self.assertEqual(self.jobs.list_reports()["reports"][0]["status"], "snapshot")
        self.assertEqual(self.hashes(saved), before)

    def test_saved_report_tracks_correction_history_for_selected_recordings(self):
        selected = self.record("ALPHA")
        self.record("BETA")
        excluded = self.record("ALPHA", tool=ToolDetails(
            name="Another synthetic reader", version="1", settings={},
        ))
        selected_bytes = self.hashes(selected)
        case = self.experiments["ALPHA"] / "cases/CASE-ALPHA-CONTROL"
        manifest = validate_case(case)
        proof = self.root / "synthetic-attribution.txt"
        proof.write_text("Synthetic input attribution fixture.", encoding="utf-8")

        def correct(run, kind, previous=None):
            input_bundle = manifest.evidence if kind == "evidence" else manifest.mutated
            return correct_run_attribution(
                run, input_kind=kind, operator="Fixture operator",
                reason="Synthetic attribution change", basis="Synthetic test observation only",
                observed_input_sha256=sha256(case / input_bundle.primary),
                supporting_files=[proof], same_attempt=True, previous_correction_id=previous,
            )

        def selected_row(data):
            return next(
                row for source in data["report"]["sources"] for row in source["rows"]
                if row["run"] and row["run"]["run_id"] == selected.name
            )

        job, data = self.generate(report_id="REPORT-BEFORE", tool=self.tool.name)
        saved = Path(job["directory"])
        report_bytes = self.hashes(saved)
        self.assertEqual(data["status"], "current")
        self.assertEqual(selected_row(data)["run"]["input_kind"], "artifact")

        correct(excluded, "evidence")
        self.assertEqual(self.jobs.read_report(job["report_id"])["status"], "current")

        first = correct(selected, "evidence")
        stale = self.jobs.read_report(job["report_id"])
        self.assertEqual(stale["status"], "snapshot")
        self.assertEqual(selected_row(stale)["run"]["input_kind"], "artifact")
        self.assertEqual(self.jobs.list_reports()["reports"][0]["status"], "snapshot")
        evidence_job, updated = self.generate(report_id="REPORT-EVIDENCE", tool=self.tool.name)
        self.assertEqual(updated["status"], "current")
        self.assertEqual(selected_row(updated)["run"]["input_kind"], "evidence")
        self.assertEqual(len(selected_row(updated)["attribution_corrections"]), 1)

        # Returning to the original input still leaves a different history.
        second = correct(selected, "artifact", previous=first.name)
        self.assertEqual(self.jobs.read_report(job["report_id"])["status"], "snapshot")
        self.assertEqual(self.jobs.read_report(evidence_job["report_id"])["status"], "snapshot")
        _, final = self.generate(report_id="REPORT-RESTORED", tool=self.tool.name)
        self.assertEqual(final["status"], "current")
        row = selected_row(final)
        self.assertEqual(row["run"]["input_kind"], "artifact")
        self.assertEqual([item["correction"]["correction_id"] for item in row["attribution_corrections"]],
                         [first.name, second.name])
        self.assertEqual(self.hashes(selected), selected_bytes)
        self.assertEqual(self.hashes(saved), report_bytes)

    def test_unavailable_live_sources_leave_a_valid_readable_snapshot(self):
        self.record("ALPHA")
        self.record("BETA")
        job, _ = self.generate()
        saved = Path(job["directory"])
        before = self.hashes(saved)
        artifact = self.experiments["ALPHA"] / "cases/CASE-ALPHA-CONTROL/artifacts/mutated/history.sqlite"
        artifact.write_bytes(b"synthetic changed live source")
        data = self.jobs.read_report(job["report_id"])
        self.assertEqual(data["status"], "snapshot")
        self.assertIn("could not be verified", data["status_message"])
        self.assertEqual(self.hashes(saved), before)

    def test_saved_checksum_failure_is_invalid_and_cannot_be_read(self):
        self.record("ALPHA")
        self.record("BETA")
        job, _ = self.generate()
        (Path(job["directory"]) / "attempts.csv").write_text("changed", encoding="utf-8")
        item = self.jobs.list_reports()["reports"][0]
        self.assertEqual(item["status"], "invalid")
        self.assertIn("checksums", item["error"])
        with self.assertRaises(SynthDFBenchError):
            self.jobs.read_report(job["report_id"])

    def test_saved_legacy_schema_is_read_and_folder_identity_is_checked(self):
        self.record("ALPHA")
        self.record("BETA")
        job, _ = self.generate(report_id="REPORT-ORIGINAL")
        folder = Path(job["directory"])
        document = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        document["schema_version"] = "1.0"
        (folder / "report.json").write_text(json.dumps(document), encoding="utf-8")
        self.rehash_report(folder)
        self.assertEqual(self.jobs.read_report(job["report_id"])["status"], "current")
        renamed = folder.with_name("REPORT-DIFFERENT")
        folder.rename(renamed)
        with self.assertRaisesRegex(SynthDFBenchError, "ID does not match"):
            self.jobs.read_report(renamed.name)

    def test_saved_absolute_source_paths_are_never_used_to_resolve_live_sources(self):
        self.record("ALPHA")
        self.record("BETA")
        job, _ = self.generate()
        folder = Path(job["directory"])
        foreign = self.root / "untrusted-absolute-paths"
        document = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        for source in document["sources"]:
            source["experiment_directory"] = str(foreign / source["experiment"]["experiment_id"])
            source["runs_directory"] = str(foreign / "runs")
        (folder / "report.json").write_text(json.dumps(document), encoding="utf-8")
        self.rehash_report(folder)
        # Integrity is self-consistent but these untrusted path strings do not exist.
        # Current state must instead be resolved from identities under configured roots.
        self.assertEqual(self.jobs.read_report(job["report_id"])["status"], "current")
        self.assertFalse(foreign.exists())

    def test_output_directory_links_are_rejected_and_target_is_unchanged(self):
        self.record("ALPHA")
        self.record("BETA")
        target = self.root / "linked-target"
        target.mkdir()
        (target / "sentinel.txt").write_text("preserve", encoding="utf-8")
        self.directory_link(self.results / "robustness", target)
        before = self.hashes(target)
        with self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(submission())
            self.assertEqual(completed(self.jobs)["status"], "failed")
        with self.assertRaisesRegex(ValueError, "links"):
            self.jobs.folder()
        self.assertEqual(self.hashes(target), before)

    def test_saved_report_links_and_traversal_are_rejected(self):
        self.record("ALPHA")
        self.record("BETA")
        job, _ = self.generate()
        folder = Path(job["directory"])
        alias = folder.with_name("REPORT-LINK")
        self.directory_link(alias, folder)
        with self.assertRaisesRegex(ValueError, "links"):
            self.jobs.read_report(alias.name)
        for key in ("../outside", "..\\outside", str(folder), ""):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.jobs.read_report(key)

    def test_worker_failure_one_active_job_snapshot_copy_and_shutdown_wait(self):
        self.record("ALPHA")
        self.record("BETA")
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Synthetic test timed out")
            raise RuntimeError("Synthetic rendering failure")
        self.jobs.generate = slow
        with self.assertLogs("synthdfbench", level="ERROR"):
            try:
                payload = submission()
                self.jobs.start(payload)
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.jobs.start(payload)["status"], "running")
                with self.assertRaises(RobustnessConflict):
                    self.jobs.start(submission())
                snapshot = self.jobs.latest()
                snapshot["experiment_keys"].clear()
                self.assertEqual(len(self.jobs.latest()["experiment_keys"]), 2)
                thread = threading.Thread(target=lambda: (self.jobs.close(), closed.set()))
                thread.start()
                self.assertFalse(closed.wait(.03))
            finally:
                release.set()
            thread.join(timeout=5)
            self.assertTrue(closed.is_set())
        self.assertEqual(self.jobs.latest()["status"], "failed")
        self.assertIn("Synthetic rendering failure", self.jobs.latest()["message"])
        self.assertFalse((self.results / "robustness").exists())


class RobustnessHttpTests(RobustnessFixture):
    request = http_fixtures.DashboardHttpTests.request

    def setUp(self):
        super().setUp()
        self.server = DashboardServer(self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_options_generate_poll_read_list_and_scoped_open_folder(self):
        self.study()
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        self.assertEqual(self.request("/robustness.js")[0], 200)
        status, _, body = self.request("/api/robustness-options", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["experiments"]), 3)
        payload = submission(report_id="REPORT-HTTP")
        status, _, _ = self.request("/api/generate-robustness-report", method="POST", headers=headers,
                                    body=json.dumps(payload))
        self.assertEqual(status, 202)
        self.assertEqual(completed(self.server.robustness)["status"], "succeeded")
        status, _, body = self.request("/api/robustness-reporting?request_id="+payload["request_id"], headers=headers)
        self.assertEqual(json.loads(body)["report_id"], "REPORT-HTTP")
        status, _, body = self.request("/api/robustness-report?report=REPORT-HTTP", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["counts"]["unique_cases"], 4)
        self.assertEqual(json.loads(body)["counts"]["recordings"], 5)
        status, _, body = self.request("/api/robustness-reports", headers=headers)
        self.assertEqual(json.loads(body)["reports"][0]["status"], "current")
        with patch.object(self.server, "folder_opener") as opener:
            status, _, _ = self.request("/api/open-robustness-folder", method="POST", headers=headers, body="{}")
            self.assertEqual(status, 200)
            opener.assert_called_once_with(self.results / "robustness/reports")
            self.assertEqual(self.request("/api/open-robustness-folder", method="POST", headers=headers,
                                          body=json.dumps({"path": str(self.root)}))[0], 400)

    def test_large_seeds_survive_dashboard_json_and_rendering(self):
        seeds = {"LARGE-A": 2**53 + 1, "LARGE-B": 2**63 - 1, "LARGE-C": 2**53, "LARGE-D": 9}
        for name, seed in seeds.items():
            self.make_experiment(name, seed)
            self.record(name)
            manifest = json.loads((self.experiments[name] / "experiment.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["baseline_config"]["seed"], seed)

        key = "EXP-LARGE-A"
        saved_single = generate_experiment_report(
            self.experiments["LARGE-A"], runs_dir=self.runs("LARGE-A"),
            output_dir=self.results / key / "reports", report_id="REPORT-SEED-SINGLE",
        )
        job, _ = self.generate(report_id="REPORT-EXACT-SEEDS", experiment_keys=[f"EXP-{name}" for name in seeds])
        saved_combined = json.loads((Path(job["directory"]) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_combined["seeds"], sorted(seeds.values()))
        headers = {"X-Dashboard-Token": self.server.token}

        def api(path):
            status, _, body = self.request(path, headers=headers)
            self.assertEqual(status, 200, body)
            return json.loads(body)

        catalog = api("/api/experiments")
        catalog["experiments"] = [item for item in catalog["experiments"] if item["key"] == key]
        view = api(f"/api/experiment?key={key}")
        options = api("/api/robustness-options")
        combined_list = api("/api/robustness-reports")
        combined = api("/api/robustness-report?report=REPORT-EXACT-SEEDS")
        experiment_report = api(f"/api/report?key={key}&report={saved_single.name}")
        ordered = [str(seed) for seed in sorted(seeds.values())]

        check_frontend("exact-seeds", {
            "catalog": catalog, "view": view, "options": options, "combined": combined,
            "combined_list": combined_list, "ordered_seeds": ordered, "selected_seed": str(seeds["LARGE-A"]),
        })

        self.assertEqual(experiment_report["experiment"]["baseline_config"]["seed"], str(seeds["LARGE-A"]))
        self.assertEqual(view["report"]["experiment"]["baseline_config"]["seed"], str(seeds["LARGE-A"]))
        self.assertEqual(combined["counts"]["seeds"], ordered)
        self.assertEqual(combined["report"]["seeds"], ordered)
        self.assertEqual(combined_list["reports"][0]["counts"]["seeds"], ordered)
        self.assertTrue(all(row["seeds"] == ordered for row in combined["report"]["summaries"]))

    def test_new_routes_keep_session_origin_shape_and_size_protections(self):
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        for path in ("/api/robustness-options", "/api/robustness-reporting", "/api/robustness-reports",
                     "/api/robustness-report?report=REPORT-HTTP"):
            self.assertEqual(self.request(path)[0], 403)
        for path in ("/api/generate-robustness-report", "/api/open-robustness-folder"):
            for altered in ({}, {**headers, "Origin": "https://example.com"}, {**headers, "Host": "example.com"}):
                self.assertEqual(self.request(path, method="POST", headers=altered, body="{}")[0], 403)
        for body in ("{", "[]", json.dumps(submission(output_dir="elsewhere")), " "*65537):
            self.assertEqual(self.request("/api/generate-robustness-report", method="POST", headers=headers, body=body)[0], 400)
        self.assertEqual(self.request("/api/robustness-reporting?request_id=bad", headers=headers)[0], 400)
        self.assertEqual(self.request("/api/robustness-report?report=..%2Foutside", headers=headers)[0], 400)
        self.assertIsNone(self.server.robustness.latest())


if __name__ == "__main__":
    unittest.main()
