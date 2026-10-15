import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from contextlib import closing

from pydantic import ValidationError

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.storage import sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case


class ToolRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.case = generate_case(Settings(output_dir=self.root / "cases"), case_id="CASE-RUN")
        self.results = self.root / "export.csv"
        self.export_database(self.case, self.results)
        self.output = self.root / "runs"
        self.observation = RunObservation(
            tool=ToolDetails(name="Autopsy", version="4.23.1",
                             settings={"ingest_modules": ["File Type Identification"]}),
            status="success",
        )

    def export_database(self, case, target):
        # Test fixture only: real-world runs use exports produced by the external tool.
        with closing(sqlite3.connect(case / "artifacts/mutated/history.sqlite")) as connection:
            cursor = connection.execute("SELECT * FROM visits ORDER BY record_id")
            with target.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow([column[0] for column in cursor.description])
                writer.writerows(cursor)

    def record(self, **kwargs):
        options = dict(results_path=self.results, output_dir=self.output, run_id="RUN-TEST")
        options.update(kwargs)
        return record_tool_run(self.case, self.observation, **options)

    def hashes(self, root):
        return {str(path.relative_to(root)): sha256(path) for path in root.rglob("*") if path.is_file()}

    def rewrite_record(self, root, update):
        path = root / "run.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        update(data)
        path.write_text(json.dumps(data), encoding="utf-8")
        (root / "run.sha256").write_text(f"{sha256(path)}  run.json\n", encoding="utf-8")

    def test_existing_evaluation_is_archived_with_metadata_and_originals_preserved(self):
        report = evaluate_case(self.case, self.results, output=self.root / "score.json")
        before = self.hashes(self.case)
        result_hash, report_hash = sha256(self.results), sha256(report)
        root = self.record(evaluation_path=report)
        run = validate_tool_run(root)
        self.assertEqual(run.tool, self.observation.tool)
        self.assertEqual(run.recording_method, "manual")
        self.assertIsNone(run.performed_at)
        self.assertIsNone(run.experiment)
        self.assertEqual(run.metrics.true_positives, 10)
        self.assertEqual(run.input_bundle.primary, "artifacts/mutated/history.sqlite")
        self.assertEqual(sha256(root / run.results.path), result_hash)
        self.assertEqual(sha256(root / run.evaluation.path), report_hash)
        self.assertEqual(sha256(self.results), result_hash)
        self.assertEqual(sha256(report), report_hash)
        self.assertEqual(self.hashes(self.case), before)

    def test_archives_survive_original_export_move_and_case_relocation(self):
        root = self.record(evaluate=True)
        self.results.rename(self.root / "moved.csv")
        validate_tool_run(root)
        relocated = self.root / "relocated" / self.case.name
        relocated.parent.mkdir()
        self.case.rename(relocated)
        self.assertEqual(validate_tool_run(root, case_dir=relocated).metrics.f1, 1)

    def test_partial_export_has_reason_and_scores_only_observed_rows(self):
        lines = self.results.read_text(encoding="utf-8").splitlines()
        self.results.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
        observation = RunObservation(tool=self.observation.tool, status="partial",
                                     error="Export stopped after nine rows")
        root = record_tool_run(self.case, observation, results_path=self.results,
                               evaluate=True, output_dir=self.output)
        run = validate_tool_run(root)
        self.assertEqual(run.status, "partial")
        self.assertEqual(run.metrics.true_positives, 9)
        self.assertEqual(run.metrics.false_negatives, 1)

    def test_failed_attempt_has_no_score_and_keeps_diagnostic(self):
        diagnostic = self.root / "error.txt"
        diagnostic.write_text("Example viewer exception", encoding="utf-8")
        observation = RunObservation(tool=ToolDetails(name="Test tool"), status="failed",
                                     error="No table available; export failed")
        root = record_tool_run(self.case, observation, output_dir=self.output, attachments=[diagnostic])
        run = validate_tool_run(root)
        self.assertIsNone(run.results)
        self.assertIsNone(run.evaluation)
        self.assertIsNone(run.metrics)
        self.assertIsNone(run.tool.version)
        self.assertIsNone(run.tool.settings)
        self.assertEqual((root / run.attachments[0].path).read_bytes(), diagnostic.read_bytes())
        self.assertFalse((root / "exports").exists())

    def test_inconsistent_outcomes_and_unknown_status_are_rejected(self):
        for status, error in (("partial", None), ("failed", None), ("success", "failure"), ("other", None)):
            with self.subTest(status=status), self.assertRaises(ValidationError):
                RunObservation(tool=self.observation.tool, status=status, error=error)
        with self.assertRaisesRegex(ValueError, "require results"):
            self.record(results_path=None)
        failed = RunObservation(tool=self.observation.tool, status="failed", error="No export")
        with self.assertRaisesRegex(ValueError, "cannot have"):
            record_tool_run(self.case, failed, results_path=self.results, output_dir=self.output)
        self.assertFalse(self.output.exists())

    def test_actual_test_timestamp_requires_timezone_and_cannot_be_future(self):
        with self.assertRaises(ValidationError):
            RunObservation(tool=self.observation.tool, status="success", performed_at="2026-01-01T12:00:00")
        future = datetime.now(timezone.utc) + timedelta(days=1)
        observation = RunObservation(tool=self.observation.tool, status="success", performed_at=future)
        with self.assertRaisesRegex(ValueError, "future"):
            record_tool_run(self.case, observation, results_path=self.results, output_dir=self.output)
        past = datetime.now(timezone.utc) - timedelta(days=1)
        observation = RunObservation(tool=self.observation.tool, status="success", performed_at=past)
        root = record_tool_run(self.case, observation, results_path=self.results, output_dir=self.output)
        self.assertEqual(validate_tool_run(root).performed_at, past)

    def test_wrong_report_case_truth_export_name_or_hash_is_rejected(self):
        report = evaluate_case(self.case, self.results, output=self.root / "score.json")
        original = json.loads(report.read_text(encoding="utf-8"))
        for field, value in (("case_id", "CASE-OTHER"), ("ground_truth_sha256", "0" * 64),
                             ("results_name", "other.csv"), ("results_sha256", "0" * 64)):
            with self.subTest(field=field):
                report.write_text(json.dumps({**original, field: value}), encoding="utf-8")
                with self.assertRaises(SynthDFBenchError):
                    self.record(evaluation_path=report)
                self.assertFalse(self.output.exists())

    def test_success_status_does_not_imply_perfect_score(self):
        run_config = RunConfig(severity=0.2, mutator=PluginSelection(name="sqlite-demo-title-bitflip"))
        case = generate_case(Settings(output_dir=self.root / "cases", run=run_config), case_id="CASE-BITFLIP")
        self.export_database(case, self.results)
        root = record_tool_run(case, self.observation, results_path=self.results, evaluate=True,
                               output_dir=self.output)
        run = validate_tool_run(root)
        self.assertEqual(run.status, "success")
        self.assertEqual(run.metrics.f1, 0.8)

    def test_no_evaluation_means_no_metrics_and_header_only_export_can_score_zero(self):
        run = validate_tool_run(self.record())
        self.assertIsNone(run.metrics)
        self.assertIsNone(run.evaluation)
        header = self.results.read_text(encoding="utf-8").splitlines()[0]
        self.results.write_text(header + "\n", encoding="utf-8")
        run = validate_tool_run(self.record(run_id="RUN-EMPTY", evaluate=True))
        self.assertEqual(run.status, "success")
        self.assertEqual(run.metrics.recall, 0)

    def test_bad_csv_or_copy_failure_never_publishes_run(self):
        self.results.write_text("invalid\n", encoding="utf-8")
        with self.assertRaises(SynthDFBenchError):
            self.record(evaluate=True)
        self.assertEqual(list(self.output.iterdir()), [self.output / ".locks"])
        self.assertEqual(list((self.output / ".locks").iterdir()), [])
        with patch("synthdfbench.tool_runs._capture", side_effect=OSError("copy failed")):
            with self.assertRaises(OSError):
                self.record()
        self.assertFalse((self.output / "RUN-TEST").exists())

    def test_changed_source_during_capture_aborts(self):
        from synthdfbench.tool_runs import _capture

        def changed_capture(root, item):
            Path(item.source_path).write_text("changed during recording", encoding="utf-8")
            _capture(root, item)

        with patch("synthdfbench.tool_runs._capture", side_effect=changed_capture):
            with self.assertRaisesRegex(SynthDFBenchError, "changed while recording"):
                self.record()
        self.assertFalse((self.output / "RUN-TEST").exists())

    def test_existing_run_and_generated_directories_are_protected(self):
        root = self.record()
        before = self.hashes(root)
        with self.assertRaisesRegex(SynthDFBenchError, "already exists"):
            self.record()
        self.assertEqual(self.hashes(root), before)
        with self.assertRaisesRegex(SynthDFBenchError, "outside generated"):
            self.record(output_dir=self.case / "runs")
        with self.assertRaises(ValidationError):
            self.record(run_id="RUN-../escape")

    def test_tampered_captured_files_and_record_are_detected(self):
        diagnostic = self.root / "error.txt"
        diagnostic.write_text("diagnostic", encoding="utf-8")
        root = self.record(evaluate=True, attachments=[diagnostic])
        for name in ("exports/export.csv", "evaluation.json", "attachments/001-error.txt", "run.json"):
            with self.subTest(name=name):
                path = root / name
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaises(SynthDFBenchError):
                    validate_tool_run(root)
                path.write_bytes(original)
        (root / "run.sha256").write_text("0" * 64 + "  run.json\n", encoding="utf-8")
        with self.assertRaises(SynthDFBenchError):
            validate_tool_run(root)

    def test_cross_document_input_and_metrics_mismatches_are_detected(self):
        root = self.record(evaluate=True)
        original = (root / "run.json").read_text(encoding="utf-8")
        updates = [
            lambda data: data["input_files"][0].update(sha256="0" * 64),
            lambda data: data["case"].update(manifest_sha256="0" * 64),
            lambda data: data.update(metrics={"true_positives": 0, "false_positives": 0,
                                             "false_negatives": 10, "precision": 0, "recall": 0, "f1": 0}),
        ]
        for update in updates:
            (root / "run.json").write_text(original, encoding="utf-8")
            self.rewrite_record(root, update)
            with self.assertRaises(SynthDFBenchError):
                validate_tool_run(root)

    def test_evidence_selection_records_container_instead_of_database(self):
        run = validate_tool_run(self.record(input_kind="evidence"))
        self.assertEqual(run.input_bundle, validate_case(self.case).evidence)
        self.assertEqual(run.input_files[0].path, "evidence/evidence.zip")

    def test_case_payload_tampering_invalidates_run(self):
        root = self.record()
        with (self.case / "artifacts/mutated/history.sqlite").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaises(SynthDFBenchError):
            validate_tool_run(root)

    def test_experiment_association_preserves_generation_and_supports_relocation(self):
        experiment = generate_experiment(
            RunConfig(mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
            self.root / "experiments", severities=[0.2], experiment_id="EXP-RUN",
        )
        manifest = validate_experiment(experiment)
        case = experiment / manifest.cases[0].case_path
        self.export_database(case, self.results)
        before = self.hashes(experiment)
        root = record_tool_run(case, self.observation, results_path=self.results, evaluate=True,
                               output_dir=self.output)
        run = validate_tool_run(root)
        self.assertEqual(run.experiment.experiment_id, "EXP-RUN")
        self.assertEqual(self.hashes(experiment), before)
        with self.assertRaisesRegex(SynthDFBenchError, "does not belong"):
            self.record(experiment_dir=experiment)
        with self.assertRaisesRegex(SynthDFBenchError, "outside generated"):
            record_tool_run(case, self.observation, results_path=self.results, output_dir=experiment / "runs")
        moved = self.root / "moved-experiment"
        experiment.rename(moved)
        validate_tool_run(root, case_dir=moved / manifest.cases[0].case_path)

    def test_cli_records_settings_evaluates_and_validates(self):
        settings = self.root / "settings.json"
        settings.write_text(json.dumps(self.observation.tool.settings), encoding="utf-8-sig")
        result = self.cli("record-run", str(self.case), "--tool", "Autopsy", "--tool-version", "4.23.1",
                          "--settings-file", str(settings), "--status", "success", "--results",
                          str(self.results), "--evaluate", "--run-id", "RUN-CLI")
        self.assertEqual(result.returncode, 0, result.stderr)
        root = Path(result.stdout.strip())
        self.assertEqual(root, self.root / "results/CASE-RUN/runs/RUN-CLI")
        self.assertEqual(validate_tool_run(root).tool, self.observation.tool)
        result = self.cli("validate-run", str(root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Verified RUN-CLI", result.stdout)

    def test_cli_failure_is_recorded_without_inventing_metrics(self):
        result = self.cli("record-run", str(self.case), "--tool", "Test tool", "--status", "failed",
                          "--error", "No table to export")
        self.assertEqual(result.returncode, 0, result.stderr)
        run = validate_tool_run(Path(result.stdout.strip()))
        self.assertIsNone(run.metrics)
        self.assertIsNone(run.tool.settings)

    def test_cli_invalid_settings_and_flags_fail_without_publishing(self):
        settings = self.root / "settings.json"
        base = ("record-run", str(self.case), "--tool", "Autopsy", "--status", "success",
                "--results", str(self.results))
        for content in ("{bad json", "[]", '{"value": NaN}'):
            settings.write_text(content, encoding="utf-8")
            result = self.cli(*base, "--settings-file", str(settings))
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.cli(*base, "--evaluator", "demo-csv").returncode, 1)
        self.assertEqual(self.cli(*base, "--evaluate", "--evaluation", "file.json").returncode, 2)
        self.assertFalse((self.root / "results").exists())

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "synthdfbench", *args], cwd=self.root,
                              capture_output=True, text=True, check=False)
