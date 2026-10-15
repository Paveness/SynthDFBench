"""Standalone mutation checks: python -m unittest test_scripts.test_database_truncation."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from synthdfbench.contrib.member3.mutations.base import sha256_bytes
from synthdfbench.contrib.member3.mutations.database_truncation import mutate


class DatabaseTruncationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "clean.db"
        with closing(sqlite3.connect(self.source)) as conn:
            conn.execute("PRAGMA page_size=4096")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT)")
            conn.executemany("INSERT INTO urls VALUES(?, ?)",
                             [(i, f"https://example.test/{i}/" + "x" * 200) for i in range(1000)])
            conn.commit()
        self.original = self.source.read_bytes()

    def output(self, name="case"):
        return self.root / name / "corrupted.db"

    def test_exact_tail_and_audit_log(self):
        output = self.output()
        report = mutate(self.source, output, "0.1")
        self.assertGreater(report["pages_removed"], 0)
        self.assertEqual(output.read_bytes(), self.original[:report["mutated_size"]])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual(report["original_sha256"], sha256_bytes(self.original))
        self.assertEqual(report["mutated_sha256"], sha256_bytes(output.read_bytes()))
        change = report["changes"][0]
        self.assertEqual(change["byte_offset"], report["mutated_size"])
        self.assertEqual(change["byte_end_exclusive"], len(self.original))
        self.assertEqual(change["removed_sha256"], sha256_bytes(self.original[change["byte_offset"]:]))
        self.assertEqual(json.loads(output.with_name("mutation.json").read_text()), report)

    def test_zero_severity_is_identical(self):
        output = self.output()
        report = mutate(self.source, output, 0)
        self.assertEqual(output.read_bytes(), self.original)
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["bytes_removed"], 0)

    def test_repeatability_across_output_folders(self):
        first = mutate(self.source, self.output("first"), "0.2", seed=12345)
        second = mutate(self.source, self.output("second"), "0.2", seed=12345)
        self.assertEqual(first, second)
        self.assertEqual(self.output("first").read_bytes(), self.output("second").read_bytes())
        self.assertEqual(self.output("first").with_name("mutation.json").read_bytes(),
                         self.output("second").with_name("mutation.json").read_bytes())

    def test_full_severity_preserves_first_page(self):
        output = self.output()
        report = mutate(self.source, output, 1)
        self.assertEqual(output.read_bytes(), self.original[:4096])
        self.assertEqual(report["mutated_page_count"], 1)

    def test_small_positive_severity_can_round_to_zero(self):
        output = self.output()
        report = mutate(self.source, output, "0.000001")
        self.assertEqual(report["pages_removed"], 0)
        self.assertEqual(output.read_bytes(), self.original)

    def test_invalid_severity_creates_nothing(self):
        for value in ("-0.1", "1.1", "NaN", "Infinity", "abc"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    mutate(self.source, self.output(), value)
                self.assertFalse(self.output().exists())

    def test_input_cannot_be_output(self):
        with self.assertRaises(ValueError):
            mutate(self.source, self.source, 0.1)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_existing_output_is_preserved(self):
        output = self.output()
        output.parent.mkdir()
        output.write_bytes(b"existing evidence")
        with self.assertRaises(FileExistsError):
            mutate(self.source, output, 0.1)
        self.assertEqual(output.read_bytes(), b"existing evidence")

    def test_existing_log_is_preserved(self):
        output = self.output()
        output.parent.mkdir()
        log = output.with_name("mutation.json")
        log.write_text("existing log")
        with self.assertRaises(FileExistsError):
            mutate(self.source, output, 0.1)
        self.assertFalse(output.exists())
        self.assertEqual(log.read_text(), "existing log")

    def test_sidecar_files_are_rejected(self):
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(self.source) + suffix)
            with self.subTest(suffix=suffix):
                sidecar.touch()
                try:
                    with self.assertRaises(ValueError):
                        mutate(self.source, self.output(), 0.1)
                finally:
                    sidecar.unlink()

    def test_wal_mode_header_is_rejected(self):
        wal_input = self.root / "wal_mode.db"
        data = bytearray(self.original)
        data[18:20] = b"\x02\x02"
        wal_input.write_bytes(data)
        with self.assertRaises(ValueError):
            mutate(wal_input, self.output(), 0.1)

    def test_bad_header_or_partial_page_is_rejected(self):
        for name, data in (("bad.db", b"not sqlite"), ("partial.db", self.original[:-1])):
            with self.subTest(name=name):
                source = self.root / name
                source.write_bytes(data)
                with self.assertRaises(ValueError):
                    mutate(source, self.output(), 0.1)

    def test_other_page_sizes_are_read_from_header(self):
        for page_size in (512, 65536):
            with self.subTest(page_size=page_size):
                source = self.root / f"pages_{page_size}.db"
                with closing(sqlite3.connect(source)) as conn:
                    conn.execute(f"PRAGMA page_size={page_size}")
                    conn.execute("CREATE TABLE records(payload TEXT)")
                    conn.executemany("INSERT INTO records VALUES(?)", [("x" * 300,)] * 500)
                    conn.commit()
                original = source.read_bytes()
                output = self.output(str(page_size))
                report = mutate(source, output, "0.5")
                self.assertEqual(report["page_size"], page_size)
                self.assertEqual(output.read_bytes(), original[:report["mutated_size"]])

    def test_one_page_database_is_a_noop(self):
        source = self.root / "one_page.db"
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("PRAGMA page_size=4096")
            conn.execute("VACUUM")
        original = source.read_bytes()
        self.assertEqual(len(original), 4096)
        output = self.output()
        report = mutate(source, output, 1)
        self.assertEqual(report["eligible_pages"], 0)
        self.assertEqual(report["effective_severity"], 0.0)
        self.assertEqual(output.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
