"""Check physical byte changes independently of the mutation's own report."""

import logging
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from pydantic import ValidationError

from synthdfbench.config import load_config
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import ArtifactSet, EmptyOptions, GroundTruth, MutationLog
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.sqlite_tail_truncate import (
    SQLiteTailTruncationMutator, inspect_standalone_sqlite, pages_to_remove,
)
from synthdfbench.storage import read_model, sha256
from synthdfbench.validation import validate_case


def create_database(path, *, page_size=1024, rows=80):
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute(f"PRAGMA page_size={page_size}")
        connection.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, payload TEXT)")
        connection.executemany(
            "INSERT INTO records VALUES (?, ?)",
            [(index, f"record-{index}:" + "x" * 160) for index in range(rows)],
        )
        connection.commit()
    finally:
        connection.close()


def integrity_result(path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        return connection.execute("PRAGMA integrity_check").fetchall()
    except sqlite3.DatabaseError as exc:
        return [("error", str(exc))]
    finally:
        connection.close()


class SQLiteTailTruncationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.clean = self.root / "clean"
        self.database = self.clean / "history.sqlite"
        create_database(self.database)
        self.bundle = ArtifactSet(
            format="sqlite", primary="history.sqlite", files=["history.sqlite"],
        )
        self.plugin = SQLiteTailTruncationMutator()
        self.output_number = 0

    def mutate(self, severity, *, bundle=None, work_dir=None, seed=42):
        self.output_number += 1
        work_dir = work_dir or self.root / f"output-{self.output_number}"
        work_dir.mkdir(exist_ok=True)
        ctx = PluginContext("CASE-TRUNCATE-TEST", seed, work_dir, logging.getLogger(__name__))
        result = self.plugin.mutate(
            ctx, bundle or self.bundle, self.clean, severity, EmptyOptions(),
        )
        return result, work_dir / result.artifacts.primary

    def test_truncates_exact_tail_and_preserves_clean_file_and_first_page(self):
        original = self.database.read_bytes()
        before_hash = sha256(self.database)
        result, output = self.mutate(0.2)
        data = output.read_bytes()
        change = result.changes[0]
        # Derive sizes from actual bytes and header, independently of log values.
        page_size = int.from_bytes(original[16:18], "big")
        original_pages = len(original) // page_size
        expected_removed = (original_pages - 1 + 4) // 5  # ceil(20% of eligible pages)
        expected_size = len(original) - expected_removed * page_size
        self.assertEqual(len(data), expected_size)
        self.assertEqual(data, original[:expected_size])
        self.assertEqual(data[:page_size], original[:page_size])
        self.assertEqual(sha256(self.database), before_hash)
        self.assertEqual(integrity_result(self.database), [("ok",)])
        self.assertNotEqual(integrity_result(output), [("ok",)])
        self.assertEqual(change.offset, expected_size)
        self.assertEqual(change.length, len(original) - expected_size)
        self.assertEqual(change.operation, "truncate")
        self.assertEqual(change.details["removed_pages"], expected_removed)
        self.assertEqual(change.details["first_removed_page"], expected_size // page_size + 1)
        self.assertEqual(change.details["last_removed_page"], original_pages)

    def test_zero_severity_is_an_exact_control_copy(self):
        result, output = self.mutate(0)
        self.assertEqual(result.changes, [])
        self.assertEqual(output.read_bytes(), self.database.read_bytes())
        self.assertEqual(integrity_result(output), [("ok",)])

    def test_maximum_severity_preserves_exactly_one_page(self):
        result, output = self.mutate(1)
        layout = inspect_standalone_sqlite(self.database)
        self.assertEqual(output.read_bytes(), self.database.read_bytes()[:layout.page_size])
        self.assertEqual(result.changes[0].details["remaining_page_count"], 1)

    def test_small_positive_severity_removes_one_whole_page(self):
        result, output = self.mutate(0.00001)
        layout = inspect_standalone_sqlite(self.database)
        self.assertEqual(result.changes[0].details["removed_pages"], 1)
        self.assertEqual(output.stat().st_size, layout.size_bytes - layout.page_size)

    def test_decimal_rounding_does_not_remove_an_extra_page(self):
        self.assertEqual(pages_to_remove(101, 0.07), 7)
        self.assertEqual(pages_to_remove(11, 0.3), 3)
        self.assertEqual(pages_to_remove(11, 0.31), 4)
        self.assertEqual(pages_to_remove(3, 0.2), 1)
        self.assertEqual(pages_to_remove(3, 0.5), 1)

    def test_deterministic_tail_selection_ignores_mutation_seed(self):
        left, first = self.mutate(0.2, seed=42)
        right, second = self.mutate(0.2, seed=99)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(left.changes, right.changes)

    def test_supports_small_pages_and_65536_byte_page_encoding(self):
        for size in (512, 65536):
            with self.subTest(size=size):
                name = f"size-{size}.sqlite"
                source = self.clean / name
                create_database(source, page_size=size, rows=500)
                bundle = ArtifactSet(format="sqlite", primary=name, files=[name])
                result, output = self.mutate(0.2, bundle=bundle)
                self.assertEqual(result.changes[0].details["page_size_bytes"], size)
                self.assertEqual(output.stat().st_size % size, 0)
                self.assertEqual(output.read_bytes(), source.read_bytes()[:output.stat().st_size])
                if size == 65536:
                    self.assertEqual(source.read_bytes()[16:18], b"\x00\x01")

    def test_rejects_invalid_severity_before_writing_output(self):
        for severity in (-0.1, 1.1, float("nan"), float("inf"), True, "0.2"):
            with self.subTest(severity=severity), self.assertRaises(ValidationError):
                self.mutate(severity)

    def test_rejects_wrong_format_and_declared_sidecar_bundles(self):
        for bundle in (
            ArtifactSet(format="raw", primary="history.sqlite", files=["history.sqlite"]),
            ArtifactSet(
                format="sqlite", primary="history.sqlite",
                files=["history.sqlite", "history.sqlite-wal"],
            ),
        ):
            with self.subTest(bundle=bundle), self.assertRaisesRegex(
                SynthDFBenchError, "exactly one standalone",
            ):
                self.mutate(0.2, bundle=bundle)

    def test_rejects_adjacent_sidecars_even_when_not_declared(self):
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                sidecar = self.database.with_name(self.database.name + suffix)
                sidecar.write_bytes(b"")
                try:
                    with self.assertRaisesRegex(SynthDFBenchError, "standalone database"):
                        self.mutate(0.2)
                finally:
                    sidecar.unlink()

    def test_rejects_wal_mode_even_after_connection_closes(self):
        connection = sqlite3.connect(self.database)
        try:
            self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        finally:
            connection.close()
        with self.assertRaisesRegex(SynthDFBenchError, "WAL mode is unsupported"):
            self.mutate(0.2)

    def test_rejects_invalid_headers_partial_pages_and_preexisting_corruption(self):
        original = self.database.read_bytes()
        bad_page_size = bytearray(original)
        bad_page_size[16:18] = (513).to_bytes(2, "big")
        wrong_count = bytearray(original)
        wrong_count[28:32] = (999).to_bytes(4, "big")
        corrupt = bytearray(original)
        corrupt[1024] = 0  # Invalid page type on the table's root page.
        examples = (
            (b"not SQLite", "header"),
            (bytes(bad_page_size), "page size"),
            (original[:-1], "whole number of pages"),
            (bytes(wrong_count), "page count"),
            (bytes(corrupt), "integrity_check"),
        )
        for data, message in examples:
            with self.subTest(message=message):
                self.database.write_bytes(data)
                with self.assertRaisesRegex(SynthDFBenchError, message):
                    self.mutate(0.2)
                self.assertEqual(self.database.read_bytes(), data)

    def test_one_page_database_allows_control_but_rejects_positive_severity(self):
        path = self.clean / "empty.sqlite"
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA page_size=512")
            connection.execute("VACUUM")
        finally:
            connection.close()
        self.assertEqual(path.stat().st_size, 512)
        bundle = ArtifactSet(format="sqlite", primary=path.name, files=[path.name])
        result, output = self.mutate(0, bundle=bundle)
        self.assertEqual(result.changes, [])
        self.assertEqual(output.read_bytes(), path.read_bytes())
        with self.assertRaisesRegex(SynthDFBenchError, "at least two"):
            self.mutate(0.01, bundle=bundle)

    def test_existing_output_and_source_directory_cannot_be_overwritten(self):
        work_dir = self.root / "existing"
        work_dir.mkdir()
        output = work_dir / self.bundle.primary
        output.write_bytes(b"keep this existing output")
        original = self.database.read_bytes()
        with self.assertRaises(FileExistsError):
            self.mutate(0.2, work_dir=work_dir)
        self.assertEqual(output.read_bytes(), b"keep this existing output")
        with self.assertRaisesRegex(SynthDFBenchError, "separate file"):
            self.mutate(0.2, work_dir=self.clean)
        self.assertEqual(self.database.read_bytes(), original)

    def test_nested_artifact_path_is_preserved(self):
        name = "profile/history.sqlite"
        nested = self.clean / name
        create_database(nested)
        bundle = ArtifactSet(format="sqlite", primary=name, files=[name])
        result, output = self.mutate(0.2, bundle=bundle)
        self.assertEqual(result.artifacts.primary, name)
        self.assertEqual(output.read_bytes(), nested.read_bytes()[:output.stat().st_size])

    def test_cli_pipeline_pairs_control_and_corrupted_cases_and_packages_the_copy(self):
        config_path = Path(__file__).resolve().parents[1] / "examples/sqlite-tail-truncate.toml"
        output_root = self.root / "cases"
        baseline = generate_case(
            load_config(config_path, {"output_dir": output_root, "severity": 0}),
            case_id="CASE-CONTROL",
        )
        command = subprocess.run(
            [
                sys.executable, "-m", "synthdfbench", "generate",
                "--config", str(config_path), "--output-dir", str(output_root),
                "--case-id", "CASE-DAMAGED",
            ],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(command.returncode, 0, command.stderr)
        damaged = Path(command.stdout.strip())
        control_manifest, damaged_manifest = validate_case(baseline), validate_case(damaged)
        self.assertEqual(control_manifest.plugins.mutator.name, "sqlite-tail-truncate")
        self.assertEqual(
            sha256(baseline / control_manifest.clean.primary),
            sha256(damaged / damaged_manifest.clean.primary),
        )
        self.assertEqual(
            read_model(baseline / "ground_truth.json", GroundTruth).records,
            read_model(damaged / "ground_truth.json", GroundTruth).records,
        )
        self.assertEqual(
            read_model(baseline / "mutation.json", MutationLog).changes, [],
        )
        mutation = read_model(damaged / "mutation.json", MutationLog)
        self.assertEqual(len(mutation.changes), 1)
        self.assertEqual(mutation.plugin.version, "1.0.0")
        self.assertNotEqual(mutation.before["history.sqlite"], mutation.after["history.sqlite"])
        with zipfile.ZipFile(damaged / damaged_manifest.evidence.primary) as archive:
            self.assertEqual(archive.namelist(), ["history.sqlite"])
            self.assertEqual(
                archive.read("history.sqlite"), (damaged / damaged_manifest.mutated.primary).read_bytes(),
            )
        self.assertNotEqual(integrity_result(damaged / damaged_manifest.mutated.primary), [("ok",)])

