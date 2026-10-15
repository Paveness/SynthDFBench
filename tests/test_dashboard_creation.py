import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import test_dashboard as http_fixtures
from synthdfbench.dashboard_creation import CreationConflict, CreationJobs
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import validate_experiment
from synthdfbench.plugins.builtin import SQLiteDemoGenerator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.storage import sha256


def recipe(**overrides):
    return {"request_id": str(uuid4()), "experiment_id": "EXP-FROM-GUI", "seed": "12345",
            "generator": {"name": "sqlite-demo", "options": {"records": 20}},
            "mutator": {"name": "sqlite-demo-title-bitflip", "options": {}},
            "image_builder": {"name": "zip-bundle", "options": {}},
            "severities": [.4, .1, .2], **overrides}


def wait_done(jobs):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        job = jobs.latest()
        if job["status"] != "running":
            return job
        time.sleep(.01)
    raise AssertionError("generation did not finish")


class CreationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.store = DashboardStore(self.root)
        self.jobs = CreationJobs(self.store)
        self.addCleanup(self.jobs.close)

    def test_real_generation_uses_existing_matching_checks_and_remains_unscored(self):
        started = self.jobs.start(recipe())
        self.assertEqual(started["status"], "running")
        self.assertEqual(started["case_count"], 4)
        job = wait_done(self.jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        root = self.root / "experiments" / job["key"]
        manifest = validate_experiment(root)
        self.assertEqual([case.severity for case in manifest.cases], [0, .1, .2, .4])
        clean = [sha256(root / c.case_path / "artifacts/clean/history.sqlite") for c in manifest.cases]
        self.assertEqual(len(set(clean)), 1)
        self.assertTrue(all(c.tool_status == "not_run" for c in manifest.cases))
        self.assertIsNone(self.store.load(job["key"])["report"])
        self.assertFalse((self.root / "results").exists())

    def test_auto_id_and_retried_request_generate_once(self):
        payload = recipe(experiment_id=None)
        first = self.jobs.start(payload)
        second = self.jobs.start(payload)
        self.assertEqual(first["experiment_id"], second["experiment_id"])
        wait_done(self.jobs)
        self.assertEqual(self.jobs.start(payload)["status"], "succeeded")
        self.assertEqual(len(self.store.list_experiments()["experiments"]), 1)
        with self.assertRaises(CreationConflict):
            self.jobs.start({**payload, "seed": "2"})

    def test_existing_experiment_is_preserved(self):
        self.jobs.start(recipe())
        wait_done(self.jobs)
        before = {str(p): sha256(p) for p in (self.root / "experiments").rglob("*") if p.is_file()}
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.jobs.start(recipe())
        self.assertEqual(before, {str(p): sha256(p) for p in (self.root / "experiments").rglob("*") if p.is_file()})

    def test_bad_values_and_unknown_fields_rejected_before_writing(self):
        bad = [dict(experiment_id="../escape"), dict(experiment_id="lowercase"),
               dict(seed="-1"), dict(seed=str(2**63)), dict(seed=12345),
               dict(severities=[0]), dict(severities=[.1, .1]), dict(severities=[float("nan")]),
               dict(severities=[1.1]), dict(severities=[]), dict(severities=[.1]*21),
               dict(output_dir=str(self.root.parent)), dict(mutator={"name": "noop"}),
               dict(generator={"name": "not-registered"}),
               dict(generator={"name": "sqlite-demo", "options": {"records": 0}}),
               dict(generator={"name": "sqlite-demo", "options": {"records": 1.5}})]
        for values in bad:
            with self.subTest(values=values), self.assertRaises((ValueError, SynthDFBenchError)):
                self.jobs.start(recipe(**values))
        self.assertFalse((self.root / "experiments").exists())
        self.assertIsNone(self.jobs.latest())

    def test_seed_preserves_all_63_bits(self):
        self.jobs.start(recipe(seed=str(2**63 - 1), severities=[.1]))
        job = wait_done(self.jobs)
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(validate_experiment(self.root / "experiments" / job["key"]).baseline_config.seed, 2**63 - 1)

    def test_one_active_job_and_status_is_safe_to_read(self):
        started, release = threading.Event(), threading.Event()
        def slow(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise RuntimeError("test release timed out")
            return self.root / "experiments" / kwargs["experiment_id"]
        self.jobs.generate = slow
        try:
            self.jobs.start(recipe())
            self.assertTrue(started.wait(2))
            copy = self.jobs.latest()
            copy["status"] = "succeeded"
            self.assertEqual(self.jobs.latest()["status"], "running")
            with self.assertRaises(CreationConflict):
                self.jobs.start(recipe(experiment_id="EXP-SECOND"))
        finally:
            release.set()
        self.assertEqual(wait_done(self.jobs)["status"], "succeeded")

    def test_plugin_failure_is_reported_and_publishes_no_experiment(self):
        with patch.object(SQLiteDemoGenerator, "generate", side_effect=RuntimeError("test generator failed")), \
             self.assertLogs("synthdfbench", level="ERROR"):
            self.jobs.start(recipe())
            job = wait_done(self.jobs)
        self.assertEqual(job["status"], "failed")
        self.assertIn("test generator failed", job["message"])
        self.assertFalse((self.root / "experiments/EXP-FROM-GUI").exists())
        self.assertEqual(self.store.list_experiments()["experiments"], [])

    def test_truncation_and_custom_output_location_are_supported(self):
        custom = self.root / "custom-evidence"
        jobs = CreationJobs(DashboardStore(self.root, experiments_dir=custom))
        self.addCleanup(jobs.close)
        jobs.start(recipe(mutator={"name": "sqlite-tail-truncate"}, severities=[.2]))
        job = wait_done(jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        self.assertEqual(len(validate_experiment(custom / job["key"]).cases), 2)
        self.assertFalse((self.root / "experiments").exists())

    def test_form_catalog_comes_from_registry(self):
        registry = default_registry()
        class AlternateGenerator(SQLiteDemoGenerator):
            name = "alternate-generator"
        registry.register("generator", AlternateGenerator())
        jobs = CreationJobs(self.store, registry=registry)
        self.addCleanup(jobs.close)
        options = jobs.options()
        self.assertIn("alternate-generator", [p["name"] for p in options["plugins"]["generator"]])
        self.assertNotIn("noop", [p["name"] for p in options["plugins"]["mutator"]])
        jobs.start(recipe(generator={"name": "alternate-generator", "options": {"records": 5}}, severities=[.2]))
        job = wait_done(jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])


class CreationHttpTests(unittest.TestCase):
    setUp = http_fixtures.DashboardHttpTests.setUp
    stop = http_fixtures.DashboardHttpTests.stop
    request = http_fixtures.DashboardHttpTests.request

    def test_authenticated_generation_and_polling(self):
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        status, _, body = self.request("/api/creation-options", headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("sqlite-demo", str(json.loads(body)))
        self.assertEqual(self.request("/creation.js")[0], 200)
        status, _, body = self.request("/api/create-experiment", method="POST", headers=headers, body=json.dumps(recipe()))
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body)["case_count"], 4)
        self.assertEqual(wait_done(self.server.creation)["status"], "succeeded")
        status, _, body = self.request("/api/creation", headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "succeeded")

    def test_creation_cannot_be_triggered_without_local_session(self):
        for headers in ({"Content-Type": "application/json"},
                        {"Content-Type": "application/json", "X-Dashboard-Token": self.server.token, "Origin": "https://example.org"},
                        {"Content-Type": "application/json", "X-Dashboard-Token": self.server.token, "Host": "example.org"}):
            self.assertEqual(self.request("/api/create-experiment", method="POST", headers=headers, body=json.dumps(recipe()))[0], 403)
        self.assertIsNone(self.server.creation.latest())
        self.assertFalse((self.root / "experiments").exists())

    def test_bad_json_and_arbitrary_output_path_rejected(self):
        headers = {"X-Dashboard-Token": self.server.token, "Content-Type": "application/json"}
        for body in ("{", "[]", json.dumps(recipe(output_dir="C:/other"))):
            self.assertEqual(self.request("/api/create-experiment", method="POST", headers=headers, body=body)[0], 400)
        self.assertIsNone(self.server.creation.latest())


if __name__ == "__main__":
    unittest.main()
