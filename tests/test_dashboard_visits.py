"""Dashboard and reference-helper acceptance checks for Chrome visits."""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from synthdfbench import doctor
from synthdfbench.cli import main
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_extraction import ExtractionJobs
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.plugins.registry import default_registry
from synthdfbench.storage import read_model
from synthdfbench.experiment_models import ExperimentManifest
from synthdfbench.models import GroundTruth


def run_config(generator, mutator="noop", *, records=3, severity=0):
    return RunConfig(seed=12345, severity=severity,
        generator=PluginSelection(name=generator, options={"records": records}),
        mutator=PluginSelection(name=mutator),
        image_builder=PluginSelection(name="zip-bundle"))


def experiment(root: Path, generator, *, records=3):
    return generate_experiment(run_config(generator, records=records), root,
        severities=[], experiment_id=f"EXP-{generator.upper().replace('-', '_')}",
        mode="extraction", registry=default_registry())


class DashboardVisitsTests(unittest.TestCase):
    def test_descriptor_is_derived_from_experiment_truth_and_counts_urls_separately(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            exp_dir = experiment(root / "experiments", "sqlite-chrome-visits", records=3)
            store = DashboardStore(root, experiments_dir=root / "experiments", results_dir=root / "results")
            data = store.load(exp_dir.name)
            self.assertEqual(data["integrity"], "verified", data["integrity_error"])
            task = data["chrome_visits_test"]
            self.assertEqual(task["task_id"], "CHROME-VISITS-EXTRACTION-001")
            self.assertEqual((task["table"], task["columns"], task["evaluator"]),
                ("visits", ["id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration"],
                 "chrome-visits-csv"))
            self.assertEqual(task["url_count"], 3)
            self.assertGreater(task["record_count"], task["url_count"])
            self.assertEqual(task["expected_metrics"]["true_positives"], task["record_count"])
            truth_path = exp_dir / "cases" / data["cases"][0]["case_id"] / "ground_truth.json"
            truth = read_model(truth_path, GroundTruth)
            self.assertEqual(task["record_count"], len(truth.records))
            self.assertNotIn("visit_time", json.dumps(data["cases"]))

    def test_visits_and_url_cases_are_eligible_for_their_fixed_table_methods(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            exp_root = root / "experiments"
            visits = experiment(exp_root, "sqlite-chrome-visits", records=3)
            urls = experiment(exp_root, "sqlite-chrome-history", records=3)
            store = DashboardStore(root, experiments_dir=exp_root)
            jobs = ExtractionJobs(store)
            self.addCleanup(jobs.close)
            visit_case = read_model(visits / "experiment.json", ExperimentManifest).cases[0]
            url_case = read_model(urls / "experiment.json", ExperimentManifest).cases[0]
            visit_selection = jobs.options(visits.name, visit_case.case_id)
            url_selection = jobs.options(urls.name, url_case.case_id)
            self.assertTrue(visit_selection["eligible"], visit_selection["reason"])
            self.assertTrue(url_selection["eligible"], url_selection["reason"])
            self.assertEqual(visit_selection["method"]["table"], "visits")
            self.assertEqual(url_selection["method"]["table"], "urls")
            self.assertNotEqual(visit_selection["method"]["id"], url_selection["method"]["id"])

    def test_prepared_reference_is_synthetic_reference_only_and_refuses_overwrite(self):
        status = doctor.runtime_status()
        if not status["sqlite_dbstat"] or not status["sqlite_deserialize"]:
            self.skipTest("positive overwrite and reference verification require SQLite DBSTAT and deserialize")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            exp = generate_experiment(run_config("sqlite-chrome-visits",
                "member3-partial-page-overwrite", records=100, severity=.25),
                root / "experiments", severities=[.25], experiment_id="EXP-REF-TEST",
                registry=default_registry())
            from examples.prepare_chrome_visits import prepare_reference

            results = root / "results"
            expected_path = prepare_reference(exp, results)
            reference = json.loads(expected_path.read_text(encoding="utf-8"))
            self.assertTrue(reference["reference_only"])
            self.assertEqual((reference["url_count"], len(reference["records"])),
                             (100, reference["record_count"]))
            self.assertEqual(reference["evaluator_options"], {})
            result_dir = results / "EXP-REF-TEST"
            self.assertEqual(list((result_dir / "autopsy/csv").iterdir()), [])
            self.assertEqual(list((result_dir / "autopsy/observations").iterdir()), [])
            self.assertFalse(list(result_dir.rglob("run.json")))
            summary = json.loads((result_dir / "reference/preparation-summary.json").read_text())
            self.assertTrue(summary["reference_only"])
            with self.assertRaisesRegex(SynthDFBenchError, "already exists"):
                prepare_reference(exp, results)
            with self.assertRaisesRegex(SynthDFBenchError, "overlap"):
                prepare_reference(exp, exp / "results")


class VisitsCliFlowTests(unittest.TestCase):
    def test_cli_evaluate_record_and_report_use_isolated_roots_and_synthetic_export(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            experiments = root / "experiments"
            self.assertEqual(main(["experiment", "--clean-only", "--output-dir", str(experiments),
                "--experiment-id", "EXP-CLI-VISITS", "--generator", "sqlite-chrome-visits",
                "--mutator", "noop", "--records", "2"]), 0)
            exp = experiments / "EXP-CLI-VISITS"
            manifest = read_model(exp / "experiment.json", ExperimentManifest)
            case_ref = manifest.cases[0]
            case = exp / case_ref.case_path
            truth = read_model(case / "ground_truth.json", GroundTruth)
            fields = ["id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration"]
            export = root / "synthetic-visits-export.csv"
            with export.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
                writer.writerow(fields)
                for record in truth.records:
                    writer.writerow([record.record_id, record.fields["url_id"], record.fields["visit_time"],
                        record.fields["from_visit"], record.fields["transition"], "",
                        record.fields["visit_duration"]])
            evaluation = root / "evaluation.json"
            self.assertEqual(main(["evaluate", str(case), "--results", str(export),
                "--evaluator", "chrome-visits-csv", "--output", str(evaluation)]), 0)
            scored = json.loads(evaluation.read_text(encoding="utf-8"))
            self.assertEqual(scored["metrics"]["true_positives"], len(truth.records))
            self.assertEqual(scored["metrics"]["false_positives"], 0)
            runs = root / "results" / "EXP-CLI-VISITS" / "runs"
            self.assertEqual(main(["record-run", str(case), "--tool", "Synthetic test harness",
                "--status", "success", "--results", str(export), "--evaluate",
                "--evaluator", "chrome-visits-csv", "--run-id", "RUN-SYNTHETIC",
                "--output-dir", str(runs), "--experiment-dir", str(exp)]), 0)
            reports = root / "reports"
            self.assertEqual(main(["report-experiment", str(exp), "--runs-dir", str(runs),
                "--output-dir", str(reports), "--report-id", "REPORT-SYNTHETIC"]), 0)
            self.assertTrue((reports / "REPORT-SYNTHETIC/report.json").exists())
            self.assertTrue((runs / "RUN-SYNTHETIC/run.json").exists())
            self.assertTrue(export.is_relative_to(root))


if __name__ == "__main__":
    unittest.main()
