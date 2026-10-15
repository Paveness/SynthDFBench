import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from synthdfbench.config import Settings
from synthdfbench.models import EvaluationReport, GroundTruth
from synthdfbench.pipeline import generate_case
from synthdfbench.storage import read_model
from synthdfbench.tool_runs import validate_tool_run


class Member5CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.case = generate_case(Settings(output_dir=self.root), case_id="CASE-MEMBER5-CLI")
        truth = read_model(self.case / "ground_truth.json", GroundTruth)
        self.export = self.root / "export.csv"
        fields = ["Source ID", *truth.records[0].fields]
        with self.export.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows({"Source ID": record.record_id, **record.fields} for record in truth.records)
        self.options = self.root / "adapter.json"
        self.options.write_text(json.dumps({"column_map": {"record_id": "Source ID"}}), encoding="utf-8")

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "synthdfbench", *map(str, args)],
                              cwd=self.root, capture_output=True, text=True)

    def test_evaluate_reads_adapter_options_and_persists_diagnostics(self):
        result = self.cli("evaluate", self.case, "--results", self.export,
                          "--evaluator", "generic-csv", "--evaluator-options", self.options)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = read_model(Path(result.stdout.strip()), EvaluationReport)
        self.assertEqual(report.metrics.true_positives, 10)
        self.assertEqual(report.diagnostics["resolved_column_map"]["record_id"], "Source ID")
        self.assertEqual(report.diagnostics["result_rows"], 10)

    def test_record_run_preserves_adapter_options_and_diagnostics(self):
        result = self.cli("record-run", self.case, "--tool", "Synthetic CSV fixture",
                          "--status", "success", "--results", self.export, "--evaluate",
                          "--evaluator", "generic-csv", "--evaluator-options", self.options)
        self.assertEqual(result.returncode, 0, result.stderr)
        root = Path(result.stdout.strip())
        run = validate_tool_run(root)
        self.assertEqual(run.metrics.f1, 1)
        report = read_model(root / run.evaluation.path, EvaluationReport)
        self.assertEqual(report.parameters["column_map"], {"record_id": "Source ID"})
        self.assertIsNotNone(report.diagnostics)

    def test_invalid_options_fail_without_publishing_evaluation(self):
        for content in ('[]', '{bad', '{"unexpected_option":true}'):
            with self.subTest(content=content):
                self.options.write_text(content, encoding="utf-8")
                result = self.cli("evaluate", self.case, "--results", self.export,
                                  "--evaluator", "generic-csv", "--evaluator-options", self.options)
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse((self.case / "evaluations").exists())

    def test_options_require_inline_evaluation_when_recording(self):
        result = self.cli("record-run", self.case, "--tool", "Fixture", "--status", "success",
                          "--results", self.export, "--evaluator-options", self.options)
        self.assertEqual(result.returncode, 1)
        self.assertIn("require --evaluate", result.stderr)


if __name__ == "__main__":
    unittest.main()
