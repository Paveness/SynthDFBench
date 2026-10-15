"""Run with python -m unittest test_scripts.test_partial_page_overwrite -v."""

import json
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from synthdfbench.contrib.member3.mutations.base import read_standalone_database, sha256_bytes
from synthdfbench.contrib.member3.mutations.partial_page_overwrite import OVERWRITE_LENGTH, discover_eligible_pages, mutate


class PartialPageOverwriteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "clean.db"
        self.make_database(self.source)
        self.original = self.source.read_bytes()

    def make_database(self, source, page_size=4096, auto_vacuum=False):
        with closing(sqlite3.connect(source)) as conn:
            conn.execute(f"PRAGMA page_size={page_size}")
            conn.execute(f"PRAGMA auto_vacuum={'FULL' if auto_vacuum else 'NONE'}")
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT)")
            conn.execute("CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER, payload TEXT)")
            conn.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY, payload TEXT)")
            conn.execute("CREATE INDEX urls_url_index ON urls(url)")
            conn.execute("CREATE INDEX visits_url_index ON visits(url)")
            conn.executemany("INSERT INTO urls VALUES(?, ?)",
                             [(i, f"https://example.test/{i}/" + "x" * 180) for i in range(1000)])
            conn.executemany("INSERT INTO visits VALUES(?, ?, ?)",
                             [(i, i // 2, "v" * 80) for i in range(2000)])
            conn.executemany("INSERT INTO unrelated VALUES(?, ?)",
                             [(i, "u" * 180) for i in range(300)])
            # A large record creates overflow pages, which must not be targeted.
            conn.execute("INSERT INTO urls VALUES(1001, ?)", ("z" * 150000,))
            conn.execute("CREATE TABLE disposable(payload TEXT)")
            conn.executemany("INSERT INTO disposable VALUES(?)", [("d" * 200,)] * 300)
            conn.execute("DROP TABLE disposable")
            conn.commit()

    def output(self, name="case"):
        return self.root / name / "corrupted.db"

    def test_exact_ranges_ownership_and_hashes(self):
        output = self.output()
        report = mutate(self.source, output, "0.2", seed=12345)
        mutated = output.read_bytes()
        self.assertGreater(report["pages_overwritten"], 0)
        self.assertEqual(len(mutated), len(self.original))
        self.assertEqual(mutated[:4096], self.original[:4096])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual(report["original_sha256"], sha256_bytes(self.original))
        self.assertEqual(report["mutated_sha256"], sha256_bytes(mutated))
        self.assertEqual(json.loads(output.with_name("mutation.json").read_text()), report)
        with closing(sqlite3.connect(self.source.as_uri() + "?mode=ro", uri=True)) as conn:
            ownership = {number: (table, kind) for table, number, kind in
                         conn.execute("SELECT name, pageno, pagetype FROM dbstat")}
        expected = bytearray(self.original)
        seen = set()
        for change in report["changes"]:
            page = change["page_number"]
            self.assertNotIn(page, seen)
            seen.add(page)
            self.assertEqual(ownership[page], (change["table"], "leaf"))
            self.assertIn(change["table"], ("urls", "visits"))
            start, end = change["byte_offset"], change["byte_end_exclusive"]
            page_start = (page - 1) * 4096
            relative = start - page_start
            ncell = int.from_bytes(self.original[page_start + 3:page_start + 5], "big")
            pointer_end = 8 + 2 * ncell
            cell_offsets = [int.from_bytes(self.original[page_start + i:page_start + i + 2], "big")
                            for i in range(8, pointer_end, 2)]
            self.assertIn(relative, cell_offsets)
            self.assertGreaterEqual(relative, pointer_end)
            self.assertLessEqual(end, page_start + 4096)
            self.assertEqual(end - start, OVERWRITE_LENGTH)
            self.assertEqual(mutated[start:end], b"\x00" * OVERWRITE_LENGTH)
            self.assertEqual(change["before_sha256"], sha256_bytes(self.original[start:end]))
            self.assertEqual(change["after_sha256"], sha256_bytes(mutated[start:end]))
            self.assertEqual(change["page_before_sha256"],
                             sha256_bytes(self.original[page_start:page_start + 4096]))
            self.assertEqual(change["page_after_sha256"],
                             sha256_bytes(mutated[page_start:page_start + 4096]))
            self.assertEqual(change["bytes_changed"],
                             sum(a != b for a, b in zip(self.original[start:end], mutated[start:end])))
            expected[start:end] = b"\x00" * OVERWRITE_LENGTH
        # Reconstruct the whole output from only its logged windows. This also
        # proves no changes to other tables, indexes, overflow or freelist pages.
        self.assertEqual(mutated, bytes(expected))
        self.assertEqual(report["bytes_changed"], sum(a != b for a, b in zip(self.original, mutated)))
        self.assertEqual(report["bytes_overwritten"], len(seen) * OVERWRITE_LENGTH)

    def test_repeatability_of_database_and_log(self):
        first = mutate(self.source, self.output("a"), "0.2", 12345)
        second = mutate(self.source, self.output("b"), "0.2", 12345)
        self.assertEqual(first, second)
        for filename in ("corrupted.db", "mutation.json"):
            self.assertEqual((self.output("a").parent / filename).read_bytes(),
                             (self.output("b").parent / filename).read_bytes())

    def test_different_seeds_change_selection(self):
        first = mutate(self.source, self.output("a"), "0.3", 12345)
        second = mutate(self.source, self.output("b"), "0.3", 999)
        self.assertNotEqual(first["changes"], second["changes"])
        self.assertNotEqual(first["mutated_sha256"], second["mutated_sha256"])

    def test_global_random_state_is_unchanged(self):
        state = random.getstate()
        mutate(self.source, self.output(), "0.2", 12345)
        self.assertEqual(random.getstate(), state)

    def test_severity_uses_eligible_page_count_and_rounds_down(self):
        report = mutate(self.source, self.output(), "0.1")
        self.assertEqual(report["pages_overwritten"], report["eligible_pages"] // 10)
        self.assertEqual(report["effective_severity"], report["pages_overwritten"] / report["eligible_pages"])
        self.assertEqual(sum(report["eligible_pages_by_table"].values()), report["eligible_pages"])
        self.assertTrue(all(count > 0 for count in report["eligible_pages_by_table"].values()))
        self.assertLess(report["eligible_pages"], report["original_page_count"] - 1)

    def test_zero_and_small_positive_severity_preserve_exact_bytes(self):
        for name, severity in (("zero", "0"), ("tiny", "0.000001")):
            with self.subTest(severity=severity):
                report = mutate(self.source, self.output(name), severity)
                self.assertEqual(self.output(name).read_bytes(), self.original)
                self.assertEqual(report["changes"], [])
                self.assertEqual(report["effective_severity"], 0.0)
                self.assertFalse(report["seed_used"])

    def test_full_severity_targets_every_eligible_page(self):
        report = mutate(self.source, self.output(), 1)
        self.assertEqual(report["pages_overwritten"], report["eligible_pages"])
        self.assertEqual(report["effective_severity"], 1.0)
        self.assertEqual({page["page_number"] for page in report["eligible_population"]},
                         {change["page_number"] for change in report["changes"]})
        self.assertTrue(all(change["bytes_changed"] > 0 for change in report["changes"]))

    def test_empty_target_tables_have_no_eligible_pages(self):
        source = self.root / "empty.db"
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT)")
            conn.execute("CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER)")
            conn.commit()
        report = mutate(source, self.output(), 1)
        self.assertEqual(report["eligible_pages"], 0)
        self.assertEqual(report["effective_severity"], 0.0)
        self.assertEqual(self.output().read_bytes(), source.read_bytes())

    def test_short_cell_without_space_for_64_bytes_is_ineligible(self):
        source = self.root / "short.db"
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT)")
            conn.execute("INSERT INTO urls VALUES(1, 'a')")
            conn.commit()
        report = mutate(source, self.output(), 1)
        self.assertEqual(report["eligible_pages"], 0)
        self.assertEqual(self.output().read_bytes(), source.read_bytes())

    def test_page_sizes_and_auto_vacuum(self):
        for page_size in (512, 65536):
            with self.subTest(page_size=page_size):
                source = self.root / f"size_{page_size}.db"
                self.make_database(source, page_size, auto_vacuum=True)
                report = mutate(source, self.output(str(page_size)), 1)
                self.assertEqual(report["page_size"], page_size)
                self.assertEqual(report["original_size"], report["mutated_size"])
                self.assertGreater(report["pages_overwritten"], 0)
                with closing(sqlite3.connect(source)) as conn:
                    allowed = {number for number, in conn.execute(
                        "SELECT pageno FROM dbstat WHERE name IN ('urls', 'visits') AND pagetype='leaf'")}
                self.assertTrue(all(change["page_number"] in allowed for change in report["changes"]))
                for change in report["changes"]:
                    self.assertLessEqual(change["page_byte_offset"] + OVERWRITE_LENGTH, page_size)

    def test_invalid_severity_or_seed_creates_nothing(self):
        for value in ("-0.1", "1.1", "NaN", "Infinity", "abc"):
            with self.subTest(severity=value):
                with self.assertRaises(ValueError):
                    mutate(self.source, self.output(), value)
                self.assertFalse(self.output().parent.exists())
        for seed in (1.5, "12345", True, None):
            with self.subTest(seed=seed):
                with self.assertRaises(ValueError):
                    mutate(self.source, self.output(), "0.1", seed)
                self.assertFalse(self.output().parent.exists())

    def test_input_cannot_be_database_or_log_output(self):
        with self.assertRaises(ValueError):
            mutate(self.source, self.source, "0.1")
        with self.assertRaises(ValueError):
            mutate(self.source, self.root / "mutation.json", "0.1")
        log_named_source = self.root / "named_log" / "mutation.json"
        log_named_source.parent.mkdir()
        log_named_source.write_bytes(self.original)
        with self.assertRaises(ValueError):
            mutate(log_named_source, log_named_source.with_name("corrupted.db"), "0.1")
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_existing_outputs_are_preserved(self):
        for name, filename in (("database", "corrupted.db"), ("log", "mutation.json")):
            with self.subTest(filename=filename):
                output = self.output(name)
                output.parent.mkdir()
                existing = output.parent / filename
                existing.write_bytes(b"existing evidence")
                with self.assertRaises(FileExistsError):
                    mutate(self.source, output, "0.1")
                self.assertEqual(existing.read_bytes(), b"existing evidence")
                self.assertEqual(len(list(output.parent.iterdir())), 1)

    def test_sidecars_and_wal_header_are_rejected(self):
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(self.source) + suffix)
            sidecar.touch()
            try:
                with self.assertRaises(ValueError):
                    mutate(self.source, self.output(), "0.1")
            finally:
                sidecar.unlink()
        source = self.root / "wal.db"
        data = bytearray(self.original)
        data[18:20] = b"\x02\x02"
        source.write_bytes(data)
        with self.assertRaises(ValueError):
            mutate(source, self.output(), "0.1")
        self.assertFalse(self.output().parent.exists())

    def test_bad_or_already_damaged_database_is_rejected(self):
        for name, data in (("bad.db", b"not sqlite"), ("partial.db", self.original[:-1]),
                           ("damaged.db", self.original[:-4096])):
            with self.subTest(name=name):
                source = self.root / name
                source.write_bytes(data)
                with self.assertRaises(ValueError):
                    mutate(source, self.output(), "0.1")
                self.assertFalse(self.output().parent.exists())

    def test_missing_target_tables_and_without_rowid_are_rejected(self):
        for name, schema in (("unrelated.db", "CREATE TABLE records(id INTEGER PRIMARY KEY)"),
                             ("without_rowid.db", "CREATE TABLE urls(id INTEGER PRIMARY KEY) WITHOUT ROWID")):
            with self.subTest(name=name):
                source = self.root / name
                with closing(sqlite3.connect(source)) as conn:
                    conn.execute(schema)
                    conn.commit()
                with self.assertRaises(ValueError):
                    mutate(source, self.output(), "0.1")
                self.assertFalse(self.output().parent.exists())

    def test_missing_dbstat_has_clear_error(self):
        conn = sqlite3.connect(":memory:")
        wrapped = Mock(wraps=conn)

        def execute(sql):
            if sql.startswith("CREATE VIRTUAL TABLE"):
                raise sqlite3.OperationalError("no such module: dbstat")
            return conn.execute(sql)

        wrapped.execute.side_effect = execute
        with patch("synthdfbench.contrib.member3.mutations.partial_page_overwrite.sqlite3.connect", return_value=wrapped):
            with self.assertRaisesRegex(ValueError, "SQLITE_ENABLE_DBSTAT_VTAB"):
                discover_eligible_pages(read_standalone_database(self.source))

    def test_named_dbstat_table_cannot_shadow_discovery(self):
        with closing(sqlite3.connect(self.source)) as conn:
            conn.execute("CREATE TABLE dbstat(name TEXT, pageno INTEGER, pagetype TEXT)")
            conn.execute("INSERT INTO dbstat VALUES('urls', 1, 'leaf')")
            conn.commit()
        report = mutate(self.source, self.output(), "0.2")
        self.assertGreater(report["pages_overwritten"], 0)
        self.assertTrue(all(change["page_number"] > 1 for change in report["changes"]))


if __name__ == "__main__":
    unittest.main()
