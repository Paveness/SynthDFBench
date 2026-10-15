import csv
import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.plugins.builtin import ZipBundleBuilder
from synthdfbench.plugins.registry import default_registry
from synthdfbench.robustness import (
    RobustnessReport, generate_robustness_report, render_robustness_markdown,
)
from synthdfbench.storage import read_model, sha256
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.tool = ToolDetails(name="Autopsy", version="4.23", settings={"mode": "default"})
        self.experiments = {}
        self.make_experiment("A", 111)
        self.make_experiment("B", 222)
        self.output = self.root / "reports"

    def make_experiment(self, name, seed, *, count=10, image_builder="zip-bundle", registry=None):
        experiment = generate_experiment(RunConfig(seed=seed,
            generator=PluginSelection(name="sqlite-demo", options={"records": count}),
            mutator=PluginSelection(name="sqlite-demo-title-bitflip"),
            image_builder=PluginSelection(name=image_builder)), self.root / "experiments",
            severities=[0.2, 0.4, 0.6], experiment_id=f"EXP-{name}", registry=registry)
        self.experiments[name] = experiment
        return experiment

    def runs(self, name):
        return self.root / "results" / f"EXP-{name}" / "runs"

    def record(self, name, label="CONTROL", *, suffix="001", status="success", scored=True,
               tool=None, empty=False, parameters=None, policy=None, input_kind="artifact"):
        case = self.experiments[name] / "cases" / f"CASE-{name}-{label}"
        run_id = f"RUN-{name}-{label}-{suffix}"
        observation = RunObservation(tool=tool or self.tool, status=status,
            error="Interrupted attempt" if status != "success" else None)
        if status == "failed":
            return record_tool_run(case, observation, output_dir=self.runs(name), run_id=run_id)
        export = self.root / f"{run_id}.csv"
        with closing(sqlite3.connect(case / "artifacts/mutated/history.sqlite")) as connection:
            cursor = connection.execute("SELECT * FROM visits ORDER BY record_id")
            with export.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow([column[0] for column in cursor.description])
                if not empty:
                    writer.writerows(cursor)
        evaluation = None
        if parameters is not None or policy is not None:
            evaluation = evaluate_case(case, export, output=self.root / f"{run_id}.json")
            data = json.loads(evaluation.read_text(encoding="utf-8"))
            if parameters is not None:
                data["parameters"] = parameters
            if policy is not None:
                data["matching_policy"] = policy
            evaluation.write_text(json.dumps(data), encoding="utf-8")
        return record_tool_run(case, observation, results_path=export,
            evaluate=scored and evaluation is None, evaluation_path=evaluation,
            input_kind=input_kind, output_dir=self.runs(name), run_id=run_id)

    def generate(self, names=("A", "B"), **kwargs):
        options = dict(runs_dirs=[self.runs(name) for name in names],
                       output_dir=self.output, report_id="REPORT-ROBUST-TEST")
        options.update(kwargs)
        return generate_robustness_report([self.experiments[name] for name in names], **options)

    def load(self, names=("A", "B"), **kwargs):
        return read_model(self.generate(names, **kwargs) / "report.json", RobustnessReport)

    def test_verified_multi_seed_pooling_preserves_repeated_attempts_and_provenance(self):
        for name in ("A", "B"):
            self.record(name)
            self.record(name, "M001")
        self.record("B", "M001", suffix="002", status="partial")
        root = self.generate()
        report = read_model(root / "report.json", RobustnessReport)
        self.assertEqual(report.seeds, [111, 222])
        summary = next(row for row in report.summaries if row.severity == .2 and row.scored_attempts)
        self.assertEqual(summary.seeds, [111, 222])
        self.assertEqual(summary.recorded_attempts, 3)
        self.assertEqual(summary.scored_attempts, 3)
        self.assertEqual(summary.unique_cases, 2)
        self.assertEqual(summary.partial_attempts, 1)
        self.assertEqual(summary.micro.true_positives, 24)
        self.assertEqual(summary.micro.false_positives, 6)
        self.assertEqual(summary.micro.false_negatives, 6)
        self.assertEqual(summary.micro.f1, .8)
        self.assertEqual(summary.macro_f1, .8)
        self.assertEqual(summary.f1_distribution.minimum, .8)
        self.assertEqual(summary.f1_distribution.maximum, .8)
        self.assertEqual(summary.f1_drop_from_control.count, 3)
        self.assertAlmostEqual(summary.f1_drop_from_control.mean, .2)
        self.assertAlmostEqual(summary.recall_drop_from_control.mean, .2)
        self.assertEqual(sum(len(source.rows) for source in report.sources), 9)
        self.assertEqual(sum(row.recorded_attempts for row in report.summaries), 5)
        self.assertIn("not independent", " ".join(report.interpretation))
        with (root / "attempts.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 9)
        self.assertEqual(sum(row["status"] == "not_recorded" for row in rows), 4)
        for line in (root / "checksums.sha256").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(sha256(root / name), digest)
        markdown = (root / "report.md").read_text(encoding="utf-8")
        self.assertIn("Tool comparison and severity profile", markdown)
        self.assertIn("field-fidelity exercise", markdown)

    def test_failures_unscored_and_missing_are_not_zero_scores(self):
        self.record("A")
        self.record("A", "M001", status="failed")
        self.record("A", "M002", scored=False)
        root = self.generate(("A",))
        report = read_model(root / "report.json", RobustnessReport)
        excluded = [row for row in report.summaries if row.severity > 0]
        self.assertEqual(sum(row.failed_attempts for row in excluded), 1)
        self.assertEqual(sum(row.unscored_attempts for row in excluded), 1)
        self.assertEqual(sum(row.missing_case_groups for row in excluded), 1)
        self.assertTrue(all(row.micro is None and row.macro_f1 is None for row in excluded))
        self.assertTrue(all(row.f1_drop_from_control is None for row in excluded))
        with (root / "report.csv").open(newline="", encoding="utf-8") as stream:
            rows = list(csv.DictReader(stream))
        self.assertTrue(all(row["micro_f1"] == "" for row in rows if float(row["severity"]) > 0))

    def test_partial_valid_empty_export_is_a_real_zero(self):
        self.record("A")
        self.record("A", "M001", status="partial", empty=True)
        report = self.load(("A",))
        summary = next(row for row in report.summaries if row.severity == .2)
        self.assertEqual(summary.micro.f1, 0)
        self.assertEqual(summary.partial_attempts, 1)
        self.assertEqual(summary.f1_drop_from_control.mean, 1)

    def test_tool_settings_and_evaluator_options_and_policy_isolate_scores(self):
        self.record("A")
        self.record("B", tool=ToolDetails(name="Autopsy", version="4.23", settings={"mode": "other"}))
        self.record("A", "M001", parameters={"strict": True})
        self.record("B", "M001", parameters={"strict": False})
        self.record("A", "M002", policy="alternate matching")
        self.record("B", "M002")
        report = self.load()
        scored = [row for row in report.summaries if row.scored_attempts]
        self.assertEqual(len(scored), 6)
        self.assertTrue(all(row.scored_attempts == 1 for row in scored))
        self.assertTrue(all(row.f1_drop_from_control is None for row in scored if row.role == "corrupted"))
        self.assertEqual({row.conditions["evaluator"]["options"].get("strict") for row in scored},
                         {None, True, False})

    def test_canonical_settings_and_evaluator_option_order_allow_pooling(self):
        for name, settings, parameters in (
            ("A", {"mode": "default", "limit": 3}, {"one": 1, "two": [2, 3]}),
            ("B", {"limit": 3, "mode": "default"}, {"two": [2, 3], "one": 1}),
        ):
            self.record(name, tool=ToolDetails(name="AUTOPSY" if name == "B" else "Autopsy",
                version="4.23", settings=settings), parameters=parameters)
        report = self.load()
        scored = [row for row in report.summaries if row.scored_attempts]
        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0].scored_attempts, 2)

    def test_generator_record_count_is_part_of_compatibility(self):
        self.make_experiment("C", 333, count=20)
        self.record("A")
        self.record("C")
        report = self.load(("A", "C"))
        scored = [row for row in report.summaries if row.scored_attempts]
        self.assertEqual(len(scored), 2)
        self.assertEqual({row.conditions["generator"]["options"]["records"] for row in scored}, {10, 20})

    def test_unknown_metadata_never_pools_or_selects_control(self):
        for name in ("A", "B"):
            self.record(name, tool=ToolDetails(name="Autopsy"))
            self.record(name, "M001", tool=ToolDetails(name="Autopsy"))
        report = self.load()
        scored = [row for row in report.summaries if row.scored_attempts]
        self.assertEqual(len(scored), 4)
        self.assertTrue(all(row.scored_attempts == 1 for row in scored))
        self.assertTrue(all("unknown_metadata_scope" in row.conditions for row in scored))
        self.assertTrue(all(row.f1_drop_from_control is None for row in scored))

    def test_duplicate_controls_and_partial_controls_never_supply_drops(self):
        self.record("A")
        self.record("A", suffix="002")
        self.record("A", "M001")
        self.record("B", status="partial")
        self.record("B", "M001")
        report = self.load()
        summary = next(row for row in report.summaries if row.severity == .2 and row.scored_attempts)
        self.assertEqual(summary.scored_attempts, 2)
        self.assertIsNone(summary.f1_drop_from_control)
        self.assertIsNone(summary.recall_drop_from_control)
        self.assertEqual(summary.comparison_counts,
            {"multiple_matching_controls": 1, "no_matching_scored_control": 1})

    def test_image_builder_matters_for_evidence_but_not_artifact_input(self):
        class AlternateBuilder(ZipBundleBuilder):
            name = "zip-alternate"
            version = "2.0"

        registry = default_registry()
        registry.register("image_builder", AlternateBuilder())
        self.make_experiment("C", 333, image_builder="zip-alternate", registry=registry)
        for name in ("A", "C"):
            self.record(name)
            self.record(name, suffix="EVIDENCE", input_kind="evidence")
        report = self.load(("A", "C"))
        scored = [row for row in report.summaries if row.scored_attempts]
        artifact = [row for row in scored if row.conditions["input_kind"] == "artifact"]
        evidence = [row for row in scored if row.conditions["input_kind"] == "evidence"]
        self.assertEqual(len(artifact), 1)
        self.assertEqual(artifact[0].scored_attempts, 2)
        self.assertNotIn("image_builder", artifact[0].conditions)
        self.assertEqual(len(evidence), 2)

    def test_repeated_experiment_paths_and_copies_are_rejected(self):
        self.record("A")
        for paths in ([self.experiments["A"], self.experiments["A"]],):
            with self.assertRaisesRegex(SynthDFBenchError, "duplicate experiment"):
                generate_robustness_report(paths, runs_dirs=[self.runs("A"), self.runs("A")],
                                          output_dir=self.output)
        relocated = self.root / "copied-experiment"
        shutil.copytree(self.experiments["A"], relocated)
        with self.assertRaisesRegex(SynthDFBenchError, "duplicate experiment"):
            generate_robustness_report([self.experiments["A"], relocated],
                runs_dirs=[self.runs("A"), self.runs("A")], output_dir=self.output)
        self.assertFalse(self.output.exists())

    def test_report_is_immutable_and_cannot_write_inside_sources(self):
        self.record("A")
        root = self.generate(("A",))
        before = {path.name: sha256(path) for path in root.iterdir()}
        with self.assertRaisesRegex(SynthDFBenchError, "already exists"):
            self.generate(("A",))
        self.assertEqual({path.name: sha256(path) for path in root.iterdir()}, before)
        for output in (self.experiments["A"] / "reports", self.runs("A") / "reports"):
            with self.assertRaisesRegex(SynthDFBenchError, "outside generated"):
                self.generate(("A",), output_dir=output)

    def test_source_corruption_and_new_attempt_during_render_prevent_publication(self):
        self.record("A")

        def add_attempt(report):
            text = render_robustness_markdown(report)
            self.record("A", "M001")
            return text

        with patch("synthdfbench.robustness.render_robustness_markdown", side_effect=add_attempt):
            with self.assertRaisesRegex(SynthDFBenchError, "changed while building"):
                self.generate(("A",))
        self.assertEqual(list(self.output.iterdir()), [self.output / ".locks"])
        export = next((self.runs("A") / "RUN-A-CONTROL-001/exports").iterdir())
        export.write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(SynthDFBenchError, "integrity"):
            self.generate(("A",))

    def test_invalid_empty_selection_and_run_directory_alignment(self):
        with self.assertRaisesRegex(ValueError, "at least one"):
            generate_robustness_report([])
        with self.assertRaisesRegex(ValueError, "one directory per experiment"):
            generate_robustness_report(list(self.experiments.values()), runs_dirs=[])


if __name__ == "__main__":
    unittest.main()
