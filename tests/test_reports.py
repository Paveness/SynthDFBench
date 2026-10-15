import csv
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.report_models import ExperimentReport
from synthdfbench.reports import collect_experiment_report, generate_experiment_report
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.experiment = generate_experiment(
            RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 20}),
                      mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
            self.root / "experiments", severities=[0.1, 0.2, 0.4], experiment_id="EXP-REPORT",
        )
        self.runs = self.root / "results/EXP-REPORT/runs"
        self.output = self.root / "reports"
        self.tool = ToolDetails(name="Autopsy", version="4.23.1",
                                settings={"ingest_modules": ["File Type Identification"]})

    def case(self, label):
        return self.experiment / "cases" / f"CASE-REPORT-{label}"

    def record(self, label, *, suffix="001", status="success", scored=True, tool=None,
               input_kind="artifact", policy=None, notes="", empty=False):
        case = self.case(label)
        run_id = f"RUN-{label}-{suffix}"
        observation = RunObservation(tool=tool or self.tool, status=status, notes=notes,
                                     error="Test interruption" if status != "success" else None)
        if status == "failed":
            return record_tool_run(case, observation, run_id=run_id, output_dir=self.runs)
        export = self.root / f"{run_id}.csv"
        with closing(sqlite3.connect(case / "artifacts/mutated/history.sqlite")) as connection:
            cursor = connection.execute("SELECT * FROM visits ORDER BY record_id")
            with export.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow([column[0] for column in cursor.description])
                if not empty:
                    writer.writerows(cursor)
        evaluation = None
        if policy is not None:
            evaluation = evaluate_case(case, export, output=self.root / f"{run_id}.json")
            data = json.loads(evaluation.read_text(encoding="utf-8"))
            data["matching_policy"] = policy
            evaluation.write_text(json.dumps(data), encoding="utf-8")
        return record_tool_run(case, observation, results_path=export,
            evaluate=scored and evaluation is None, evaluation_path=evaluation, input_kind=input_kind,
            run_id=run_id, output_dir=self.runs)

    def all_runs(self):
        for label in ("CONTROL", "M001", "M002", "M003"):
            self.record(label)

    def collect(self, **kwargs):
        return collect_experiment_report(self.experiment, runs_dir=self.runs, **kwargs)

    def generate(self, **kwargs):
        options = dict(runs_dir=self.runs, output_dir=self.output, report_id="REPORT-TEST")
        options.update(kwargs)
        return generate_experiment_report(self.experiment, **options)

    def hashes(self, root):
        return {str(path.relative_to(root)): sha256(path) for path in root.rglob("*") if path.is_file()}

    def test_matching_control_and_variants_in_all_formats_with_provenance(self):
        self.all_runs()
        before = self.hashes(self.experiment), self.hashes(self.runs)
        root = self.generate(tool="autopsy")
        report = read_model(root / "report.json", ExperimentReport)
        self.assertEqual([row.run.metrics.f1 for row in report.rows], [1, .9, .8, .6])
        self.assertEqual([row.f1_change_from_control for row in report.rows], [0, -.1, -.2, -.4])
        self.assertTrue(all(row.control_run_id == "RUN-CONTROL-001" for row in report.rows))
        self.assertEqual(report.groups[0].tool, self.tool)
        self.assertEqual(report.experiment_sha256, sha256(self.experiment / "experiment.json"))
        self.assertTrue(all(row.run.performed_at is None for row in report.rows))
        self.assertEqual((self.hashes(self.experiment), self.hashes(self.runs)), before)
        with (root / "report.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[2]["f1"], "0.8")
        self.assertEqual(rows[2]["f1_change_from_control"], "-0.2")
        self.assertEqual(rows[2]["performed_at"], "")
        markdown = (root / "report.md").read_text(encoding="utf-8")
        self.assertIn("Recorded attempts: 4; scored: 4; success: 4", markdown)
        self.assertIn("field-fidelity exercise", markdown)
        self.assertIn("CASE-REPORT-M003", markdown)
        for line in (root / "checksums.sha256").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(sha256(root / name), digest)

    def test_failed_unscored_and_missing_attempts_keep_scores_unavailable(self):
        self.record("CONTROL")
        self.record("M001", status="failed")
        self.record("M002", scored=False)
        root = self.generate()
        report = read_model(root / "report.json", ExperimentReport)
        self.assertEqual([row.status for row in report.rows], ["success", "failed", "success", "not_recorded"])
        self.assertTrue(all(row.evaluation is None for row in report.rows[1:]))
        self.assertTrue(all(row.f1_change_from_control is None for row in report.rows[1:]))
        with (root / "report.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([row["f1"] for row in rows], ["1.0", "", "", ""])
        self.assertEqual(rows[1]["error"], "Test interruption")
        self.assertIn("CASE-REPORT-M003: no recorded attempt", (root / "report.md").read_text())

    def test_partial_attempt_with_valid_zero_score_remains_numeric(self):
        self.record("CONTROL")
        self.record("M001", status="partial", empty=True)
        row = self.collect().rows[1]
        self.assertEqual(row.status, "partial")
        self.assertEqual(row.evaluation.metrics.f1, 0)
        self.assertEqual(row.f1_change_from_control, -1)

    def test_repeated_attempts_are_all_retained_and_duplicate_controls_are_ambiguous(self):
        self.all_runs()
        self.record("M001", suffix="002")
        self.record("CONTROL", suffix="002")
        report = self.collect()
        self.assertEqual(len(report.rows), 6)
        self.assertTrue(all(row.comparison == "multiple_matching_controls" for row in report.rows))
        self.assertTrue(all(row.f1_change_from_control is None for row in report.rows))

    def test_tool_version_settings_and_input_kind_split_groups(self):
        self.record("CONTROL")
        self.record("M001", tool=ToolDetails(name="Autopsy", version="different", settings=self.tool.settings))
        self.record("M002", tool=ToolDetails(name="Autopsy", version="4.23.1", settings={}))
        self.record("M003", input_kind="evidence")
        report = self.collect()
        self.assertEqual(len(report.groups), 4)
        self.assertEqual(len(report.rows), 16)
        variants = [row for row in report.rows if row.run and row.role == "corrupted"]
        self.assertTrue(all(row.comparison == "no_matching_scored_control" for row in variants))

    def test_unknown_metadata_does_not_imply_matching_test_conditions(self):
        self.record("CONTROL", tool=ToolDetails(name="Autopsy"))
        self.record("M001", tool=ToolDetails(name="Autopsy"))
        report = self.collect()
        self.assertEqual(report.rows[1].comparison, "tool_metadata_unknown")
        self.assertIsNone(report.rows[1].f1_change_from_control)

    def test_changed_matching_policy_or_partial_control_prevents_comparison(self):
        self.record("CONTROL")
        self.record("M001", policy="Different scoring rules")
        self.assertEqual(self.collect().rows[1].comparison, "no_matching_scored_control")
        other = ToolDetails(name="Other tool", version="1", settings={})
        self.record("CONTROL", suffix="OTHER", tool=other, status="partial")
        self.record("M001", suffix="OTHER", tool=other)
        report = self.collect(tool="Other tool")
        self.assertTrue(all(row.comparison == "no_matching_scored_control" for row in report.rows if row.run))

    def test_empty_runs_and_unknown_tool_filter_fail_clearly(self):
        with self.assertRaisesRegex(SynthDFBenchError, "runs directory does not exist"):
            self.generate()
        self.runs.mkdir(parents=True)
        with self.assertRaisesRegex(SynthDFBenchError, "no matching recorded runs"):
            self.generate()
        self.record("CONTROL")
        with self.assertRaisesRegex(SynthDFBenchError, "no matching recorded runs"):
            self.generate(tool="Unknown")
        with self.assertRaises(ValueError):
            self.generate(tool=" ")
        self.assertFalse(self.output.exists())

    def test_duplicate_run_ids_and_incomplete_published_run_are_rejected(self):
        run = self.record("CONTROL")
        copy = self.runs / "copied-run"
        shutil.copytree(run, copy)
        with self.assertRaisesRegex(SynthDFBenchError, "duplicate run ID"):
            self.generate()
        # Rename the test copy to unpublished staging; it is no longer a published candidate.
        copy.rename(self.runs / ".stage-test")
        (self.runs / "RUN-BROKEN").mkdir()
        with self.assertRaisesRegex(SynthDFBenchError, "missing or unsafe"):
            self.generate()
        self.assertFalse(self.output.exists())

    def test_foreign_experiment_and_tampered_export_are_rejected(self):
        run = self.record("CONTROL")
        path = run / "run.json"
        original = path.read_bytes()
        data = json.loads(original)
        data["experiment"]["experiment_id"] = "EXP-FOREIGN"
        path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(SynthDFBenchError, "does not belong"):
            self.generate()
        path.write_bytes(original)
        (run / "exports/RUN-CONTROL-001.csv").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(SynthDFBenchError, "integrity"):
            self.generate()
        self.assertFalse(self.output.exists())

    def test_source_change_during_render_prevents_publication(self):
        run = self.record("CONTROL")
        from synthdfbench.reports import render_markdown

        def changed_render(report):
            text = render_markdown(report)
            (run / "run.json").write_bytes((run / "run.json").read_bytes() + b" ")
            return text

        with patch("synthdfbench.reports.render_markdown", side_effect=changed_render):
            with self.assertRaises(SynthDFBenchError):
                self.generate()
        self.assertEqual(list(self.output.iterdir()), [self.output / ".locks"])
        self.assertEqual(list((self.output / ".locks").iterdir()), [])

    def test_existing_report_ids_and_input_directories_are_protected(self):
        self.record("CONTROL")
        root = self.generate()
        before = self.hashes(root)
        with self.assertRaisesRegex(SynthDFBenchError, "already exists"):
            self.generate()
        self.assertEqual(self.hashes(root), before)
        for output in (self.experiment / "reports", self.runs / "reports"):
            with self.assertRaisesRegex(SynthDFBenchError, "outside generated"):
                self.generate(output_dir=output)
        with self.assertRaises(ValidationError):
            self.generate(report_id="REPORT-../invalid")

    def test_relocated_experiment_uses_supplied_paths(self):
        self.all_runs()
        moved = self.root / "relocated"
        self.experiment.rename(moved)
        self.experiment = moved
        report = self.collect()
        self.assertEqual(len(report.rows), 4)
        self.assertEqual(report.rows[2].f1_change_from_control, -.2)

    def test_exported_text_is_literal_and_json_preserves_original_notes(self):
        note = '=HYPERLINK("https://example.test") | <script>\nsecond line'
        self.record("CONTROL", notes=note)
        root = self.generate()
        report = read_model(root / "report.json", ExperimentReport)
        self.assertEqual(report.rows[0].run.notes, note)
        with (root / "report.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["notes"], "'" + note)
        markdown = (root / "report.md").read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;", markdown)
        self.assertNotIn("<script>", markdown)
        self.assertIn("\\|", markdown)

    def test_cli_generates_default_report_location_and_preserves_duplicate(self):
        self.all_runs()
        args = [sys.executable, "-m", "synthdfbench", "report-experiment", str(self.experiment),
                "--tool", "AUTOPSY", "--report-id", "REPORT-CLI"]
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        root = Path(result.stdout.strip())
        self.assertEqual(root, self.root / "results/EXP-REPORT/reports/REPORT-CLI")
        self.assertEqual(len(read_model(root / "report.json", ExperimentReport).rows), 4)
        result = subprocess.run(args, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
