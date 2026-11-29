import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from pydantic import ValidationError
from synthdfbench.dashboard_creation import CreationJobs
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiment_models import ExperimentManifest, ExperimentPlan
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import EvaluationReport, GroundTruth, PluginSelection, RunConfig
from synthdfbench.plugins.sqlite_extraction import COLUMNS, ROWS, TABLE, expected_records, verify_database
from synthdfbench.reports import generate_experiment_report
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from test_dashboard_creation import recipe, wait_done


class SQLiteExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = RunConfig(generator=PluginSelection(name="sqlite-extraction-fixture"))
        self.experiment = generate_experiment(self.config, self.root / "experiments",
            experiment_id="EXP-EXTRACT", severities=[], mode="extraction")
        self.case = self.experiment / "cases/CASE-EXTRACT-CONTROL"
        self.database = self.case / "artifacts/mutated/extraction.sqlite"

    def export(self, rows=ROWS, name="synthetic-check.csv", columns=COLUMNS):
        # Explicit test-only output. Never represents an actual Autopsy attempt.
        path = self.root / name
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows(rows)
        return path

    def evaluate(self, export, **options):
        path = evaluate_case(self.case, export, evaluator=PluginSelection(name="sqlite-extraction-csv", options=options))
        return read_model(path, EvaluationReport)

    def test_physical_fixture_matches_declared_truth_and_contains_no_answers(self):
        published = json.loads((Path(__file__).resolve().parents[1] / "examples/sqlite-extraction-expected.json").read_text(encoding="utf-8"))
        self.assertEqual(published["records"], [r.model_dump() for r in expected_records()])
        self.assertEqual(published["expected_metrics"]["true_positives"], len(ROWS))
        experiment = validate_experiment(self.experiment)
        self.assertEqual(experiment.mode, "extraction")
        self.assertEqual(len(experiment.cases), 1)
        self.assertEqual(experiment.cases[0].severity, 0)
        verify_database(self.database)
        truth = read_model(self.case / "ground_truth.json", GroundTruth)
        self.assertEqual(truth.records, expected_records())
        with closing(sqlite3.connect(self.database)) as con:
            rows = con.execute(f"SELECT * FROM {TABLE} ORDER BY record_id").fetchall()
            self.assertEqual(rows, list(ROWS))
            self.assertEqual(len(rows), 12)
            self.assertEqual(rows[2][2], 'He said "hello"')
            self.assertEqual(rows[4][2], "中文 日本語")
            self.assertEqual(rows[5][2:4], ("", 0))
            self.assertEqual(rows[6][2], "  Keep these spaces  ")
            self.assertEqual(rows[7][1], rows[8][1])
            self.assertEqual(rows[10][3], 2147483647)
        self.assertEqual(sha256(self.database), sha256(self.case / "artifacts/clean/extraction.sqlite"))
        with zipfile.ZipFile(self.case / "evidence/evidence.zip") as package:
            self.assertEqual(package.namelist(), ["extraction.sqlite"])
        self.assertEqual(json.loads((self.case / "mutation.json").read_text())["changes"], [])

    def test_correct_reordered_output_passes_and_preserves_inputs(self):
        export = self.export(reversed(ROWS))
        before = sha256(self.database), sha256(export), sha256(self.case / "ground_truth.json")
        report = self.evaluate(export)
        self.assertEqual(report.metrics.true_positives, 12)
        self.assertEqual(report.metrics.f1, 1)
        self.assertEqual(report.diagnostics["extraction_test"]["outcome"], "pass")
        self.assertEqual(before, (sha256(self.database), sha256(export), sha256(self.case / "ground_truth.json")))

    def test_bare_quotes_in_an_unquoted_title_are_rejected(self):
        export = self.export()
        correct = b'"He said ""hello"""'
        raw = export.read_bytes()
        self.assertEqual(raw.count(correct), 1)
        malformed = raw.replace(correct, b'He said "hello"')
        export.write_bytes(malformed)

        # Python's strict reader gives the same field value for this invalid serialization.
        with export.open(encoding="utf-8", newline="") as stream:
            self.assertEqual(list(csv.reader(stream, strict=True))[3][2], ROWS[2][2])
        with self.assertRaisesRegex(SynthDFBenchError, r"CSV.*line 4"):
            self.evaluate(export)
        self.assertEqual(export.read_bytes(), malformed)

    def test_new_attachment_validates_raw_csv_even_with_legacy_evaluation(self):
        export = self.export()
        score = self.evaluate(export).model_dump(mode="json")
        score["evaluator"]["version"] = "1.0.0"
        score["matching_policy"] = "Synthetic legacy fixed-fixture evaluation."
        prior = self.root / "synthetic-legacy-evaluation.json"
        prior.write_text(json.dumps(score), encoding="utf-8")
        out = self.root / "results/EXP-EXTRACT/runs"
        observation = RunObservation(
            tool=ToolDetails(name="Synthetic test reader", version="1", settings={}),
            status="success", notes="Synthetic fixed-fixture export.",
        )

        run = record_tool_run(self.case, observation, results_path=export, evaluation_path=prior,
                              run_id="RUN-VALID-LEGACY", output_dir=out)
        self.assertEqual(validate_tool_run(run).metrics.true_positives, 12)

        malformed = export.read_bytes().replace(b'"He said ""hello"""', b'He said "hello"')
        export.write_bytes(malformed)
        score["results_sha256"] = sha256(export)
        prior.write_text(json.dumps(score), encoding="utf-8")
        with self.assertRaisesRegex(SynthDFBenchError, r"CSV.*line 4"):
            record_tool_run(self.case, observation, results_path=export, evaluation_path=prior,
                            run_id="RUN-MALFORMED-LEGACY", output_dir=out)
        self.assertFalse((out / "RUN-MALFORMED-LEGACY").exists())
        self.assertEqual(export.read_bytes(), malformed)
        self.assertEqual(validate_tool_run(run).metrics.true_positives, 12)

    def test_valid_quotes_unicode_and_multiline_extra_column_pass(self):
        export = self.root / "synthetic-multiline.csv"
        with export.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow((*COLUMNS, "extra"))
            for row in ROWS:
                writer.writerow((*row, 'Note, "quoted" 中文\r\nActual second line.'))
        self.assertEqual(self.evaluate(export).diagnostics["extraction_test"]["outcome"], "pass")

    def test_missing_wrong_extra_duplicate_and_empty_exports_fail(self):
        wrong = list(ROWS)
        wrong[0] = (*wrong[0][:2], "Wrong title", *wrong[0][3:])
        extra = ("9999", "https://unexpected.test", "Extra", 1, "2026-01-01T00:00:00Z")
        for rows, expected in [(ROWS[:-1], (11, 0, 1)), (wrong, (11, 1, 1)),
                               ((*ROWS, extra), (12, 1, 0)), ((*ROWS, ROWS[0]), (12, 1, 0)),
                               ([], (0, 0, 12))]:
            with self.subTest(expected=expected):
                report = self.evaluate(self.export(rows))
                m = report.metrics
                self.assertEqual((m.true_positives, m.false_positives, m.false_negatives), expected)
                self.assertEqual(report.diagnostics["extraction_test"]["outcome"], "fail")

    def test_significant_spaces_unicode_empty_text_and_ids_cannot_be_silently_changed(self):
        for index, column, value in [(6, 2, "Keep these spaces"), (4, 2, "??"),
                                      (5, 2, "NULL"), (0, 0, "1"), (0, 4, "2026-01-01")]:
            with self.subTest(index=index, column=column):
                changed = [list(row) for row in ROWS]
                changed[index][column] = value
                report = self.evaluate(self.export(changed))
                self.assertEqual(report.metrics.true_positives, 11)
                self.assertEqual(report.diagnostics["extraction_test"]["outcome"], "fail")

    def test_incomplete_headers_and_scoring_overrides_are_rejected(self):
        with self.assertRaises(SynthDFBenchError):
            self.evaluate(self.export([row[:2] for row in ROWS], columns=COLUMNS[:2]))
        with self.assertRaises(ValidationError):
            self.evaluate(self.export(), compare_fields=["url"])

    def test_fixed_fixture_is_seed_independent_and_existing_experiment_is_preserved(self):
        other = generate_experiment(RunConfig(seed=77, generator=self.config.generator),
            self.root / "experiments", experiment_id="EXP-OTHER", severities=[], mode="extraction")
        self.assertEqual(sha256(self.database), sha256(other / "cases/CASE-OTHER-CONTROL/artifacts/mutated/extraction.sqlite"))
        before = sha256(self.experiment / "experiment.json")
        with self.assertRaises(SynthDFBenchError):
            generate_experiment(self.config, self.root / "experiments", experiment_id="EXP-EXTRACT",
                                severities=[], mode="extraction")
        self.assertEqual(sha256(self.experiment / "experiment.json"), before)

    def test_explicit_extraction_mode_does_not_weaken_corruption_contract(self):
        for mode, levels in [("corruption", []), ("extraction", [.2]), ("other", [])]:
            with self.subTest(mode=mode), self.assertRaises(ValidationError):
                ExperimentPlan(experiment_id="EXP-BAD", mode=mode, severities=levels)
        with self.assertRaises(SynthDFBenchError):
            generate_experiment(RunConfig(mutator=PluginSelection(name="sqlite-tail-truncate")),
                self.root / "bad", severities=[], mode="extraction")
        data = validate_experiment(self.experiment).model_dump()
        data["mode"] = "corruption"
        with self.assertRaises(ValidationError):
            ExperimentManifest.model_validate(data)
        self.assertFalse((self.root / "bad").exists())

    def test_old_corruption_manifest_without_mode_still_validates(self):
        other = generate_experiment(RunConfig(mutator=PluginSelection(name="sqlite-tail-truncate")),
            self.root / "experiments", experiment_id="EXP-OLD", severities=[.2])
        path = other / "experiment.json"
        data = json.loads(path.read_text()); data.pop("mode")
        path.write_text(json.dumps(data))
        (other / "experiment.sha256").write_text(f"{sha256(path)}  experiment.json\n")
        self.assertEqual(validate_experiment(other).mode, "corruption")

    def test_record_and_report_show_task_outcome_without_corruption_delta(self):
        run = record_tool_run(self.case, RunObservation(tool=ToolDetails(name="Synthetic test reader", version="1", settings={}),
            status="success", notes="Unit test, not an Autopsy observation"),
            results_path=self.export(), evaluator=PluginSelection(name="sqlite-extraction-csv"), evaluate=True,
            output_dir=self.root / "results/EXP-EXTRACT/runs")
        report_dir = generate_experiment_report(self.experiment, runs_dir=run.parent,
            output_dir=self.root / "results/EXP-EXTRACT/reports")
        report = DashboardStore(self.root).read_saved_report("EXP-EXTRACT", report_dir.name)
        self.assertEqual(report.rows[0].comparison, "extraction_only")
        self.assertIsNone(report.rows[0].f1_change_from_control)
        self.assertIn("PASS", (report_dir / "report.md").read_text())
        view = DashboardStore(self.root).load("EXP-EXTRACT")
        self.assertEqual(view["extraction_test"]["record_count"], 12)
        self.assertEqual(view["saved_reports"][0]["status"], "current")

    def test_wrong_fixture_and_truth_are_rejected(self):
        with closing(sqlite3.connect(self.database)) as con:
            con.execute(f"UPDATE {TABLE} SET title='Modified' WHERE record_id='0001'"); con.commit()
        with self.assertRaises(SynthDFBenchError):
            verify_database(self.database)
        with self.assertRaises(SynthDFBenchError):
            self.evaluate(self.export())

    def test_gui_job_and_cli_create_clean_experiment(self):
        jobs = CreationJobs(DashboardStore(self.root))
        self.addCleanup(jobs.close)
        jobs.start(recipe(experiment_id="EXP-GUI", mode="extraction", severities=[],
            generator={"name": "sqlite-extraction-fixture"}, mutator={"name": "noop"}))
        job = wait_done(jobs)
        self.assertEqual(job["status"], "succeeded", job["message"])
        self.assertEqual(job["case_count"], 1)
        result = subprocess.run([sys.executable, "-m", "synthdfbench", "experiment", "--clean-only",
            "--generator", "sqlite-extraction-fixture", "--mutator", "noop", "--experiment-id", "EXP-CLI"],
            cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(validate_experiment(Path(result.stdout.strip())).mode, "extraction")
