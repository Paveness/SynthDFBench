import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.models import EvaluationReport, GroundTruth
from synthdfbench.pipeline import generate_case
from synthdfbench.storage import read_model, sha256
from synthdfbench.validation import validate_case


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.case = generate_case(Settings(output_dir=self.root), case_id="CASE-EVAL")
        truth = read_model(self.case / "ground_truth.json", GroundTruth)
        self.rows = [{"record_id": record.record_id, **record.fields} for record in truth.records]
        self.results = self.root / "results.csv"

    def write_results(self, rows):
        with self.results.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(self.rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def report(self, rows):
        self.write_results(rows)
        return read_model(evaluate_case(self.case, self.results), EvaluationReport)

    def test_perfect_recovery_and_provenance(self):
        manifest_hash = sha256(self.case / "manifest.json")
        report = self.report(self.rows)
        self.assertEqual(report.metrics.true_positives, 10)
        self.assertEqual(report.metrics.f1, 1)
        self.assertEqual(report.results_sha256, sha256(self.results))
        self.assertEqual(report.ground_truth_sha256, sha256(self.case / "ground_truth.json"))
        self.assertEqual(sha256(self.case / "manifest.json"), manifest_hash)
        validate_case(self.case)

    def test_wrong_values_unknown_ids_and_missing_records(self):
        report = self.report([
            self.rows[0],
            {**self.rows[1], "url": "https://incorrect.test"},
            {**self.rows[2], "record_id": "unknown"},
        ])
        self.assertEqual(report.metrics.true_positives, 1)
        self.assertEqual(report.metrics.false_positives, 2)
        self.assertEqual(report.metrics.false_negatives, 9)
        self.assertAlmostEqual(report.metrics.precision, 1 / 3)
        self.assertAlmostEqual(report.metrics.recall, 0.1)

    def test_empty_export_has_zero_recall(self):
        report = self.report([])
        self.assertEqual(report.metrics.true_positives, 0)
        self.assertEqual(report.metrics.false_negatives, 10)
        self.assertEqual(report.metrics.f1, 0)

    def test_duplicate_ids_rejected_instead_of_double_counted(self):
        self.write_results([self.rows[0], self.rows[0]])
        with self.assertRaisesRegex(SynthDFBenchError, "duplicate"):
            evaluate_case(self.case, self.results)

    def test_bad_headers_and_rows_rejected(self):
        for content in (
            "record_id\n1\n", "record_id,record_id\n1,1\n",
            ",".join(self.rows[0]) + "\n1,only-two-columns\n",
        ):
            with self.subTest(content=content):
                self.results.write_text(content, encoding="utf-8")
                with self.assertRaises(SynthDFBenchError):
                    evaluate_case(self.case, self.results)

    def test_report_will_not_overwrite_existing_file(self):
        self.write_results(self.rows)
        target = self.root / "report.json"
        evaluate_case(self.case, self.results, output=target)
        before = target.read_bytes()
        with self.assertRaises(FileExistsError):
            evaluate_case(self.case, self.results, output=target)
        self.assertEqual(target.read_bytes(), before)


class CLITests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "synthdfbench", *args],
            capture_output=True, text=True, check=False,
        )

    def test_cli_end_to_end_and_failure_exit_code(self):
        with tempfile.TemporaryDirectory() as temp:
            result = self.run_cli("generate", "--output-dir", temp, "--case-id", "CASE-CLI")
            self.assertEqual(result.returncode, 0, result.stderr)
            case = Path(result.stdout.strip())
            self.assertTrue(case.is_dir())
            self.assertIn("stage=generator", result.stderr)
            self.assertEqual(self.run_cli("validate", str(case)).returncode, 0)
            self.assertNotEqual(
                self.run_cli("generate", "--output-dir", temp, "--case-id", "CASE-CLI").returncode, 0,
            )
            export = Path(temp) / "export.csv"
            script = Path(__file__).resolve().parents[1] / "examples/export_demo_results.py"
            result = subprocess.run(
                [sys.executable, str(script), str(case), "--output", str(export)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            result = self.run_cli("evaluate", str(case), "--results", str(export))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(read_model(Path(result.stdout.strip()), EvaluationReport).metrics.f1, 1)

    def test_plugin_listing_is_machine_readable(self):
        result = self.run_cli("plugins")
        self.assertEqual(result.returncode, 0, result.stderr)
        names = {plugin["name"] for plugin in json.loads(result.stdout)["generator"]}
        self.assertIn("sqlite-demo", names)
        self.assertIn("sqlite-chrome-history", names)

    def test_bad_config_and_unknown_plugin_fail_clearly(self):
        for args in (("generate", "--seed", "-1"), ("generate", "--mutator", "missing")):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 1)
            self.assertIn("ERROR", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

