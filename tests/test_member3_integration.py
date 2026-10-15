"""Integration checks for teammate source, byte audits and truth separation."""

import csv
import hashlib
import importlib.util
import json
import logging
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.models import (
    ArtifactSet, EmptyOptions, EvaluationReport, GroundTruth, MutationLog,
    PluginSelection, RunConfig,
)
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.builtin import DemoCSVEvaluator, NoOpMutator, ZipBundleBuilder
from synthdfbench.plugins.member3 import (
    ChromeHistoryOptions, Member3DatabaseTruncationMutator,
    Member3PartialPageOverwriteMutator, SQLiteChromeHistoryGenerator,
)
from synthdfbench.plugins.registry import Registry
from synthdfbench.storage import read_model, sha256
from synthdfbench.validation import validate_case


def integration_registry():
    registry = Registry()
    registry.register("generator", SQLiteChromeHistoryGenerator())
    registry.register("mutator", NoOpMutator())
    registry.register("mutator", Member3DatabaseTruncationMutator())
    registry.register("mutator", Member3PartialPageOverwriteMutator())
    registry.register("image_builder", ZipBundleBuilder())
    registry.register("evaluator", DemoCSVEvaluator())
    return registry


@unittest.skipUnless(importlib.util.find_spec("faker"), "install the member3 extra")
class Member3IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.registry = integration_registry()

    def case(self, identifier, *, mutator="noop", severity=0.0, seed=12345):
        return generate_case(
            Settings(
                output_dir=self.root / "cases",
                run=RunConfig(
                    seed=seed, severity=severity,
                    generator=PluginSelection(name="sqlite-chrome-history", options={"records": 200}),
                    mutator=PluginSelection(name=mutator),
                ),
            ),
            case_id=identifier, registry=self.registry,
        )

    def test_truth_matches_clean_chrome_tables_and_seed_repeats(self):
        first, second = self.case("CASE-ONE"), self.case("CASE-TWO")
        manifest = validate_case(first)
        truth = read_model(first / "ground_truth.json", GroundTruth)
        self.assertEqual(truth.records, read_model(second / "ground_truth.json", GroundTruth).records)
        self.assertEqual(sha256(first / manifest.clean.primary), sha256(second / manifest.clean.primary))
        self.assertEqual(truth.profile, "chrome-history")
        self.assertIn("Faker=40.40.0", truth.notes)
        self.assertIn("implicit UTC", truth.notes)
        connection = sqlite3.connect((first / manifest.clean.primary).as_uri() + "?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT u.id, u.url, u.title, u.visit_count, u.last_visit_time, "
                "(SELECT count(*) FROM visits v WHERE v.url=u.id) FROM urls u ORDER BY u.id"
            ).fetchall()
        finally:
            connection.close()
        from synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history import from_chrome_time

        for row, record in zip(rows, truth.records, strict=True):
            self.assertEqual(record.record_id, str(row[0]))
            self.assertEqual(record.fields, {
                "url": row[1], "title": row[2], "visit_count": row[3],
                "timestamp": from_chrome_time(row[4]).strftime("%Y-%m-%dT%H:%M:%S"),
            })
            self.assertEqual(row[3], row[5])
        self.assertEqual(manifest.clean.files, ["artifacts/clean/history.sqlite"])
        self.assertEqual(list((first / "artifacts/clean").iterdir()), [first / manifest.clean.primary])
        different = self.case("CASE-DIFFERENT", seed=987)
        self.assertNotEqual(sha256(first / manifest.clean.primary), sha256(different / manifest.clean.primary))

    def test_zero_controls_preserve_bytes_without_dbstat_discovery(self):
        for name in ("member3-database-truncation", "member3-partial-page-overwrite"):
            with self.subTest(name=name):
                # Even a portable SQLite build without DBSTAT must run controls.
                with patch(
                    "synthdfbench.contrib.member3.mutations.partial_page_overwrite.discover_eligible_pages",
                    side_effect=AssertionError("zero control should not discover pages"),
                ):
                    case = self.case("CASE-" + name.upper(), mutator=name)
                manifest = validate_case(case)
                self.assertEqual(sha256(case / manifest.clean.primary), sha256(case / manifest.mutated.primary))
                mutation = read_model(case / "mutation.json", MutationLog)
                self.assertEqual(mutation.changes, [])
                self.assertTrue(json.loads(mutation.notes)["member3_report"]["bridge_control_bypass"])
                self.assertEqual(manifest.mutated.files, ["artifacts/mutated/history.sqlite"])
                with zipfile.ZipFile(case / manifest.evidence.primary) as archive:
                    self.assertEqual(archive.namelist(), ["history.sqlite"])
                    self.assertEqual(archive.read("history.sqlite"), (case / manifest.clean.primary).read_bytes())

    def test_truncation_exact_range_and_round_down_with_full_upstream_log(self):
        case = self.case("CASE-TRUNCATED", mutator="member3-database-truncation", severity=0.25)
        manifest = validate_case(case)
        before, after = (case / manifest.clean.primary).read_bytes(), (case / manifest.mutated.primary).read_bytes()
        mutation = read_model(case / "mutation.json", MutationLog)
        raw = json.loads(mutation.notes)["member3_report"]
        self.assertEqual(raw["pages_removed"], (raw["original_page_count"] - 1) // 4)
        self.assertEqual(len(mutation.changes), 1)
        change = mutation.changes[0]
        self.assertEqual((change.operation, change.offset, change.length), ("truncate", len(after), len(before) - len(after)))
        self.assertEqual(after, before[:len(after)])
        self.assertEqual(change.details, raw["changes"][0])
        self.assertEqual(hashlib.sha256(before[len(after):]).hexdigest(), change.details["removed_sha256"])
        self.assertEqual(raw["original_sha256"], mutation.before["history.sqlite"])
        self.assertEqual(raw["mutated_sha256"], mutation.after["history.sqlite"])

    def test_overwrite_ranges_reconstruct_evidence_and_truth_stays_clean(self):
        with sqlite3.connect(":memory:") as connection:
            dbstat = connection.execute("SELECT sqlite_compileoption_used('ENABLE_DBSTAT_VTAB')").fetchone()[0]
        connection.close()
        if not dbstat or not hasattr(sqlite3.Connection, "deserialize"):
            self.skipTest("positive overwrite requires SQLite DBSTAT and deserialize")
        first = self.case("CASE-OVERWRITE", mutator="member3-partial-page-overwrite", severity=0.5)
        second = self.case("CASE-OVERWRITE-REPEAT", mutator="member3-partial-page-overwrite", severity=0.5)
        baseline = self.case("CASE-BASELINE")
        manifest = validate_case(first)
        mutation = read_model(first / "mutation.json", MutationLog)
        raw = json.loads(mutation.notes)["member3_report"]
        original = (first / manifest.clean.primary).read_bytes()
        rebuilt = bytearray(original)
        self.assertGreater(len(mutation.changes), 0)
        for change in mutation.changes:
            self.assertEqual((change.operation, change.length), ("overwrite", 64))
            self.assertIn(change.details["table"], ("urls", "visits"))
            self.assertEqual(hashlib.sha256(original[change.offset:change.offset + 64]).hexdigest(), change.details["before_sha256"])
            rebuilt[change.offset:change.offset + 64] = bytes(64)
        self.assertEqual(bytes(rebuilt), (first / manifest.mutated.primary).read_bytes())
        self.assertEqual(raw["pages_overwritten"], raw["eligible_pages"] // 2)
        self.assertEqual(sha256(first / manifest.mutated.primary), sha256(second / manifest.mutated.primary))
        self.assertEqual(
            read_model(first / "ground_truth.json", GroundTruth).records,
            read_model(baseline / "ground_truth.json", GroundTruth).records,
        )
        self.assertEqual(list((first / "artifacts/mutated").iterdir()), [first / manifest.mutated.primary])

    def test_generated_case_scores_synthetic_csv_and_missing_row(self):
        case = self.case("CASE-SCORE", mutator="member3-database-truncation", severity=0.25)
        truth = read_model(case / "ground_truth.json", GroundTruth)
        columns = ["record_id", *truth.records[0].fields]
        for omitted in (0, 1):
            exported = self.root / f"synthetic-observations-{omitted}.csv"
            with exported.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                for record in truth.records[omitted:]:
                    writer.writerow({"record_id": record.record_id, **record.fields})
            report_path = evaluate_case(case, exported, registry=self.registry)
            report = read_model(report_path, EvaluationReport)
            self.assertEqual(report.metrics.true_positives, len(truth.records) - omitted)
            self.assertEqual(report.metrics.false_negatives, omitted)
            self.assertEqual(report.metrics.false_positives, 0)
        # These exports are test observations built from clean truth, not recovered evidence.
        validate_case(case)

    def test_bridge_rejects_sidecars_wrong_format_invalid_options_and_existing_output(self):
        case = self.case("CASE-SOURCE")
        manifest = validate_case(case)
        original = case / manifest.clean.primary
        original_hash = sha256(original)
        clean_dir = original.parent
        source = ArtifactSet(format="sqlite", primary=original.name, files=[original.name])
        work_dir = self.root / "direct-mutation"
        work_dir.mkdir()
        context = PluginContext("CASE-DIRECT", 12345, work_dir, logging.getLogger("member3-test"))
        mutator = Member3DatabaseTruncationMutator()
        sidecar = original.with_name(original.name + "-wal")
        sidecar.write_bytes(b"")
        try:
            with self.assertRaisesRegex(SynthDFBenchError, "standalone database"):
                mutator.mutate(context, source, clean_dir, 0.2, EmptyOptions())
        finally:
            sidecar.unlink()
        self.assertEqual(list(work_dir.iterdir()), [])
        invalid = ArtifactSet(format="raw", primary=original.name, files=[original.name])
        with self.assertRaisesRegex(SynthDFBenchError, "exactly one"):
            mutator.mutate(context, invalid, clean_dir, 0.2, EmptyOptions())
        for severity in (-0.1, 1.1, True, float("nan")):
            with self.subTest(severity=severity), self.assertRaises(ValidationError):
                mutator.mutate(context, source, clean_dir, severity, EmptyOptions())
        (work_dir / original.name).write_bytes(b"existing-output")
        with self.assertRaises(FileExistsError):
            mutator.mutate(context, source, clean_dir, 0.2, EmptyOptions())
        self.assertEqual((work_dir / original.name).read_bytes(), b"existing-output")
        self.assertEqual(sha256(original), original_hash)
        with self.assertRaises(ValidationError):
            ChromeHistoryOptions(records=0)
        with self.assertRaises(ValidationError):
            ChromeHistoryOptions(records=1, recrods=2)


class Member3ProvenanceTests(unittest.TestCase):
    def test_imported_source_hashes_match_recorded_mechanical_rewrites(self):
        import synthdfbench.contrib.member3 as member3

        root = Path(member3.__file__).parent
        provenance = json.loads((root / "PROVENANCE.json").read_bytes())
        self.assertEqual(len(provenance["imported_sources"]), 27)
        self.assertEqual(provenance["upstream_manifest_entries_verified"], 264)
        self.assertEqual(len(provenance["archives"]), 2)
        for entry in provenance["imported_sources"]:
            with self.subTest(source=entry["imported_relative_path"]):
                self.assertEqual(sha256(root / entry["imported_relative_path"]), entry["imported_sha256"])


if __name__ == "__main__":
    unittest.main()
