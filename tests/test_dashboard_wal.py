"""Dashboard services expose the same bounded WAL experiment and expected task."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from uuid import uuid4

from synthdfbench.dashboard_creation import CreationJobs
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.plugins.registry import default_registry
from synthdfbench.storage import sha256
from synthdfbench.wal_expectations import validate_expected_results


def _test_temp_root() -> Path:
    """Use an explicit short temp path when needed by Windows SQLite URI tests."""
    configured = os.environ.get("SYNTHDFBENCH_TEST_TMP")
    candidate = Path(configured) if configured else Path(tempfile.gettempdir())
    if any(character in str(candidate) for character in "#?%") or len(str(candidate)) > 80:
        candidate = Path.cwd()
    if not candidate.is_dir():
        raise RuntimeError(f"test temporary root does not exist: {candidate}")
    return candidate


class DashboardWalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="sdfb-dashboard-wal-", dir=_test_temp_root())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.store = DashboardStore(self.root)
        self.jobs = CreationJobs(self.store, registry=default_registry())
        self.addCleanup(self.jobs.close)

    def test_dashboard_can_create_and_inspect_a_wal_task_with_both_files(self):
        catalog = self.jobs.options()
        generators = {item["name"]: item for item in catalog["plugins"]["generator"]}
        mutators = {item["name"] for item in catalog["plugins"]["mutator"]}
        self.assertIn("sqlite-chrome-wal", generators)
        self.assertIn("sqlite-wal-tail-truncate", mutators)
        properties = generators["sqlite-chrome-wal"]["options_schema"]["properties"]
        self.assertTrue({"records", "transactions"} <= set(properties))

        started = self.jobs.start({
            "request_id": str(uuid4()), "experiment_id": "EXP-DASHBOARD-WAL",
            "seed": "12345", "mode": "corruption",
            "generator": {"name": "sqlite-chrome-wal", "options": {"records": 20, "transactions": 10}},
            "mutator": {"name": "sqlite-wal-tail-truncate", "options": {}},
            "image_builder": {"name": "zip-bundle", "options": {}},
            "severities": [0.5],
        })
        self.assertEqual(started["status"], "running")
        deadline = time.monotonic() + 30
        job = self.jobs.latest()
        while job and job["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
            job = self.jobs.latest()
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "succeeded", job["message"])

        data = self.store.load("EXP-DASHBOARD-WAL")
        self.assertEqual(data["integrity"], "verified", data["integrity_error"])
        self.assertEqual(len(data["cases"]), 2)
        for case in data["cases"]:
            task = case["wal_task"]
            self.assertEqual(task["task_id"], "SQLITE-WAL-URLS-001")
            self.assertEqual(task["total_commits"], 10)
            self.assertEqual(task["expected_rows"], 20)
            self.assertIn("active", task["scope"].lower())
            self.assertTrue(Path(case["artifact_file"]).is_file())
            self.assertTrue(Path(task["wal_file"]).is_file())
            self.assertTrue(Path(case["evidence_file"]).is_file())
            case_dir = Path(case["artifact_file"]).parents[2]
            expected = validate_expected_results(case_dir)
            self.assertEqual(task["retained_commits"], expected.retained_commits)
            self.assertEqual(task["expected_sha256"], sha256(case_dir / "expected_results.json"))
            self.assertIn("history.sqlite-wal", task["wal_file"])
            with zipfile.ZipFile(case["evidence_file"]) as archive:
                self.assertEqual(archive.namelist(), ["history.sqlite", "history.sqlite-wal"])


if __name__ == "__main__":
    unittest.main()
