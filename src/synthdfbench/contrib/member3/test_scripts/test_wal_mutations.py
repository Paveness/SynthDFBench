"""Explicit WAL tests; no existing benchmark cases are regenerated."""

import json
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from synthdfbench.contrib.member3.generators.sqlite.generator import generate
from synthdfbench.contrib.member3.generators.sqlite.wal_fixture import create_fixture
from synthdfbench.contrib.member3.experiments.wal_benchmark import run_benchmark
from synthdfbench.contrib.member3.mutations.base import sha256_bytes
from synthdfbench.contrib.member3.mutations.wal import canonicalize_wal, checksum, parse_wal, read_wal_pair
from synthdfbench.contrib.member3.mutations.wal_tail_truncation import mutate
from synthdfbench.contrib.member3.verification.wal_ground_truth import verify_pair


class WALMutationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        cls.shared_root = Path(cls.shared.name)
        generate("chrome-history", 80, 12345, str(cls.shared_root / "baseline"))
        cls.baseline = cls.shared_root / "baseline" / "clean.db"
        cls.baseline_truth = cls.shared_root / "baseline" / "ground_truth.json"
        cls.fixture = cls.shared_root / "fixture"
        create_fixture(cls.baseline, cls.baseline_truth, cls.fixture, transactions=20)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "input.db"
        self.wal_path = Path(str(self.source) + "-wal")
        self.truth_path = self.root / "ground_truth.json"
        self.source.write_bytes((self.fixture / "history.db").read_bytes())
        self.wal_path.write_bytes((self.fixture / "history.db-wal").read_bytes())
        self.truth_path.write_bytes((self.fixture / "ground_truth.json").read_bytes())
        self.original_db = self.source.read_bytes()
        self.original_wal = self.wal_path.read_bytes()

    def output(self, name="case"):
        return self.root / name

    def test_checksum_known_words_both_orders_and_unsigned_overflow(self):
        for byteorder, prefix in (("little", "<"), ("big", ">")):
            data = struct.pack(prefix + "IIII", 1, 2, 3, 4)
            self.assertEqual(checksum(data, byteorder), (7, 14))
            self.assertEqual(checksum(data[8:], byteorder, checksum(data[:8], byteorder)), (7, 14))
            self.assertEqual(checksum(struct.pack(prefix + "II", 0xFFFFFFFF, 0xFFFFFFFF), byteorder),
                             (0xFFFFFFFF, 0xFFFFFFFE))
        with self.assertRaises(ValueError):
            checksum(b"a", "little")

    def test_real_fixture_frames_commits_and_header(self):
        pair = read_wal_pair(self.source)
        self.assertEqual(pair.database[18:20], b"\x02\x02")
        self.assertEqual(pair.wal.page_size, 4096)
        self.assertEqual(len(pair.wal.commit_frames), 20)
        self.assertEqual(len(pair.wal.frames), 20)
        self.assertEqual(pair.wal.frames[0].byte_offset, 32)
        self.assertEqual(pair.wal.frames[-1].byte_end_exclusive, len(self.original_wal))

    def test_invalid_header_fields(self):
        for name, offset, value in (("magic", 0, 0), ("version", 4, 1), ("page size", 8, 1000)):
            with self.subTest(name=name):
                data = bytearray(self.original_wal)
                data[offset:offset + 4] = struct.pack(">I", value)
                with self.assertRaises(ValueError):
                    parse_wal(bytes(data))
        with self.assertRaises(ValueError):
            parse_wal(b"too short")
        with self.assertRaisesRegex(ValueError, "page sizes differ"):
            parse_wal(self.original_wal, 512)

    def test_header_checksum_corruption_is_rejected(self):
        data = bytearray(self.original_wal)
        data[24] ^= 1
        with self.assertRaisesRegex(ValueError, "header checksum"):
            parse_wal(bytes(data))

    def test_frame_checksum_corruption_is_rejected(self):
        data = bytearray(self.original_wal)
        data[32 + 24 + 100] ^= 1
        with self.assertRaisesRegex(ValueError, "frame 1 checksum"):
            parse_wal(bytes(data))

    def test_mismatched_salt_is_rejected(self):
        data = bytearray(self.original_wal)
        data[32 + 8] ^= 1
        with self.assertRaisesRegex(ValueError, "mismatched salts"):
            parse_wal(bytes(data))

    def test_invalid_frame_page_number_is_rejected(self):
        data = bytearray(self.original_wal)
        data[32:36] = b"\x00" * 4
        with self.assertRaisesRegex(ValueError, "invalid page number"):
            parse_wal(bytes(data))

    def test_partial_frame_and_stale_tail_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "partial frame"):
            parse_wal(self.original_wal[:-1])
        size = 24 + 4096
        with self.assertRaisesRegex(ValueError, "checksum"):
            parse_wal(self.original_wal + self.original_wal[-size:])

    def test_valid_checksum_uncommitted_tail_is_rejected(self):
        data = bytearray(self.original_wal)
        artifact = parse_wal(self.original_wal)
        last = artifact.frames[-1]
        previous = artifact.frames[-2]
        data[last.byte_offset + 4:last.byte_offset + 8] = b"\x00" * 4
        state = struct.unpack(">II", data[previous.byte_offset + 16:previous.byte_offset + 24])
        state = checksum(data[last.byte_offset:last.byte_offset + 8], artifact.checksum_byteorder, state)
        state = checksum(data[last.byte_offset + 24:last.byte_end_exclusive], artifact.checksum_byteorder, state)
        data[last.byte_offset + 16:last.byte_offset + 24] = struct.pack(">II", *state)
        with self.assertRaisesRegex(ValueError, "uncommitted transaction"):
            parse_wal(bytes(data))

    def test_big_endian_checksums_are_accepted_by_sqlite(self):
        encoded = canonicalize_wal(parse_wal(self.original_wal), b"12345678", "big")
        self.wal_path.write_bytes(encoded)
        self.assertEqual(parse_wal(encoded).checksum_byteorder, "big")
        verification = verify_pair(self.source, self.truth_path)
        self.assertEqual(verification["intact"], 80)
        self.assertEqual(verification["notes"], [])

    def test_zero_severity_preserves_database_and_wal(self):
        report = mutate(self.source, self.output(), 0)
        self.assertEqual((self.output() / "corrupted.db").read_bytes(), self.original_db)
        self.assertEqual((self.output() / "corrupted.db-wal").read_bytes(), self.original_wal)
        self.assertEqual(report["changes"], [])
        self.assertEqual(report["transactions_removed"], 0)
        self.assertEqual(verify_pair(self.output() / "corrupted.db", self.truth_path)["intact"], 80)

    def test_exact_tail_ranges_and_hashes(self):
        report = mutate(self.source, self.output(), "0.1")
        output_wal = (self.output() / "corrupted.db-wal").read_bytes()
        self.assertEqual(report["transactions_removed"], 2)
        self.assertEqual(report["effective_severity"], 0.1)
        self.assertEqual(output_wal, self.original_wal[:report["mutated_wal_size"]])
        self.assertEqual(output_wal[:32], self.original_wal[:32])
        self.assertEqual((self.output() / "corrupted.db").read_bytes(), self.original_db)
        self.assertEqual(self.source.read_bytes(), self.original_db)
        self.assertEqual(self.wal_path.read_bytes(), self.original_wal)
        change = report["changes"][0]
        self.assertEqual(change["removed_sha256"], sha256_bytes(self.original_wal[change["byte_offset"]:]))
        self.assertEqual(change["byte_end_exclusive"], len(self.original_wal))
        self.assertEqual(report["mutated_wal_sha256"], sha256_bytes(output_wal))
        for frame in report["removed_frames"]:
            self.assertEqual(frame["frame_sha256"], sha256_bytes(
                self.original_wal[frame["byte_offset"]:frame["byte_end_exclusive"]]))
        self.assertEqual(json.loads((self.output() / "mutation.json").read_text()), report)

    def test_semantic_changes_match_exact_removed_transactions(self):
        mutate(self.source, self.output(), "0.1")
        verification = verify_pair(self.output() / "corrupted.db", self.truth_path)
        transaction_log = json.loads((self.fixture / "fixture.json").read_text())["transaction_log"]
        expected_ids = {transaction["record_id"] for transaction in transaction_log[-2:]}
        self.assertEqual({record["record_id"] for record in verification["modified"]}, expected_ids)
        self.assertTrue(all(list(record["diffs"]) == ["title"] for record in verification["modified"]))
        self.assertEqual(verification["intact"], 78)
        self.assertEqual(verification["missing"], [])
        self.assertEqual(verification["extra"], [])
        self.assertEqual(verification["notes"], [])

    def test_full_severity_keeps_header_and_reverts_to_baseline(self):
        report = mutate(self.source, self.output(), 1)
        self.assertEqual((self.output() / "corrupted.db-wal").read_bytes(), self.original_wal[:32])
        self.assertEqual(report["transactions_removed"], 20)
        verification = verify_pair(self.output() / "corrupted.db", self.truth_path)
        self.assertEqual(len(verification["modified"]), 20)
        self.assertEqual(verification["intact"], 60)
        self.assertEqual(verification["notes"], [])
        baseline = verify_pair(self.output() / "corrupted.db", self.baseline_truth)
        self.assertEqual(baseline["intact"], 80)
        self.assertEqual(baseline["modified"], [])

    def test_small_severity_rounds_to_zero(self):
        report = mutate(self.source, self.output(), "0.001")
        self.assertEqual(report["transactions_removed"], 0)
        self.assertEqual((self.output() / "corrupted.db-wal").read_bytes(), self.original_wal)

    def test_repeatability_across_folders_and_seed_not_used(self):
        first = mutate(self.source, self.output("a"), "0.2", 12345)
        second = mutate(self.source, self.output("b"), "0.2", 12345)
        third = mutate(self.source, self.output("c"), "0.2", 999)
        self.assertEqual(first, second)
        for name in ("corrupted.db", "corrupted.db-wal", "mutation.json"):
            self.assertEqual((self.output("a") / name).read_bytes(), (self.output("b") / name).read_bytes())
        self.assertEqual(first["mutated_wal_sha256"], third["mutated_wal_sha256"])
        self.assertFalse(third["seed_used"])

    def test_existing_case_or_source_folder_is_preserved(self):
        self.output().mkdir()
        sentinel = self.output() / "evidence.txt"
        sentinel.write_text("keep")
        for output in (self.output(), self.root):
            with self.assertRaises(FileExistsError):
                mutate(self.source, output, "0.1")
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertEqual(self.source.read_bytes(), self.original_db)

    def test_invalid_severity_seed_and_pair_create_nothing(self):
        for value in ("-0.1", "1.1", "NaN", "Infinity", "abc"):
            with self.assertRaises(ValueError):
                mutate(self.source, self.output(), value)
        for seed in (True, None, "12345", 1.5):
            with self.assertRaises(ValueError):
                mutate(self.source, self.output(), "0.1", seed)
        self.wal_path.write_bytes(self.original_wal[:-1])
        with self.assertRaises(ValueError):
            mutate(self.source, self.output(), "0.1")
        self.assertFalse(self.output().exists())

    def test_live_sidecars_missing_wal_and_wrong_database_mode(self):
        for suffix in ("-shm", "-journal"):
            sidecar = Path(str(self.source) + suffix)
            sidecar.touch()
            try:
                with self.assertRaises(ValueError):
                    read_wal_pair(self.source)
            finally:
                sidecar.unlink()
        self.wal_path.unlink()
        with self.assertRaises(FileNotFoundError):
            read_wal_pair(self.source)
        self.wal_path.write_bytes(self.original_wal)
        database = bytearray(self.original_db)
        database[18:20] = b"\x01\x01"
        self.source.write_bytes(database)
        with self.assertRaises(ValueError):
            read_wal_pair(self.source)

    def test_fixture_repeatability_and_baseline_preservation(self):
        original_db = self.baseline.read_bytes()
        original_truth = self.baseline_truth.read_bytes()
        first = create_fixture(self.baseline, self.baseline_truth, self.output("first"), 20, 12345)
        second = create_fixture(self.baseline, self.baseline_truth, self.output("second"), 20, 12345)
        self.assertEqual(first, second)
        for path in self.output("first").iterdir():
            self.assertEqual(path.read_bytes(), (self.output("second") / path.name).read_bytes())
        self.assertEqual(self.baseline.read_bytes(), original_db)
        self.assertEqual(self.baseline_truth.read_bytes(), original_truth)
        self.assertFalse(Path(str(self.baseline) + "-wal").exists())

    def test_fixture_argument_and_truth_mismatch_checks(self):
        for transactions in (0, 1000, 81, True):
            with self.assertRaises(ValueError):
                create_fixture(self.baseline, self.baseline_truth, self.output(), transactions)
        with self.assertRaises(ValueError):
            create_fixture(self.baseline, self.baseline_truth, self.output(), 20, "12345")
        truth = json.loads(self.baseline_truth.read_text())
        truth["records"][0]["title"] = "wrong ground truth"
        bad_truth = self.root / "wrong.json"
        bad_truth.write_text(json.dumps(truth))
        with self.assertRaises(ValueError):
            create_fixture(self.baseline, bad_truth, self.output(), 20)
        self.assertFalse(self.output().exists())

    def test_verification_preserves_pair_and_does_not_create_evidence_shm(self):
        truth = self.truth_path.read_bytes()
        report = verify_pair(self.source, self.truth_path)
        self.assertTrue(report["source_files_preserved"])
        self.assertEqual(self.source.read_bytes(), self.original_db)
        self.assertEqual(self.wal_path.read_bytes(), self.original_wal)
        self.assertEqual(self.truth_path.read_bytes(), truth)
        self.assertFalse(Path(str(self.source) + "-shm").exists())

    def test_multiframe_transactions_are_removed_whole(self):
        live = self.root / "live.db"
        source = self.root / "multi.db"
        with closing(sqlite3.connect(live)) as conn:
            conn.execute("CREATE TABLE urls(id INTEGER PRIMARY KEY, title TEXT)")
            conn.executemany("INSERT INTO urls VALUES(?, ?)", [(i, "x" * 300) for i in range(300)])
            conn.commit()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            for title in ("a" * 300, "b" * 300):
                conn.execute("UPDATE urls SET title=? WHERE id IN (1, 250)", (title,))
                conn.commit()
            source.write_bytes(live.read_bytes())
            Path(str(source) + "-wal").write_bytes(Path(str(live) + "-wal").read_bytes())
        artifact = read_wal_pair(source).wal
        self.assertEqual(len(artifact.commit_frames), 2)
        self.assertGreater(artifact.commit_frames[0], 1)
        report = mutate(source, self.output(), "0.5")
        self.assertEqual(report["mutated_frames"], artifact.commit_frames[0])
        self.assertGreater(report["frames_removed"], 1)
        self.assertEqual(len(parse_wal((self.output() / "corrupted.db-wal").read_bytes()).commit_frames), 1)

    def test_benchmark_confirms_expected_loss_and_preserves_fixture(self):
        database = (self.fixture / "history.db").read_bytes()
        wal = (self.fixture / "history.db-wal").read_bytes()
        report = run_benchmark(self.fixture, self.output(), ("0", "0.1", "1"))
        self.assertTrue(report["all_expectations_met"])
        self.assertEqual([row["modified"] for row in report["cases"]], [0, 2, 20])
        self.assertEqual((self.fixture / "history.db").read_bytes(), database)
        self.assertEqual((self.fixture / "history.db-wal").read_bytes(), wal)
        self.assertEqual(json.loads((self.output() / "summary.json").read_text()), report)

    def test_benchmark_rejects_duplicate_levels_and_mismatched_manifest(self):
        with self.assertRaises(ValueError):
            run_benchmark(self.fixture, self.output(), ("0.1", "0.10"))
        fake = self.root / "fake_fixture"
        fake.mkdir()
        for name in ("history.db", "history.db-wal", "ground_truth.json", "fixture.json"):
            (fake / name).write_bytes((self.fixture / name).read_bytes())
        manifest = json.loads((fake / "fixture.json").read_text())
        manifest["wal_sha256"] = "wrong"
        (fake / "fixture.json").write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            run_benchmark(fake, self.output())
        self.assertFalse(self.output().exists())

    def test_wal_fixture_and_truncation_support_other_page_sizes(self):
        for page_size in (512, 65536):
            with self.subTest(page_size=page_size):
                baseline = self.root / f"baseline_{page_size}.db"
                baseline.write_bytes(self.baseline.read_bytes())
                with closing(sqlite3.connect(baseline)) as conn:
                    conn.execute(f"PRAGMA page_size={page_size}")
                    conn.execute("VACUUM")
                fixture = self.output(f"fixture_{page_size}")
                create_fixture(baseline, self.baseline_truth, fixture, 2, 12345)
                pair = read_wal_pair(fixture / "history.db")
                self.assertEqual(pair.wal.page_size, page_size)
                case = self.output(f"case_{page_size}")
                report = mutate(fixture / "history.db", case, "0.5")
                self.assertEqual(report["transactions_removed"], 1)
                self.assertEqual(report["wal_bytes_removed"] % (page_size + 24), 0)
                verified = verify_pair(case / "corrupted.db", fixture / "ground_truth.json")
                self.assertEqual(verified["intact"], 79)
                self.assertEqual(len(verified["modified"]), 1)
                self.assertEqual(verified["notes"], [])


if __name__ == "__main__":
    unittest.main()
