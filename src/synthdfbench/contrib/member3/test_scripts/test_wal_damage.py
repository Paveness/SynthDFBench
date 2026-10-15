"""Damage tests use isolated synthetic fixtures; existing cases remain untouched."""

import json
import random
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from synthdfbench.contrib.member3.experiments.wal_damage_benchmark import audit_bytes, run_benchmark, truth_at_commit
from synthdfbench.contrib.member3.generators.sqlite.generator import generate
from synthdfbench.contrib.member3.generators.sqlite.wal_fixture import create_fixture as title_fixture
from synthdfbench.contrib.member3.generators.sqlite.wal_mixed_fixture import create_fixture as mixed_fixture
from synthdfbench.contrib.member3.mutations.base import sha256_bytes
from synthdfbench.contrib.member3.mutations.wal import canonicalize_wal, checksum, parse_wal, read_wal_pair
from synthdfbench.contrib.member3.mutations.wal_damage import committed_snapshots, discover_frame_targets, scan_wal
from synthdfbench.contrib.member3.mutations.wal_partial_frame import mutate as partial
from synthdfbench.contrib.member3.mutations.wal_payload_overwrite import mutate as payload
from synthdfbench.contrib.member3.verification.wal_damage_ground_truth import verify_pair


class WALDamageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shared.cleanup)
        cls.shared_root = Path(cls.shared.name)
        generate("chrome-history", 80, 12345, str(cls.shared_root / "baseline"))
        cls.baseline = cls.shared_root / "baseline/clean.db"
        cls.baseline_truth = cls.shared_root / "baseline/ground_truth.json"
        cls.titles = cls.shared_root / "titles"
        cls.mixed = cls.shared_root / "mixed"
        title_fixture(cls.baseline, cls.baseline_truth, cls.titles, 4)
        mixed_fixture(cls.baseline, cls.baseline_truth, cls.mixed, 4)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "source.db"
        self.wal_path = Path(str(self.source) + "-wal")
        self.truth = self.root / "truth.json"
        self.copy_fixture(self.titles)

    def copy_fixture(self, fixture):
        self.source.write_bytes((fixture / "history.db").read_bytes())
        self.wal_path.write_bytes((fixture / "history.db-wal").read_bytes())
        self.truth.write_bytes((fixture / "ground_truth.json").read_bytes())
        self.original_db, self.original_wal = self.source.read_bytes(), self.wal_path.read_bytes()

    def output(self, name="case"):
        return self.root / name

    def test_scan_clean_and_partial_prefix(self):
        clean = scan_wal(self.original_wal)
        self.assertIsNone(clean.stop_reason)
        self.assertEqual(len(clean.artifact.commit_frames), 4)
        damaged = scan_wal(self.original_wal[:-1])
        self.assertEqual(damaged.stop_reason, "partial_frame")
        self.assertEqual(len(damaged.artifact.commit_frames), 3)
        self.assertEqual(damaged.reader_prefix_size, 32 + 3 * 4120)

    def test_bad_header_remains_fatal(self):
        data = bytearray(self.original_wal)
        data[24] ^= 1
        with self.assertRaises(ValueError):
            scan_wal(bytes(data))

    def test_scan_stops_at_first_bad_frame_even_with_later_commits(self):
        artifact = parse_wal(self.original_wal)
        second = artifact.frames[1]
        data = bytearray(self.original_wal)
        data[second.byte_offset + 24 + 100] ^= 1
        scan = scan_wal(bytes(data))
        self.assertEqual(scan.stop_reason, "checksum_mismatch")
        self.assertEqual(scan.first_invalid_frame, 2)
        self.assertEqual(len(scan.artifact.commit_frames), 1)
        for offset, reason in ((second.byte_offset + 8, "salt_mismatch"), (second.byte_offset, "invalid_page_number_or_count")):
            data = bytearray(self.original_wal)
            if reason == "salt_mismatch":
                data[offset] ^= 1
            else:
                data[offset:offset + 4] = b"\x00" * 4
            self.assertEqual(scan_wal(bytes(data)).stop_reason, reason)

    def test_valid_uncommitted_tail_excludes_transaction(self):
        artifact = parse_wal(self.original_wal)
        data = bytearray(self.original_wal)
        last, previous = artifact.frames[-1], artifact.frames[-2]
        data[last.byte_offset + 4:last.byte_offset + 8] = b"\x00" * 4
        state = struct.unpack(">II", data[previous.byte_offset + 16:previous.byte_offset + 24])
        state = checksum(data[last.byte_offset:last.byte_offset + 8], artifact.checksum_byteorder, state)
        state = checksum(data[last.byte_offset + 24:last.byte_end_exclusive], artifact.checksum_byteorder, state)
        data[last.byte_offset + 16:last.byte_offset + 24] = struct.pack(">II", *state)
        scan = scan_wal(bytes(data))
        self.assertEqual(scan.stop_reason, "uncommitted_tail")
        self.assertEqual(len(scan.artifact.frames), 4)
        self.assertEqual(scan.reader_frame_count, 3)
        with self.assertRaises(ValueError):
            parse_wal(bytes(data))

    def test_partial_exact_cut_hashes_and_unchanged_database(self):
        report = partial(self.source, self.output(), "0.1")
        self.assertEqual(report["bytes_removed"], 411)
        self.assertEqual((self.output() / "corrupted.db-wal").read_bytes(), self.original_wal[:-411])
        self.assertEqual((self.output() / "corrupted.db").read_bytes(), self.original_db)
        self.assertTrue(audit_bytes(self.original_db, self.original_wal, self.output(), report))
        self.assertEqual(verify_pair(self.output() / "corrupted.db", self.truth)["intact"], 79)

    def test_partial_full_severity_leaves_one_byte_of_last_frame(self):
        report = partial(self.source, self.output(), 1)
        self.assertEqual(report["last_frame_bytes_remaining"], 1)
        self.assertEqual(report["wal_scan"]["trailing_bytes"], 1)
        self.assertEqual(report["wal_scan"]["valid_committed_transactions"], 3)

    def test_partial_zero_and_tiny_severity_are_exact_copies(self):
        for name, level in (("zero", "0"), ("tiny", "0.0000001")):
            report = partial(self.source, self.output(name), level)
            self.assertEqual(report["changes"], [])
            self.assertEqual((self.output(name) / "corrupted.db-wal").read_bytes(), self.original_wal)

    def test_partial_multiframe_transaction_loss(self):
        self.copy_fixture(self.mixed)
        report = partial(self.source, self.output(), "0.1")
        verification = verify_pair(self.output() / "corrupted.db", self.truth)
        self.assertEqual(report["wal_scan"]["valid_committed_transactions"], 3)
        self.assertEqual(verification["intact"], 77)
        self.assertEqual(len(verification["modified"]), 2)
        self.assertEqual(len(verification["missing"]), 1)
        self.assertEqual(len(verification["extra"]), 1)
        self.assertEqual(verification["notes"], [])

    def test_preserve_policy_changes_only_logged_payload_windows(self):
        report = payload(self.source, self.output(), "0.5", 12345, "preserve")
        changed = (self.output() / "corrupted.db-wal").read_bytes()
        self.assertEqual(len(changed), len(self.original_wal))
        self.assertEqual(changed[:32], self.original_wal[:32])
        self.assertTrue(audit_bytes(self.original_db, self.original_wal, self.output(), report))
        artifact = parse_wal(self.original_wal)
        for frame in artifact.frames:
            self.assertEqual(changed[frame.byte_offset:frame.byte_offset + 24],
                             self.original_wal[frame.byte_offset:frame.byte_offset + 24])
        self.assertTrue(all(change["operation"] == "overwrite_payload" for change in report["changes"]))
        self.assertEqual(report["wal_scan"]["first_invalid_frame"], min(change["frame_number"] for change in report["changes"]))

    def test_recompute_policy_changes_payload_and_checksum_fields_only(self):
        report = payload(self.source, self.output(), "0.5", 12345, "recompute")
        changed = (self.output() / "corrupted.db-wal").read_bytes()
        self.assertEqual(len(parse_wal(changed).commit_frames), 4)
        self.assertIsNone(report["wal_scan"]["stop_reason"])
        self.assertTrue(audit_bytes(self.original_db, self.original_wal, self.output(), report))
        self.assertGreater(report["checksum_fields_changed"], 0)
        self.assertEqual(changed[:32], self.original_wal[:32])
        for frame in parse_wal(self.original_wal).frames:
            self.assertEqual(changed[frame.byte_offset:frame.byte_offset + 16],
                             self.original_wal[frame.byte_offset:frame.byte_offset + 16])
        self.assertEqual(report["bytes_changed"], sum(a != b for a, b in zip(changed, self.original_wal)))

    def test_reproducibility_logs_and_global_random_state(self):
        state = random.getstate()
        first = payload(self.source, self.output("a"), "0.5", 12345, "recompute")
        second = payload(self.source, self.output("b"), "0.5", 12345, "recompute")
        self.assertEqual(first, second)
        for name in ("corrupted.db", "corrupted.db-wal", "mutation.json"):
            self.assertEqual((self.output("a") / name).read_bytes(), (self.output("b") / name).read_bytes())
        self.assertEqual(random.getstate(), state)

    def test_different_seeds_change_payload_targets(self):
        first = payload(self.source, self.output("a"), "0.5", 12345)
        second = payload(self.source, self.output("b"), "0.5", 999)
        self.assertNotEqual(first["changes"], second["changes"])
        self.assertNotEqual(first["mutated_wal_sha256"], second["mutated_wal_sha256"])

    def test_zero_payload_severity_preserves_wal_under_both_policies(self):
        for policy in ("preserve", "recompute"):
            report = payload(self.source, self.output(policy), 0, 12345, policy)
            self.assertEqual(report["changes"], [])
            self.assertEqual((self.output(policy) / "corrupted.db-wal").read_bytes(), self.original_wal)

    def test_header_only_wal_is_noop(self):
        self.wal_path.write_bytes(self.original_wal[:32])
        for name, operator in (("partial", partial), ("payload", payload)):
            report = operator(self.source, self.output(name), 1)
            self.assertEqual(report["changes"], [])
            self.assertEqual((self.output(name) / "corrupted.db-wal").read_bytes(), self.original_wal[:32])

    def test_existing_cases_and_source_folders_are_preserved(self):
        self.output().mkdir()
        sentinel = self.output() / "evidence"
        sentinel.write_bytes(b"keep")
        for operator in (partial, payload):
            for output in (self.output(), self.root):
                with self.assertRaises(FileExistsError):
                    operator(self.source, output, "0.1")
        self.assertEqual(sentinel.read_bytes(), b"keep")
        self.assertEqual(self.source.read_bytes(), self.original_db)

    def test_invalid_arguments_create_no_output(self):
        for operator in (partial, payload):
            for severity in ("NaN", "Infinity", "abc", "-0.1", "1.1"):
                with self.assertRaises(ValueError):
                    operator(self.source, self.output(), severity)
            for seed in (True, None, "12345", 1.5):
                with self.assertRaises(ValueError):
                    operator(self.source, self.output(), "0.1", seed)
        with self.assertRaises(ValueError):
            payload(self.source, self.output(), "0.1", 12345, "unspecified")
        self.assertFalse(self.output().exists())

    def test_damaged_sources_remain_rejected_by_mutators(self):
        self.wal_path.write_bytes(self.original_wal[:-1])
        for operator in (partial, payload):
            with self.assertRaises(ValueError):
                operator(self.source, self.output(), "0.1")
        self.assertFalse(self.output().exists())

    def test_mixed_fixture_repeatability_and_original_preservation(self):
        baseline, truth = self.baseline.read_bytes(), self.baseline_truth.read_bytes()
        first = mixed_fixture(self.baseline, self.baseline_truth, self.output("a"), 4)
        second = mixed_fixture(self.baseline, self.baseline_truth, self.output("b"), 4)
        self.assertEqual(first, second)
        for path in self.output("a").iterdir():
            self.assertEqual(path.read_bytes(), (self.output("b") / path.name).read_bytes())
        self.assertEqual(self.baseline.read_bytes(), baseline)
        self.assertEqual(self.baseline_truth.read_bytes(), truth)

    def test_mixed_log_replays_to_independent_final_ground_truth(self):
        manifest = json.loads((self.mixed / "fixture.json").read_bytes())
        baseline = json.loads((self.mixed / "baseline_ground_truth.json").read_bytes())
        final = json.loads((self.mixed / "ground_truth.json").read_bytes())
        self.assertEqual(truth_at_commit(manifest, baseline, 4), final)
        self.assertEqual(truth_at_commit(manifest, baseline, 0), baseline)
        for transaction in manifest["transaction_log"]:
            self.assertEqual([item["operation"] for item in transaction["operations"]],
                             ["update_title", "update_title", "delete_url_and_visits", "insert_url_and_visit"])

    def test_historical_targets_cover_both_tables_and_preserve_snapshots(self):
        pair = read_wal_pair(self.mixed / "history.db")
        before = pair.database, pair.wal.data
        targets = discover_frame_targets(pair)
        self.assertEqual({target.table for target in targets}, {"urls", "visits"})
        for target in targets:
            frame = pair.wal.frames[target.number - 1]
            page = pair.wal.data[frame.byte_offset + 24:frame.byte_end_exclusive]
            self.assertEqual(page[0], 0x0D)
            self.assertGreater(target.page_number, 1)
            self.assertTrue(all(offset + 64 <= pair.wal.page_size - pair.database[20]
                                for offset in target.cell_offsets))
        snapshots = list(committed_snapshots(pair))
        self.assertEqual(len(snapshots), 4)
        self.assertTrue(all(snapshot.data[18:20] == b"\x01\x01" for first, last, snapshot in snapshots))
        self.assertEqual((pair.database, pair.wal.data), before)

    def test_big_endian_damage_and_recomputed_checksums(self):
        self.wal_path.write_bytes(canonicalize_wal(parse_wal(self.original_wal), b"12345678", "big"))
        report = payload(self.source, self.output(), "0.5", 12345, "recompute")
        self.assertIsNone(report["wal_scan"]["stop_reason"])
        self.assertEqual(parse_wal((self.output() / "corrupted.db-wal").read_bytes()).checksum_byteorder, "big")

    def test_verification_preserves_sources_and_does_not_create_shm(self):
        partial(self.source, self.output(), "0.1")
        database = self.output() / "corrupted.db"
        before = database.read_bytes(), Path(str(database) + "-wal").read_bytes(), self.truth.read_bytes()
        report = verify_pair(database, self.truth)
        self.assertTrue(report["source_files_preserved"])
        self.assertEqual((database.read_bytes(), Path(str(database) + "-wal").read_bytes(), self.truth.read_bytes()), before)
        self.assertFalse(Path(str(database) + "-shm").exists())

    def test_blob_and_out_of_range_timestamp_damage_is_reportable(self):
        with closing(sqlite3.connect(self.source)) as conn:
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("UPDATE urls SET title=? WHERE id=1", (sqlite3.Binary(b"\xff\x00"),))
            conn.execute("UPDATE urls SET last_visit_time=? WHERE id=2", (9223372036854775807,))
            conn.commit()
            acquired = self.root / "acquired.db"
            acquired.write_bytes(self.source.read_bytes())
            Path(str(acquired) + "-wal").write_bytes(self.wal_path.read_bytes())
        report = verify_pair(acquired, self.truth)
        json.dumps(report, allow_nan=False)
        record = next(item for item in report["modified"] if item["record_id"] == 1)
        self.assertEqual(record["diffs"]["title"]["found"], {"storage_type": "blob", "hex": "ff00"})
        self.assertTrue(any("timestamp outside" in note for note in report["notes"]))

    def test_byte_audit_catches_unlogged_change_even_with_updated_file_hash(self):
        report = payload(self.source, self.output(), "0.5")
        path = self.output() / "corrupted.db-wal"
        data = bytearray(path.read_bytes())
        data[12] ^= 1
        path.write_bytes(data)
        report["mutated_wal_sha256"] = sha256_bytes(data)
        self.assertFalse(audit_bytes(self.original_db, self.original_wal, self.output(), report))

    def test_benchmark_checks_title_and_mixed_prefix_semantics(self):
        for name, fixture in (("titles", self.titles), ("mixed", self.mixed)):
            report = run_benchmark(fixture, self.output(name), ("0", "0.5"), (12345,))
            self.assertTrue(report["all_checks_passed"])
            self.assertEqual(len(report["cases"]), 8)
            self.assertTrue(all(row["byte_audit_confirmed"] for row in report["cases"]))
            self.assertTrue(any(row["expected_prefix_semantics_confirmed"] is None for row in report["cases"]))

    def test_mixed_invalid_arguments_and_duplicate_benchmark_levels(self):
        for transactions, updates in ((0, 2), (999, 2), (4, 0), (4, 9), (True, 2)):
            with self.assertRaises(ValueError):
                mixed_fixture(self.baseline, self.baseline_truth, self.output(), transactions, 12345, updates)
        with self.assertRaises(ValueError):
            run_benchmark(self.mixed, self.output(), ("0.1", "0.10"))
        self.assertFalse(self.output().exists())

    def test_damage_matrix_supports_512_and_65536_byte_pages(self):
        for page_size in (512, 65536):
            with self.subTest(page_size=page_size):
                baseline = self.root / f"baseline_{page_size}.db"
                baseline.write_bytes(self.baseline.read_bytes())
                with closing(sqlite3.connect(baseline)) as conn:
                    conn.execute(f"PRAGMA page_size={page_size}")
                    conn.execute("VACUUM")
                fixture = self.output(f"fixture_{page_size}")
                mixed_fixture(baseline, self.baseline_truth, fixture, 2)
                report = run_benchmark(fixture, self.output(f"matrix_{page_size}"), ("0", "0.5"), (12345,))
                self.assertTrue(report["all_checks_passed"])


if __name__ == "__main__":
    unittest.main()
