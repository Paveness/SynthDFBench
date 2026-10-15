"""Byte, SQL and CLI checks for readable demo payload corruption."""

import csv
import json
import logging
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from synthdfbench.config import load_config
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import ArtifactSet, EmptyOptions
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.builtin import SQLiteDemoGenerator, SQLiteDemoOptions
from synthdfbench.plugins.sqlite_demo_title_bitflip import (
    SQLiteDemoTitleBitFlipMutator, read_demo_rows,
)
from synthdfbench.storage import sha256
from synthdfbench.validation import validate_case


class SQLiteTitleBitFlipTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.clean = self.root / "clean"
        self.clean.mkdir()
        generated = SQLiteDemoGenerator().generate(
            self.context(self.clean), SQLiteDemoOptions(records=200),
        )
        self.source = generated.artifacts
        self.database = self.clean / self.source.primary
        self.original = self.database.read_bytes()
        self.original_rows = read_demo_rows(self.database)
        self.output_number = 0
        self.plugin = SQLiteDemoTitleBitFlipMutator()

    def context(self, work_dir, seed=42):
        return PluginContext("CASE-BITFLIP-TEST", seed, work_dir, logging.getLogger(__name__))

    def mutate(self, severity, *, seed=42, work_dir=None, source=None):
        self.output_number += 1
        directory = work_dir or self.root / f"out-{self.output_number}"
        directory.mkdir(exist_ok=True)
        result = self.plugin.mutate(
            self.context(directory, seed), source or self.source,
            self.clean, severity, EmptyOptions(),
        )
        return result, directory / result.artifacts.primary

    def test_exact_byte_changes_and_all_rows_remain_readable(self):
        before_hash = sha256(self.database)
        result, output = self.mutate(0.2)
        actual = output.read_bytes()
        offsets = {i for i, (a, b) in enumerate(zip(self.original, actual)) if a != b}
        self.assertEqual(len(actual), len(self.original))
        self.assertEqual(len(offsets), 40)
        self.assertEqual(offsets, {change.offset for change in result.changes})
        self.assertEqual(self.original[:4096], actual[:4096])
        for change in result.changes:
            self.assertEqual(change.length, 1)
            self.assertEqual(self.original[change.offset], ord("S"))
            self.assertEqual(actual[change.offset], ord("R"))
            self.assertEqual(self.original[change.offset] ^ actual[change.offset], 1)
        rows = read_demo_rows(output)
        self.assertEqual(len(rows), 200)
        changed = set()
        for old, new in zip(self.original_rows, rows):
            if old != new:
                changed.add(old[0])
                self.assertEqual(new, (old[0], old[1], "R" + old[2][1:], old[3], old[4]))
        self.assertEqual(len(changed), 40)
        self.assertEqual(changed, {entry.details["record_id"] for entry in result.changes})
        self.assertEqual(sha256(self.database), before_hash)

    def test_zero_severity_preserves_exact_bytes_and_rows(self):
        result, output = self.mutate(0)
        self.assertEqual(result.changes, [])
        self.assertEqual(output.read_bytes(), self.original)
        self.assertEqual(read_demo_rows(output), self.original_rows)

    def test_full_severity_changes_all_titles_without_losing_rows(self):
        result, output = self.mutate(1)
        rows = read_demo_rows(output)
        self.assertEqual(len(result.changes), 200)
        self.assertEqual(len(rows), 200)
        self.assertTrue(all(row[2] == f"Rynthetic page {row[0]}" for row in rows))

    def test_rounding_and_tiny_positive_severity(self):
        for severity, count in ((0.00001, 1), (0.07, 14), (0.0751, 16)):
            with self.subTest(severity=severity):
                result, _ = self.mutate(severity)
                self.assertEqual(len(result.changes), count)

    def test_seeded_selection_is_repeatable_and_nested(self):
        small, first = self.mutate(0.1, seed=42)
        repeat, second = self.mutate(0.1, seed=42)
        larger, _ = self.mutate(0.2, seed=42)
        different, _ = self.mutate(0.1, seed=43)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(small.changes, repeat.changes)
        ids = lambda result: {change.details["record_id"] for change in result.changes}
        self.assertLess(ids(small), ids(larger))
        self.assertNotEqual(ids(small), ids(different))

    def test_invalid_severity_is_rejected(self):
        for severity in (-1, 1.1, True, "0.2", float("nan"), float("inf")):
            with self.subTest(severity=severity), self.assertRaises(ValidationError):
                self.mutate(severity)

    def test_single_row_and_multilevel_trees_with_small_and_large_pages(self):
        for count, page_size in ((1, 4096), (1200, 512), (200, 65536)):
            with self.subTest(count=count, page_size=page_size):
                fresh = self.root / f"fresh-{count}-{page_size}"
                fresh.mkdir()
                SQLiteDemoGenerator().generate(self.context(fresh), SQLiteDemoOptions(records=count))
                database = fresh / "history.sqlite"
                connection = sqlite3.connect(database)
                try:
                    connection.execute(f"PRAGMA page_size={page_size}")
                    connection.execute("VACUUM")
                finally:
                    connection.close()
                self.database.write_bytes(database.read_bytes())
                result, output = self.mutate(0.2)
                self.assertEqual(len(result.changes), (count + 4) // 5)
                self.assertEqual(len(read_demo_rows(output)), count)
                self.assertEqual(output.stat().st_size, self.database.stat().st_size)

    def test_rejects_schema_extensions_and_already_modified_titles(self):
        for sql in (
            "CREATE INDEX titles ON visits(title)",
            "CREATE TABLE other(value TEXT)",
            "UPDATE visits SET title='not the demo title' WHERE record_id='1'",
            "UPDATE visits SET visit_count=256 WHERE record_id='1'",
        ):
            with self.subTest(sql=sql):
                self.database.write_bytes(self.original)
                connection = sqlite3.connect(self.database)
                try:
                    connection.execute(sql)
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaises(SynthDFBenchError):
                    self.mutate(0.2)

    def test_rejects_sidecars_wal_and_preexisting_truncation(self):
        sidecar = self.database.with_name(self.database.name + "-wal")
        sidecar.write_bytes(b"")
        with self.assertRaisesRegex(SynthDFBenchError, "standalone"):
            self.mutate(0.2)
        sidecar.unlink()
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
        finally:
            connection.close()
        with self.assertRaisesRegex(SynthDFBenchError, "WAL"):
            self.mutate(0.2)
        self.database.write_bytes(self.original[:-4096])
        with self.assertRaises(SynthDFBenchError):
            self.mutate(0.2)

    def test_rejects_wrong_format_and_multiple_files(self):
        for bundle in (
            ArtifactSet(format="raw", primary="history.sqlite", files=["history.sqlite"]),
            ArtifactSet(format="sqlite", primary="history.sqlite", files=["history.sqlite", "extra"]),
        ):
            with self.subTest(bundle=bundle), self.assertRaisesRegex(SynthDFBenchError, "exactly one"):
                self.mutate(0.2, source=bundle)

    def test_preserves_existing_output_and_source_and_supports_nested_paths(self):
        with self.assertRaisesRegex(SynthDFBenchError, "separate file"):
            self.mutate(0.2, work_dir=self.clean)
        self.assertEqual(self.database.read_bytes(), self.original)
        work = self.root / "existing"
        work.mkdir()
        (work / "history.sqlite").write_bytes(b"preserve")
        with self.assertRaises(FileExistsError):
            self.mutate(0.2, work_dir=work)
        self.assertEqual((work / "history.sqlite").read_bytes(), b"preserve")
        (self.clean / "profile").mkdir()
        (self.clean / "profile/history.sqlite").write_bytes(self.original)
        bundle = ArtifactSet(format="sqlite", primary="profile/history.sqlite", files=["profile/history.sqlite"])
        result, output = self.mutate(0.2, source=bundle)
        self.assertEqual(result.artifacts.primary, "profile/history.sqlite")
        self.assertEqual(len(read_demo_rows(output)), 200)

    def test_failed_postcondition_prevents_case_publication(self):
        config = Path(__file__).resolve().parents[1] / "examples/sqlite-demo-title-bitflip.toml"
        settings = load_config(config, {"output_dir": self.root / "cases"})
        calls = []

        def unexpected_output(path):
            calls.append(path)
            return read_demo_rows(path) if len(calls) == 1 else []

        with patch(
            "synthdfbench.plugins.sqlite_demo_title_bitflip.read_demo_rows",
            side_effect=unexpected_output,
        ), self.assertRaisesRegex(SynthDFBenchError, "intended row changes"):
            generate_case(settings, case_id="CASE-FAILED")
        self.assertFalse((settings.output_dir / "CASE-FAILED").exists())

    def test_cli_pipeline_and_scoring_of_readable_changed_data(self):
        project = Path(__file__).resolve().parents[1]
        config = project / "examples/sqlite-demo-title-bitflip.toml"
        manifests = []
        for name, severity, expected in (("CASE-BIT-CONTROL", "0", (200, 0, 0)), ("CASE-BIT-020", "0.2", (160, 40, 40))):
            generated = subprocess.run(
                [sys.executable, "-m", "synthdfbench", "generate", "--config", str(config),
                 "--output-dir", str(self.root / "cases"), "--case-id", name, "--severity", severity],
                capture_output=True, text=True,
            )
            self.assertEqual(generated.returncode, 0, generated.stderr)
            case = Path(generated.stdout.strip())
            manifest = validate_case(case)
            manifests.append((case, manifest))
            # Diagnostic CSV derived from the mutated SQL rows, never from truth.
            export = self.root / f"{name}.csv"
            with export.open("x", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["record_id", "url", "title", "visit_count", "visited_at"])
                writer.writerows(read_demo_rows(case / manifest.mutated.primary))
            report = self.root / f"{name}.json"
            evaluated = subprocess.run(
                [sys.executable, "-m", "synthdfbench", "evaluate", str(case),
                 "--results", str(export), "--output", str(report)], capture_output=True, text=True,
            )
            self.assertEqual(evaluated.returncode, 0, evaluated.stderr)
            metrics = json.loads(report.read_text())["metrics"]
            self.assertEqual(tuple(metrics[key] for key in ("true_positives", "false_positives", "false_negatives")), expected)
            self.assertEqual(metrics["f1"], 1.0 if severity == "0" else 0.8)
            with zipfile.ZipFile(case / manifest.evidence.primary) as archive:
                self.assertEqual(archive.read("history.sqlite"), (case / manifest.mutated.primary).read_bytes())
        (left, a), (right, b) = manifests
        self.assertEqual(sha256(left / a.clean.primary), sha256(right / b.clean.primary))
        self.assertEqual(json.loads((left / "ground_truth.json").read_text())["records"],
                         json.loads((right / "ground_truth.json").read_text())["records"])
