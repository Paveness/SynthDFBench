import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pydantic import ValidationError

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiment_models import ExperimentPlan
from synthdfbench.experiments import generate_experiment, new_experiment_id, validate_experiment
from synthdfbench.models import EvaluationReport, GroundTruth, PluginSelection, RunConfig
from synthdfbench.plugins.builtin import NoOpMutator, SQLiteDemoGenerator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.plugins.sqlite_demo_title_bitflip import SQLiteDemoTitleBitFlipMutator
from synthdfbench.storage import read_model, sha256, staged_directory
from synthdfbench.validation import validate_case


class FailsOnLaterVariant(SQLiteDemoTitleBitFlipMutator):
    name = "fails-later"

    def mutate(self, ctx, source, source_dir, severity, options):
        if severity >= 0.2:
            raise RuntimeError("simulated later-case failure")
        return super().mutate(ctx, source, source_dir, severity, options)


class ChangesControl(SQLiteDemoTitleBitFlipMutator):
    name = "changes-control"

    def mutate(self, ctx, source, source_dir, severity, options):
        return super().mutate(ctx, source, source_dir, max(severity, 0.1), options)


class DoesNotCorrupt(NoOpMutator):
    name = "does-not-corrupt"

    def mutate(self, ctx, source, source_dir, severity, options):
        return super().mutate(ctx, source, source_dir, 0, options)


class CaseDependentGenerator(SQLiteDemoGenerator):
    name = "case-dependent"

    def generate(self, ctx, options):
        return super().generate(replace(ctx, seed=ctx.seed + (not ctx.case_id.endswith("CONTROL"))), options)


