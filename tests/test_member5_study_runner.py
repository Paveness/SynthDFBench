"""Scientific boundaries of the real private-copy companion query."""
import csv
import importlib.util
import json
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

spec = importlib.util.spec_from_file_location("member5_study_runner", Path(__file__).resolve().parents[1] / "scripts/run_member5_study.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class CompanionQueryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "tsk-extracted"
        self.source.mkdir()

    def database(self, rows, *, wal=False):
        database = self.root / "live.sqlite" if wal else self.source / "history.sqlite"
        connection = sqlite3.connect(database)
        if wal:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT,title TEXT,visit_count INTEGER,typed_count INTEGER,last_visit_time INTEGER,hidden INTEGER)")
        connection.executemany("INSERT INTO urls VALUES(?,?,?,?,?,?,?)", rows)
        connection.commit()
        if wal:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.execute("UPDATE urls SET title='committed WAL title' WHERE id=1")
            connection.commit()
            (self.source / "history.sqlite").write_bytes(database.read_bytes())
            (self.source / "history.sqlite-wal").write_bytes(Path(str(database) + "-wal").read_bytes())
        connection.close()

    def test_wal_is_read_and_authoritative_pair_is_preserved(self):
        self.database([(1, "https://example.test", "baseline title", 1, 0, 13400000000000000, 0)], wal=True)
        before = {path.name: path.read_bytes() for path in self.source.iterdir()}
        state, exported = runner.run_query(self.source, self.root / "attempt")
        self.assertEqual(state["status"], "success")
        self.assertEqual(state["rows"], 1)
        with exported.open(encoding="utf-8", newline="") as stream:
            self.assertEqual(list(csv.DictReader(stream))[0]["title"], "committed WAL title")
        self.assertEqual({path.name: path.read_bytes() for path in self.source.iterdir()}, before)
        self.assertFalse(state["controls"]["immutable"])

    def test_corrupt_database_preserves_error_and_has_no_usable_export(self):
        database = self.source / "history.sqlite"
        database.write_bytes(b"not a SQLite database")
        state, exported = runner.run_query(self.source, self.root / "attempt")
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["row_count"], 0)
        self.assertIsNone(exported)
        self.assertIsNotNone(state["error"])
        self.assertEqual(database.read_bytes(), b"not a SQLite database")

    def test_blob_is_explicit_partial_failure_and_keeps_actual_prior_row(self):
        self.database([(1, "https://example.test/1", "readable", 1, 0, 13400000000000000, 0),
                       (2, "https://example.test/2", sqlite3.Binary(b"blob-title"), 1, 0, 13400000000000000, 0)])
        state, exported = runner.run_query(self.source, self.root / "attempt")
        self.assertEqual(state["status"], "partial")
        self.assertEqual(state["row_count"], 1)
        self.assertEqual(state["error"]["stage"], "serialization")
        self.assertIn("bytes", state["error"]["message"])
        with exported.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "readable")
        journal = self.root / "attempt/query/rows.jsonl"
        self.assertEqual(len(journal.read_text(encoding="utf-8").splitlines()), 1)

    def interrupted_process(self, journal, *, reported_rows=0, completed=False, timed_out=True,
                            initialize=True, raw_csv=b"original worker CSV remains preserved\n"):
        def process(command, **kwargs):
            output = Path(command[command.index("--output") + 1])
            if initialize:
                output.mkdir()
                (output / "worker.json").write_text(json.dumps({
                    "completed": completed, "rows": reported_rows, "error": None,
                    "runtime": {"python": "fixture", "sqlite": "fixture"},
                }), encoding="utf-8")
                if journal is not None:
                    (output / "rows.jsonl").write_bytes(journal)
                (output / "urls.csv").write_bytes(raw_csv)
            if timed_out:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"], output=b"timeout stdout", stderr=b"timeout stderr")
            return subprocess.CompletedProcess(command, 0 if completed else 1, stdout=b"", stderr=b"")
        return process

    def test_timeout_recovers_complete_rows_despite_stale_state_and_preserves_trailing_frame(self):
        rows = [[1, "https://example.test/1", "first observed", 1, 0, 13400000000000000, 0],
                [2, "https://example.test/2", "second observed", 2, 0, 13400000000000001, 0]]
        self.database(rows)
        trailing = b'[3,"https://example.test/unconfirmed","unfinished'
        journal = b"".join(json.dumps(row).encode("utf-8") + b"\n" for row in rows) + trailing
        original_csv = b'worker CSV may end at a different position,"unfinished'
        attempt = self.root / "timeout-attempt"
        before = {path.name: path.read_bytes() for path in self.source.iterdir()}
        with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(
            journal, reported_rows=1, raw_csv=original_csv,
        )):
            state, exported = runner.run_query(self.source, attempt)
        self.assertEqual(state["status"], "partial")
        self.assertEqual(state["row_count"], 2)
        self.assertEqual(state["worker_reported"]["rows"], 1)
        self.assertEqual(state["error"]["stage"], "timeout")
        self.assertEqual(state["timeout_recovery"]["excluded_trailing_bytes"], len(trailing))
        self.assertTrue(state["timeout_recovery"]["unterminated_trailing_frame"])
        self.assertEqual(exported, attempt / "timeout-complete-rows.csv")
        with exported.open(encoding="utf-8", newline="") as stream:
            recovered = list(csv.reader(stream))
        self.assertEqual(recovered[0], list(runner.HEADERS))
        self.assertEqual([row[2] for row in recovered[1:]], ["first observed", "second observed"])
        self.assertEqual((attempt / "query/urls.csv").read_bytes(), original_csv)
        self.assertEqual((attempt / "query/rows.jsonl").read_bytes(), journal)
        self.assertEqual({path.name: path.read_bytes() for path in self.source.iterdir()}, before)

    def test_timeout_without_complete_rows_is_failed_and_does_not_invent_export(self):
        self.database([])
        trailing = b'[1,"only a partial journal frame'
        attempt = self.root / "empty-timeout"
        with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(trailing)):
            state, exported = runner.run_query(self.source, attempt)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["row_count"], 0)
        self.assertIsNone(exported)
        self.assertFalse((attempt / "timeout-complete-rows.csv").exists())
        self.assertEqual((attempt / "query/rows.jsonl").read_bytes(), trailing)
        self.assertEqual(state["timeout_recovery"]["excluded_trailing_bytes"], len(trailing))

    def test_timeout_before_worker_initialization_preserves_unknown_worker_state(self):
        self.database([])
        attempt = self.root / "initialization-timeout"
        with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(b"", initialize=False)):
            state, exported = runner.run_query(self.source, attempt)
        self.assertEqual(state["status"], "failed")
        self.assertIsNone(exported)
        self.assertIsNone(state["worker_reported"])
        self.assertEqual(state["runtime_source"], "requested_parent_interpreter_unconfirmed_worker")
        self.assertFalse(state["timeout_recovery"]["journal_present"])
        self.assertIsNone(state["timeout_recovery"]["worker_reported_rows"])

    def test_completed_or_non_timeout_count_mismatches_remain_protocol_errors(self):
        row = [1, "https://example.test/1", "observed", 1, 0, 13400000000000000, 0]
        self.database([row])
        journal = json.dumps(row).encode("utf-8") + b"\n"
        for index, (timed_out, completed) in enumerate(((False, True), (True, True), (False, False))):
            with self.subTest(timed_out=timed_out, completed=completed):
                with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(
                    journal, reported_rows=0, completed=completed, timed_out=timed_out,
                )):
                    with self.assertRaisesRegex(RuntimeError, "journal disagrees"):
                        runner.run_query(self.source, self.root / f"invalid-state-{index}")

    def test_timeout_does_not_accept_invalid_complete_journal_frames(self):
        self.database([])
        journal = json.dumps([True, "url", "title", 1, 0, 1, 0]).encode("utf-8") + b"\n"
        with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(journal)):
            with self.assertRaisesRegex(RuntimeError, "invalid complete row journal frame"):
                runner.run_query(self.source, self.root / "invalid-row")

    def test_completed_state_cannot_claim_unterminated_journal_is_complete(self):
        self.database([])
        with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(
            b"[1", reported_rows=0, completed=True,
        )):
            with self.assertRaisesRegex(RuntimeError, "unterminated row journal frame"):
                runner.run_query(self.source, self.root / "invalid-completed-tail")

    def test_completed_state_requires_a_journal_even_when_no_rows_are_reported(self):
        self.database([])
        with patch.object(runner.subprocess, "run", side_effect=self.interrupted_process(
            None, reported_rows=0, completed=True,
        )):
            with self.assertRaisesRegex(RuntimeError, "completed worker has no row journal"):
                runner.run_query(self.source, self.root / "invalid-completed-missing-journal")


if __name__ == "__main__":
    unittest.main()
