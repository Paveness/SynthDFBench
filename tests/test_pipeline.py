import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from pydantic import ValidationError

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import ArtifactSet, GroundTruth, PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.base import GenerationResult
from synthdfbench.plugins.builtin import NoOpMutator, SQLiteDemoGenerator, ZipBundleBuilder
from synthdfbench.plugins.registry import default_registry
from synthdfbench.storage import read_model, sha256, staged_case
from synthdfbench.validation import validate_case


class ExplodingMutator(NoOpMutator):
    name = "exploding"

    def mutate(self, ctx, source, source_dir, severity, options):
        (ctx.work_dir / "partial").write_text("partial", encoding="utf-8")
        raise RuntimeError("simulated plugin failure")


class DestructiveMutator(NoOpMutator):
    name = "destructive"

    def mutate(self, ctx, source, source_dir, severity, options):
        (source_dir / source.primary).write_bytes(b"changed")
        return super().mutate(ctx, source, source_dir, severity, options)


class DestructiveBuilder(ZipBundleBuilder):
    name = "destructive-builder"

    def build(self, ctx, source, source_dir, options):
        result = super().build(ctx, source, source_dir, options)
        (source_dir / source.primary).write_bytes(b"changed")
        return result


class SidecarGenerator(SQLiteDemoGenerator):
    name = "sidecar-demo"

    def generate(self, ctx, options):
        result = super().generate(ctx, options)
        sidecar = "history.sqlite-wal"
        (ctx.work_dir / sidecar).write_bytes(b"synthetic-sidecar-fixture")
        return GenerationResult(
            artifacts=ArtifactSet(
                format="sqlite", primary=result.artifacts.primary,
                files=[*result.artifacts.files, sidecar],
            ),
            ground_truth=result.ground_truth,
        )


