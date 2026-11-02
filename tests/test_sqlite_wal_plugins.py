"""Offline WAL evidence, final committed truth, and exact mutation integration."""

import importlib.util
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from synthdfbench.config import Settings
from synthdfbench.models import GroundTruth, MutationLog, PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.builtin import NoOpMutator, ZipBundleBuilder
from synthdfbench.plugins.registry import Registry
from synthdfbench.plugins.sqlite_wal import (
    ChromeWALOptions, SQLiteChromeWALGenerator, SQLiteWALPartialFrameMutator,
    SQLiteWALPayloadOverwriteMutator, SQLiteWALTailTruncationMutator,
)
from synthdfbench.storage import read_model, sha256
from synthdfbench.validation import validate_case


def wal_registry():
    registry = Registry()
    registry.register("generator", SQLiteChromeWALGenerator())
    for mutator in (NoOpMutator(), SQLiteWALPartialFrameMutator(),
                    SQLiteWALPayloadOverwriteMutator(), SQLiteWALTailTruncationMutator()):
        registry.register("mutator", mutator)
    registry.register("image_builder", ZipBundleBuilder())
    return registry


@unittest.skipUnless(importlib.util.find_spec("faker"), "install member3 extra")
class WALPluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def case(self, identifier, mutator="sqlite-wal-tail-truncate", severity=0.0, **options):
        return generate_case(Settings(
            output_dir=self.root / "cases",
            run=RunConfig(
                seed=12345, severity=severity,
                generator=PluginSelection(name="sqlite-chrome-wal", options={"records": 40, "transactions": 6}),
                mutator=PluginSelection(name=mutator, options=options),
            ),
        ), case_id=identifier, registry=wal_registry())

    def test_final_committed_truth_and_only_pair_in_evidence(self):
        case = self.case("CASE-WAL-TRUTH")
        manifest = validate_case(case)
        truth = read_model(case / "ground_truth.json", GroundTruth)
        metadata = json.loads(truth.notes)["fixture"]
        self.assertEqual(len(metadata["transaction_log"]), 6)
        self.assertEqual(manifest.clean.format, "sqlite-wal")
        self.assertEqual(len(manifest.clean.files), 2)
        # Run ordinary SQLite only on a disposable copy, never the offline pair.
        copied = self.root / "disposable.sqlite"
        copied.write_bytes((case / manifest.clean.primary).read_bytes())
        copied.with_name(copied.name + "-wal").write_bytes(
            (case / (manifest.clean.primary + "-wal")).read_bytes())
        connection = sqlite3.connect(copied)
        try:
            rows = dict(connection.execute("SELECT id,title FROM urls"))
        finally:
            connection.close()
        for record in truth.records:
            self.assertEqual(record.fields["title"], rows[int(record.record_id)])
        for transaction in metadata["transaction_log"]:
            self.assertNotEqual(transaction["old_title"], transaction["new_title"])
            self.assertEqual(rows[transaction["record_id"]], transaction["new_title"])
        with zipfile.ZipFile(case / manifest.evidence.primary) as archive:
            self.assertEqual(archive.namelist(), ["history.sqlite", "history.sqlite-wal"])
            for name in archive.namelist():
                self.assertEqual(archive.read(name), (case / "artifacts/mutated" / name).read_bytes())
        self.assertFalse((case / (manifest.clean.primary + "-shm")).exists())
        validate_case(case)

    def test_repeat_generation_preserves_pair_bytes_and_semantics(self):
        first, second = self.case("CASE-WAL-FIRST"), self.case("CASE-WAL-SECOND")
        a, b = validate_case(first), validate_case(second)
        for left, right in zip(a.clean.files, b.clean.files, strict=True):
            self.assertEqual(sha256(first / left), sha256(second / right))
        self.assertEqual(read_model(first / "ground_truth.json", GroundTruth).records,
                         read_model(second / "ground_truth.json", GroundTruth).records)

    def test_tail_truncation_maps_exact_wal_range_and_preserves_database(self):
        case = self.case("CASE-WAL-TAIL", severity=0.5)
        manifest = validate_case(case)
        mutation = read_model(case / "mutation.json", MutationLog)
        report = json.loads(mutation.notes)["member3_report"]
        self.assertEqual(report["transactions_removed"], 3)
        self.assertEqual(len(mutation.changes), 1)
        change = mutation.changes[0]
        self.assertEqual(change.file, "history.sqlite-wal")
        before = (case / (manifest.clean.primary + "-wal")).read_bytes()
        after = (case / (manifest.mutated.primary + "-wal")).read_bytes()
        self.assertEqual(after, before[:change.offset])
        self.assertEqual(change.length, len(before) - len(after))
        self.assertEqual(sha256(case / manifest.clean.primary), sha256(case / manifest.mutated.primary))
        self.assertEqual(len(read_model(case / "ground_truth.json", GroundTruth).records), 40)

    def test_partial_frame_leaves_trailing_incomplete_frame(self):
        case = self.case("CASE-WAL-PARTIAL", "sqlite-wal-partial-frame", 0.5)
        manifest = validate_case(case)
        mutation = read_model(case / "mutation.json", MutationLog)
        report = json.loads(mutation.notes)["member3_report"]
        self.assertGreater(report["bytes_removed"], 0)
        self.assertLess(report["last_frame_bytes_remaining"], report["frame_size"])
        self.assertEqual(mutation.changes[0].file, "history.sqlite-wal")
        self.assertEqual(sha256(case / manifest.clean.primary), sha256(case / manifest.mutated.primary))

    def test_all_zero_controls_are_exact_and_do_not_need_dbstat(self):
        for index, mutator in enumerate(("sqlite-wal-tail-truncate", "sqlite-wal-partial-frame",
                                         "sqlite-wal-payload-overwrite")):
            with self.subTest(mutator=mutator), patch(
                "synthdfbench.contrib.member3.mutations.wal_payload_overwrite.discover_frame_targets",
                side_effect=AssertionError("zero must not discover pages"),
            ):
                case = self.case(f"CASE-WAL-ZERO-{index}", mutator)
            manifest = validate_case(case)
            for clean, mutated in zip(manifest.clean.files, manifest.mutated.files, strict=True):
                self.assertEqual(sha256(case / clean), sha256(case / mutated))
            mutation = read_model(case / "mutation.json", MutationLog)
            self.assertEqual(mutation.changes, [])
            self.assertTrue(json.loads(mutation.notes)["member3_report"]["bridge_control_bypass"])

    def test_payload_changes_are_fully_reconstructable_under_both_policies(self):
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("CREATE VIRTUAL TABLE temp.pages USING dbstat(main)")
        except sqlite3.OperationalError:
            self.skipTest("positive payload overwrite requires DBSTAT")
        finally:
            connection.close()
        for policy in ("preserve", "recompute"):
            case = self.case("CASE-WAL-PAYLOAD-" + policy.upper(), "sqlite-wal-payload-overwrite",
                             0.5, checksum_policy=policy)
            manifest = validate_case(case)
            mutation = read_model(case / "mutation.json", MutationLog)
            before = (case / (manifest.clean.primary + "-wal")).read_bytes()
            rebuilt = bytearray(before)
            self.assertGreater(len(mutation.changes), 0)
            for change in mutation.changes:
                self.assertEqual(change.file, "history.sqlite-wal")
                replacement = (bytes.fromhex(change.details["after_hex"])
                               if change.operation == "recompute_checksum" else bytes(change.length))
                rebuilt[change.offset:change.offset + change.length] = replacement
            self.assertEqual(bytes(rebuilt), (case / (manifest.mutated.primary + "-wal")).read_bytes())
            self.assertEqual(sha256(case / manifest.clean.primary), sha256(case / manifest.mutated.primary))

    def test_options_reject_impossible_distinct_transaction_count(self):
        with self.assertRaisesRegex(ValidationError, "transactions must not exceed records"):
            ChromeWALOptions(records=5, transactions=6)


if __name__ == "__main__":
    unittest.main()
