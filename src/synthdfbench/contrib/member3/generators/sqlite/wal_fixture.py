"""Build a deterministic synthetic, uncheckpointed browser-history WAL fixture.

Start from a COPY of a clean database. Change one distinct URL title per commit,
capture the main database and WAL before closing the writer, then canonicalize
synthetic WAL salts/checksums for repeatability. Original evidence is unchanged.
"""

import argparse
import copy
import json
import random
import sqlite3
import tempfile
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from synthdfbench.contrib.member3.mutations.base import read_standalone_database, sha256_bytes
from synthdfbench.contrib.member3.mutations.wal import canonicalize_wal, parse_wal
from synthdfbench.contrib.member3.test_scripts.verify_ground_truth import compare, read_db
from synthdfbench.contrib.member3.verification.wal_ground_truth import verify_pair


def create_fixture(input_path: str | Path, ground_truth_path: str | Path,
                   output_dir: str | Path, transactions: int = 20, seed: int = 12345) -> dict:
    if type(seed) is not int or type(transactions) is not int or not 1 <= transactions <= 999:
        raise ValueError("Expected an integer seed and 1..999 transactions.")
    source = Path(input_path).resolve(strict=True)
    truth_path = Path(ground_truth_path).resolve(strict=True)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing fixture folder.")
    artifact = read_standalone_database(source)
    truth_bytes = truth_path.read_bytes()
    baseline_truth = json.loads(truth_bytes)
    records = {record["record_id"]: record for record in baseline_truth["records"]}
    if len(records) != baseline_truth["record_count"] or transactions > len(records):
        raise ValueError("Ground truth must have unique records and at least one record per transaction.")
    selected_ids = random.Random(seed).sample(sorted(records), transactions)
    final_truth = copy.deepcopy(baseline_truth)
    final_records = {record["record_id"]: record for record in final_truth["records"]}
    transaction_log = []
    with tempfile.TemporaryDirectory(prefix="synthdfbench_wal_build_") as directory:
        live = Path(directory) / "history.db"
        live.write_bytes(artifact.data)
        urls, notes = read_db(str(live))
        intact, modified, missing, extra = compare(baseline_truth, urls)
        if notes or modified or missing or extra or len(intact) != len(records):
            raise ValueError("Source does not match its clean semantic ground truth.")
        with closing(sqlite3.connect(live)) as conn:
            if conn.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                raise ValueError("This SQLite runtime cannot create a WAL-mode fixture.")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA cache_spill=OFF")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            database_bytes = live.read_bytes()
            previous_commit = 0
            for number, record_id in enumerate(selected_ids, 1):
                old_title = records[record_id]["title"]
                if not isinstance(old_title, str) or len(old_title) < 5:
                    raise ValueError("Fixture titles must contain at least five characters.")
                new_title = f"W{number:03d}:" + old_title[5:]
                if new_title == old_title or len(new_title.encode('utf-8')) != len(old_title.encode('utf-8')):
                    raise ValueError("Fixture update must change a title without changing its byte length.")
                cursor = conn.execute("UPDATE urls SET title=? WHERE id=?", (new_title, record_id))
                if cursor.rowcount != 1:
                    raise ValueError("Fixture could not update the expected URL row.")
                conn.commit()
                wal = parse_wal(Path(str(live) + "-wal").read_bytes(), artifact.page_size)
                if len(wal.commit_frames) != number:
                    raise ValueError("Unexpected WAL reset, checkpoint or commit count while building fixture.")
                final_records[record_id]["title"] = new_title
                transaction_log.append({
                    "transaction_number": number, "record_id": record_id,
                    "old_title": old_title, "new_title": new_title,
                    "first_frame": previous_commit + 1, "commit_frame": wal.commit_frames[-1],
                })
                previous_commit = wal.commit_frames[-1]
            if live.read_bytes() != database_bytes:
                raise ValueError("Updates were checkpointed into the main database unexpectedly.")
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Generated WAL fixture failed its integrity check.")
            # Capture before close: SQLite may checkpoint/remove the live WAL
            # when its last connection closes. These are synthetic fixture bytes.
            captured_wal = parse_wal(Path(str(live) + "-wal").read_bytes(), artifact.page_size)
        salt = sha256(b"SynthDFBench WAL fixture v1\x00" + str(seed).encode('ascii')
                      + sha256(database_bytes).digest()).digest()[:8]
        wal_bytes = canonicalize_wal(captured_wal, salt)
        captured = Path(directory) / "captured.db"
        captured.write_bytes(database_bytes)
        Path(str(captured) + "-wal").write_bytes(wal_bytes)
        final_truth_bytes = (json.dumps(final_truth, indent=2, sort_keys=True, allow_nan=False) + "\n").encode('utf-8')
        captured_truth = Path(directory) / "final_truth.json"
        captured_truth.write_bytes(final_truth_bytes)
        verification = verify_pair(captured, captured_truth)
        if verification["notes"] or verification["modified"] or verification["missing"] or verification["extra"]:
            raise ValueError("Canonicalized fixture does not match its final ground truth.")
    if source.read_bytes() != artifact.data or truth_path.read_bytes() != truth_bytes:
        raise ValueError("Source or ground truth changed during fixture generation.")
    manifest = {
        "schema_version": "1.0", "fixture": "uncheckpointed_browser_history_title_updates",
        "fixture_version": "1.0", "seed": seed, "transactions": transactions,
        "record_count": len(records), "page_size": artifact.page_size,
        "sqlite_version": sqlite3.sqlite_version,
        "source_database_sha256": sha256_bytes(artifact.data),
        "source_ground_truth_sha256": sha256_bytes(truth_bytes),
        "database_sha256": sha256_bytes(database_bytes),
        "wal_sha256": sha256_bytes(wal_bytes),
        "ground_truth_sha256": sha256_bytes(final_truth_bytes),
        "wal_frames": len(captured_wal.frames),
        "database_not_checkpointed_after_updates": True,
        "salt_policy": "synthetic canonical salts derived from seed and baseline WAL-mode database hash",
        "wal_checkpoint_sequence": 0, "wal_checksum_byteorder": "little",
        "transaction_log": transaction_log,
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, data in (("history.db", database_bytes), ("history.db-wal", wal_bytes),
                       ("ground_truth.json", final_truth_bytes), ("baseline_ground_truth.json", truth_bytes)):
        with (output / name).open("xb") as stream:
            stream.write(data)
    for name, data in (("fixture.json", manifest), ("verification.json", verification)):
        with (output / name).open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Clean DELETE-mode browser-history database")
    parser.add_argument("--ground-truth", required=True)
    parser.add_argument("--output-dir", required=True, help="New fixture folder")
    parser.add_argument("--transactions", type=int, default=20)
    parser.add_argument("--seed", type=int, default=12345)
    args = parser.parse_args()
    try:
        report = create_fixture(args.input, args.ground_truth, args.output_dir, args.transactions, args.seed)
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        parser.error(str(exc))
    print(f"Fixture created: {report['transactions']} transactions, {report['wal_frames']} WAL frames")
    print(f"WAL SHA-256: {report['wal_sha256']}")


if __name__ == "__main__":
    main()