class InconsistentTruthGenerator(SQLiteDemoGenerator):
    name = "inconsistent-truth"

    def generate(self, ctx, options):
        result = super().generate(ctx, options)
        if ctx.case_id.endswith("CONTROL"):
            return result
        truth = result.ground_truth.model_dump()
        truth["records"][0]["fields"]["url"] = "https://inconsistent.test"
        return replace(result, ground_truth=GroundTruth.model_validate(truth))


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.output = self.root / "experiments"
        self.run = RunConfig(
            seed=12345, severity=0.73,
            generator=PluginSelection(name="sqlite-demo", options={"records": 200}),
            mutator=PluginSelection(name="sqlite-demo-title-bitflip"),
        )

    def generate(self, experiment_id="EXP-TEST", severities=None, **kwargs):
        return generate_experiment(self.run, self.output, experiment_id=experiment_id,
                                   severities=[0.2] if severities is None else severities, **kwargs)

    def assert_not_published(self):
        self.assertEqual([path.name for path in self.output.iterdir()], [".locks"])
        self.assertEqual(list((self.output / ".locks").iterdir()), [])

    def test_matching_control_and_multiple_levels(self):
        root = self.generate(severities=[0.4, 0.1, 0.2])
        experiment = validate_experiment(root)
        self.assertEqual(experiment.status, "generated")
        self.assertEqual([entry.severity for entry in experiment.cases], [0, 0.1, 0.2, 0.4])
        self.assertEqual(self.run.severity, 0.73)  # caller's recipe was not modified
        truth_file_hashes = set()
        changed_ids = []
        seeds = []
        for entry, changed_count in zip(experiment.cases, [0, 20, 40, 80]):
            self.assertEqual(entry.tool_status, "not_run")
            case = root / entry.case_path
            manifest = validate_case(case)
            seeds.append(manifest.stage_seeds)
            self.assertEqual(entry.manifest_sha256, sha256(case / "manifest.json"))
            self.assertTrue((root / entry.evidence_path).is_file())
            self.assertEqual(manifest.config.generator.options["records"], 200)
            connection = sqlite3.connect(root / entry.artifact_path)
            try:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("SELECT count(*) FROM visits").fetchone()[0], 200)
                changed = {row[0] for row in connection.execute(
                    "SELECT record_id FROM visits WHERE title LIKE 'Rynthetic%'"
                )}
            finally:
                connection.close()
            self.assertEqual(len(changed), changed_count)
            changed_ids.append(changed)
            truth_file_hashes.add(sha256(case / "ground_truth.json"))
        self.assertTrue(all(seed == seeds[0] for seed in seeds))
        self.assertTrue(changed_ids[1] < changed_ids[2] < changed_ids[3])
        self.assertEqual(len(truth_file_hashes), 4)  # differing case IDs, identical semantic truth
        self.assertFalse(list((self.output / ".locks").iterdir()))

    def test_repeated_recipe_matches_bytes_but_new_seed_changes_source(self):
        left, right = self.generate("EXP-A"), self.generate("EXP-B")
        a, b = validate_experiment(left), validate_experiment(right)
        self.assertEqual(a.clean_sha256, b.clean_sha256)
        self.assertEqual(a.ground_truth_content_sha256, b.ground_truth_content_sha256)
        self.assertEqual(sha256(left / a.cases[1].artifact_path), sha256(right / b.cases[1].artifact_path))
        self.run = RunConfig.model_validate({**self.run.model_dump(), "seed": 42})
        different = validate_experiment(self.generate("EXP-C"))
        self.assertNotEqual(a.clean_sha256, different.clean_sha256)

    def test_invalid_plan_and_plugins_fail_before_creating_output(self):
        for levels in ([], [0], [-0.1], [1.1], [float("nan")], [float("inf")],
                       [True], ["0.2"], [0.2, 0.2]):
            with self.subTest(levels=levels), self.assertRaises(ValidationError):
                self.generate(severities=levels)
            self.assertFalse(self.output.exists())
        for identifier in ("../escape", "EXP-A/B", "", "lowercase", "EXP-" + "A" * 41):
            with self.subTest(identifier=identifier), self.assertRaises(ValidationError):
                self.generate(identifier)
            self.assertFalse(self.output.exists())
        for selection, message in ((PluginSelection(name="noop"), "choose a corruption mutator"),
                                   (PluginSelection(name="missing"), "unknown mutator")):
            self.run = RunConfig.model_validate({**self.run.model_dump(), "mutator": selection})
            with self.assertRaisesRegex(SynthDFBenchError, message):
                self.generate()
            self.assertFalse(self.output.exists())
        self.run = RunConfig(generator=PluginSelection(name="sqlite-demo", options={"recrods": 3}))
        with self.assertRaises(ValidationError):
            self.generate()
        self.assertFalse(self.output.exists())

    def test_auto_ids_and_maximum_length_id(self):
        ids = {new_experiment_id() for _ in range(100)}
        self.assertEqual(len(ids), 100)
        for identifier in ids:
            ExperimentPlan(experiment_id=identifier, severities=[1.0])
        experiment = validate_experiment(self.generate("EXP-" + "A" * 40, severities=[1.0]))
        self.assertEqual(experiment.cases[1].severity, 1)

    def test_existing_and_reserved_experiment_preserved(self):
        root = self.generate()
        before = {path.relative_to(root): sha256(path) for path in root.rglob("*") if path.is_file()}
        with self.assertRaisesRegex(SynthDFBenchError, "already exists"):
            self.generate()
        self.assertEqual(before, {path.relative_to(root): sha256(path) for path in root.rglob("*") if path.is_file()})
        with staged_directory(self.output, "EXP-LOCK", kind="experiment"):
            with self.assertRaisesRegex(SynthDFBenchError, "reserved"):
                self.generate("EXP-LOCK")

    def test_failure_after_control_and_first_variant_publishes_nothing(self):
        registry = default_registry()
        registry.register("mutator", FailsOnLaterVariant())
        self.run = RunConfig.model_validate({**self.run.model_dump(), "mutator": {"name": "fails-later"}})
        with self.assertRaisesRegex(SynthDFBenchError, "simulated later-case failure"):
            self.generate(severities=[0.1, 0.2], registry=registry)
        self.assert_not_published()

    def test_mismatched_evidence_truth_control_and_no_corruption_are_rejected(self):
        for kind, plugin, message in (
            ("generator", CaseDependentGenerator(), "clean evidence differs"),
            ("generator", InconsistentTruthGenerator(), "ground-truth contents differ"),
            ("mutator", ChangesControl(), "zero-severity control changed"),
            ("mutator", DoesNotCorrupt(), "positive severity produced unchanged"),
        ):
            with self.subTest(plugin=plugin.name):
                registry = default_registry()
                registry.register(kind, plugin)
                self.run = RunConfig(
                    generator=PluginSelection(name="sqlite-demo", options={"records": 200}),
                    mutator=PluginSelection(name="sqlite-demo-title-bitflip"),
                )
                data = self.run.model_dump()
                data[kind]["name"] = plugin.name
                self.run = RunConfig.model_validate(data)
                with self.assertRaisesRegex(SynthDFBenchError, message):
                    self.generate(registry=registry)
                self.assert_not_published()

    def test_truncation_is_valid_experiment_even_when_database_is_unreadable(self):
        self.run = RunConfig.model_validate({**self.run.model_dump(), "mutator": {"name": "sqlite-tail-truncate"}})
        root = self.generate()
        experiment = validate_experiment(root)
        before = (root / experiment.cases[0].artifact_path).stat().st_size
        after = (root / experiment.cases[1].artifact_path).stat().st_size
        self.assertLess(after, before)
        self.assertEqual(experiment.cases[1].tool_status, "not_run")

    def test_payload_and_experiment_checksum_tampering_is_detected(self):
        root = self.generate("EXP-PAYLOAD")
        entry = validate_experiment(root).cases[1]
        with (root / entry.artifact_path).open("ab") as stream:
            stream.write(b"tamper")
        with self.assertRaisesRegex(SynthDFBenchError, "integrity check"):
            validate_experiment(root)
        root = self.generate("EXP-REPORT")
        (root / "experiment.sha256").write_text("invalid", encoding="utf-8")
        with self.assertRaisesRegex(SynthDFBenchError, "experiment.sha256"):
            validate_experiment(root)

    def test_case_link_and_baseline_tampering_is_detected(self):
        for field, value, message in (
            ("manifest_sha256", "0" * 64, "manifest hash"),
            ("artifact_path", "cases/wrong/history.sqlite", "input paths"),
            ("baseline_seed", 999, "baseline disagrees"),
            ("ground_truth_content_sha256", "0" * 64, "ground-truth contents differ"),
        ):
            root = self.generate("EXP-" + field.upper())
            path = root / "experiment.json"
            report = json.loads(path.read_text(encoding="utf-8"))
            if field == "baseline_seed":
                report["baseline_config"]["seed"] = value
            elif field == "ground_truth_content_sha256":
                report[field] = value
            else:
                report["cases"][1][field] = value
            path.write_text(json.dumps(report), encoding="utf-8")
            (root / "experiment.sha256").write_text(f"{sha256(path)}  experiment.json\n", encoding="utf-8")
            with self.subTest(field=field), self.assertRaisesRegex(SynthDFBenchError, message):
                validate_experiment(root)

    def test_existing_evaluator_works_without_changing_experiment(self):
        root = self.generate()
        entry = validate_experiment(root).cases[1]
        # Diagnostic export from SQLite: this is NOT an Autopsy test or result.
        connection = sqlite3.connect(root / entry.artifact_path)
        try:
            cursor = connection.execute("SELECT * FROM visits")
            export = self.root / "diagnostic.csv"
            with export.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow([column[0] for column in cursor.description])
                writer.writerows(cursor)
        finally:
            connection.close()
        report_path = evaluate_case(root / entry.case_path, export)
        report = read_model(report_path, EvaluationReport)
        self.assertEqual(report.metrics.true_positives, 160)
        self.assertEqual(report.metrics.false_positives, 40)
        self.assertEqual(report.metrics.false_negatives, 40)
        validate_experiment(root)

    def test_cli_config_overrides_paths_validation_and_failures(self):
        config_dir = self.root / "configuration"
        config_dir.mkdir()
        config = config_dir / "recipe.toml"
        config.write_text(
            'output_dir = "unused-single-cases"\n[run]\nseed = 7\nseverity = 0.9\n'
            '[run.generator]\nname = "sqlite-demo"\n[run.generator.options]\nrecords = 10\n'
            '[run.mutator]\nname = "sqlite-demo-title-bitflip"\n', encoding="utf-8",
        )

        def cli(*args):
            return subprocess.run([sys.executable, "-m", "synthdfbench", *args],
                                  cwd=self.root, capture_output=True, text=True)

        args = ("experiment", "--config", str(config), "--experiment-id", "EXP-CLI",
                "--severities", "0.2", "--records", "200", "--seed", "12345")
        result = cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        root = Path(result.stdout.strip())
        self.assertEqual(root, self.output / "EXP-CLI")
        self.assertFalse((config_dir / "unused-single-cases").exists())
        experiment = validate_experiment(root)
        self.assertEqual(experiment.baseline_config.seed, 12345)
        self.assertEqual(experiment.baseline_config.generator.options["records"], 200)
        self.assertEqual(cli("validate-experiment", str(root)).returncode, 0)
        self.assertEqual(cli("validate", str(root / experiment.cases[0].case_path)).returncode, 0)
        self.assertEqual(cli(*args).returncode, 1)
        invalid = cli("experiment", "--config", str(config), "--severities", "0", "--output-dir", "bad")
        self.assertEqual(invalid.returncode, 1)
        self.assertNotIn("Traceback", invalid.stderr)
        self.assertFalse((self.root / "bad").exists())
        self.assertEqual(cli("experiment").returncode, 2)


if __name__ == "__main__":
    unittest.main()
