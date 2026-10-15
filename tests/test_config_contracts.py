import json
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from synthdfbench.config import load_config
from synthdfbench.ids import new_case_id, stage_seed, validate_case_id
from synthdfbench.models import (
    ArtifactSet, GroundTruth, Metrics, MutationChange, Record, RunConfig, relative_path,
)
from synthdfbench.plugins.builtin import SQLiteDemoGenerator
from synthdfbench.plugins.registry import Registry
from synthdfbench.schema_export import SCHEMAS, schema_for
from synthdfbench.errors import SynthDFBenchError


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        config = load_config()
        self.assertEqual(config.run.seed, 12345)
        self.assertTrue(config.output_dir.is_absolute())

    def test_file_relative_paths_and_cli_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.toml"
            path.write_text(
                'output_dir = "result"\n[run]\nseed = 77\n'
                '[run.generator]\nname = "sqlite-demo"\n'
                '[run.generator.options]\nrecords = 7\n',
                encoding="utf-8",
            )
            config = load_config(path, {"seed": 42, "records": 3})
            self.assertEqual(config.output_dir, Path(temp).resolve() / "result")
            self.assertEqual(config.run.seed, 42)
            self.assertEqual(config.run.generator.options["records"], 3)
            override = load_config(path, {"output_dir": "elsewhere", "seed": None})
            self.assertEqual(override.output_dir, Path.cwd() / "elsewhere")
            self.assertEqual(override.run.seed, 77)

    def test_plugin_switch_discards_incompatible_options(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.toml"
            path.write_text(
                '[run.generator]\nname = "sqlite-demo"\n'
                '[run.generator.options]\nrecords = 7\n', encoding="utf-8",
            )
            self.assertEqual(
                load_config(path, {"generator": "other"}).run.generator.options, {},
            )

    def test_reject_unknown_fields_and_bad_values(self):
        for data in (
            {"sead": 1}, {"seed": -1}, {"seed": "123"}, {"seed": True},
            {"seed": 2**63}, {"severity": 1.1}, {"severity": float("nan")},
            {"severity": "0.2"}, {"severity": True},
            {"schema_version": "2.0"},
        ):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                RunConfig.model_validate(data)

    def test_invalid_toml_is_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bad.toml"
            path.write_text("[run", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)


class ContractTests(unittest.TestCase):
    def test_ids_and_independent_stage_seeds(self):
        ids = {new_case_id() for _ in range(100)}
        self.assertEqual(len(ids), 100)
        for case_id in ids:
            self.assertEqual(validate_case_id(case_id), case_id)
        for bad in ("../escape", "CASE-../X", "CASE-A/B", "lowercase"):
            with self.assertRaises(ValidationError):
                validate_case_id(bad)
        self.assertEqual(stage_seed(7, "generator"), stage_seed(7, "generator"))
        self.assertNotEqual(stage_seed(7, "generator"), stage_seed(7, "mutator"))

    def test_portable_relative_paths(self):
        self.assertEqual(relative_path("nested/history.sqlite-wal"), "nested/history.sqlite-wal")
        for path in ("../x", "/tmp/x", "C:/x", "a\\b", "a//b", "./x", "NUL", "con.txt", "a."):
            with self.subTest(path=path), self.assertRaises(ValueError):
                relative_path(path)

    def test_bundle_and_truth_require_unique_members(self):
        with self.assertRaises(ValidationError):
            ArtifactSet(format="sqlite", primary="x", files=["y"])
        with self.assertRaises(ValidationError):
            ArtifactSet(format="sqlite", primary="x", files=["x", "x"])
        with self.assertRaises(ValidationError):
            GroundTruth(
                case_id="CASE-TEST", artifact_type="sqlite", profile="demo",
                records=[Record(record_id="1", fields={}), Record(record_id="1", fields={})],
            )

    def test_byte_ranges_and_metrics_are_consistent(self):
        with self.assertRaises(ValidationError):
            MutationChange(file="x", operation="overwrite", offset=5)
        self.assertEqual(Metrics.from_counts(0, 0, 0).f1, 0)
        metrics = Metrics.from_counts(2, 1, 2)
        self.assertAlmostEqual(metrics.precision, 2 / 3)
        self.assertEqual(metrics.recall, 0.5)
        with self.assertRaises(ValidationError):
            Metrics.model_validate({**metrics.model_dump(), "f1": 1})

    def test_registry_rejects_wrong_types_and_duplicate_names(self):
        registry = Registry()
        registry.register("generator", SQLiteDemoGenerator())
        with self.assertRaises(SynthDFBenchError):
            registry.register("generator", SQLiteDemoGenerator())
        with self.assertRaises(SynthDFBenchError):
            registry.register("mutator", SQLiteDemoGenerator())

    def test_checked_in_schemas_match_models(self):
        root = Path(__file__).resolve().parents[1] / "schemas"
        for name, model in SCHEMAS.items():
            with self.subTest(name=name):
                saved = json.loads((root / f"{name}.schema.json").read_text(encoding="utf-8"))
                self.assertEqual(saved, schema_for(model))