class MissingOutputGenerator(SQLiteDemoGenerator):
    name = "missing"

    def generate(self, ctx, options):
        result = super().generate(ctx, options)
        (ctx.work_dir / result.artifacts.primary).unlink()
        return result


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.settings = Settings(output_dir=self.root / "cases")

    def generate(self, case_id="CASE-TEST", **kwargs):
        return generate_case(self.settings, case_id=case_id, **kwargs)

    def test_complete_case_truth_and_evidence_separation(self):
        path = self.generate()
        manifest = validate_case(path)
        self.assertEqual(manifest.config.generator.options, {"records": 10})
        truth = read_model(path / "ground_truth.json", GroundTruth)
        connection = sqlite3.connect(path / manifest.clean.primary)
        try:
            rows = connection.execute(
                "SELECT record_id, url, title, visit_count, visited_at FROM visits ORDER BY rowid"
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(len(rows), len(truth.records))
        for row, record in zip(rows, truth.records):
            self.assertEqual(row, (
                record.record_id, record.fields["url"], record.fields["title"],
                record.fields["visit_count"], record.fields["visited_at"],
            ))
        with zipfile.ZipFile(path / manifest.evidence.primary) as archive:
            self.assertEqual(archive.namelist(), ["history.sqlite"])
            self.assertEqual(
                archive.read("history.sqlite"), (path / manifest.mutated.primary).read_bytes(),
            )
        self.assertIn("validation passed", (path / "run.log").read_text())
        self.assertFalse(list((self.root / "cases" / ".locks").iterdir()))

    def test_evidence_bytes_repeat_in_same_environment_but_run_ids_differ(self):
        first, second = self.generate("CASE-A"), self.generate("CASE-B")
        left, right = validate_case(first), validate_case(second)
        for bundle_name in ("clean", "mutated", "evidence"):
            a, b = getattr(left, bundle_name), getattr(right, bundle_name)
            self.assertEqual(sha256(first / a.primary), sha256(second / b.primary))
        self.assertEqual(
            read_model(first / "ground_truth.json", GroundTruth).records,
            read_model(second / "ground_truth.json", GroundTruth).records,
        )
        self.assertNotEqual(sha256(first / "manifest.json"), sha256(second / "manifest.json"))

    def test_different_seed_changes_evidence(self):
        first = self.generate("CASE-A")
        self.settings = Settings(output_dir=self.settings.output_dir, run=RunConfig(seed=999))
        second = self.generate("CASE-B")
        self.assertNotEqual(
            sha256(first / "artifacts/clean/history.sqlite"),
            sha256(second / "artifacts/clean/history.sqlite"),
        )

    def test_existing_case_is_preserved(self):
        first = self.generate()
        before = (first / "manifest.json").read_bytes()
        with self.assertRaisesRegex(SynthDFBenchError, "already exists"):
            self.generate()
        self.assertEqual((first / "manifest.json").read_bytes(), before)
        validate_case(first)

    def test_reserved_case_id_cannot_be_reused(self):
        with staged_case(self.settings.output_dir, "CASE-LOCK") as (staging, _):
            (staging / "marker").write_text("ok")
            with self.assertRaisesRegex(SynthDFBenchError, "reserved"):
                with staged_case(self.settings.output_dir, "CASE-LOCK"):
                    self.fail("second writer acquired reservation")

    def test_unknown_plugin_fails_before_creating_output(self):
        self.settings = Settings(
            output_dir=self.settings.output_dir,
            run=RunConfig(generator=PluginSelection(name="missing")),
        )
        with self.assertRaisesRegex(SynthDFBenchError, "unknown generator"):
            self.generate()
        self.assertFalse(self.settings.output_dir.exists())

    def test_invalid_plugin_options_fail_before_output(self):
        self.settings = Settings(
            output_dir=self.settings.output_dir,
            run=RunConfig(generator=PluginSelection(name="sqlite-demo", options={"recrods": 3})),
        )
        with self.assertRaises(ValidationError):
            self.generate()
        self.assertFalse(self.settings.output_dir.exists())

    def test_noop_rejects_nonzero_severity(self):
        self.settings = Settings(output_dir=self.settings.output_dir, run=RunConfig(severity=0.1))
        with self.assertRaisesRegex(SynthDFBenchError, "severity 0"):
            self.generate()
        self.assertFalse((self.settings.output_dir / "CASE-TEST").exists())

    def test_failed_and_destructive_plugins_never_publish(self):
        for kind, plugin, message in (
            ("mutator", ExplodingMutator(), "simulated plugin failure"),
            ("mutator", DestructiveMutator(), "modified the clean"),
            ("image_builder", DestructiveBuilder(), "modified the mutated"),
            ("generator", MissingOutputGenerator(), "missing or unsafe"),
        ):
            with self.subTest(plugin=plugin.name):
                registry = default_registry()
                registry.register(kind, plugin)
                self.settings = Settings(
                    output_dir=self.root / plugin.name,
                    run=RunConfig.model_validate({kind: {"name": plugin.name}}),
                )
                with self.assertRaisesRegex(SynthDFBenchError, message):
                    self.generate(registry=registry)
                self.assertEqual(
                    [path.name for path in self.settings.output_dir.iterdir()], [".locks"],
                )
                self.assertFalse(list((self.settings.output_dir / ".locks").iterdir()))

    def test_bundle_preserves_sidecar_files(self):
        registry = default_registry()
        registry.register("generator", SidecarGenerator())
        self.settings = Settings(
            output_dir=self.settings.output_dir,
            run=RunConfig(generator=PluginSelection(name="sidecar-demo")),
        )
        path = self.generate(registry=registry)
        manifest = validate_case(path)
        self.assertEqual(len(manifest.clean.files), 2)
        with zipfile.ZipFile(path / manifest.evidence.primary) as archive:
            self.assertEqual(archive.namelist(), ["history.sqlite", "history.sqlite-wal"])

    def test_tampered_payload_is_detected(self):
        path = self.generate()
        with (path / "artifacts/mutated/history.sqlite").open("ab") as stream:
            stream.write(b"tampered")
        with self.assertRaisesRegex(SynthDFBenchError, "integrity check"):
            validate_case(path)

    def test_tampered_checksum_file_is_detected(self):
        path = self.generate()
        (path / "checksums.sha256").write_text("invalid", encoding="utf-8")
        with self.assertRaisesRegex(SynthDFBenchError, "checksums.sha256"):
            validate_case(path)

    def test_cross_document_ids_and_seeds_are_validated(self):
        for file_name, key, value, message in (
            ("ground_truth.json", "case_id", "CASE-OTHER", "case IDs disagree"),
            ("manifest.json", "stage_seeds", {}, "stage seeds disagree"),
        ):
            with self.subTest(file=file_name):
                path = self.generate(f"CASE-{key.upper()}")
                target = path / file_name
                data = json.loads(target.read_text(encoding="utf-8"))
                data[key] = value
                target.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(SynthDFBenchError, message):
                    validate_case(path)

