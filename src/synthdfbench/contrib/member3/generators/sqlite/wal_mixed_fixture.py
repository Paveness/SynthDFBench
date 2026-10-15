"""Generate uncheckpointed WAL transactions with updates, URL/visit inserts and deletes."""

import argparse
import copy
import json
import random
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history import to_chrome_time
from synthdfbench.contrib.member3.mutations.base import read_standalone_database, sha256_bytes
from synthdfbench.contrib.member3.mutations.wal import canonicalize_wal, parse_wal
from synthdfbench.contrib.member3.test_scripts.verify_ground_truth import compare, read_db
from synthdfbench.contrib.member3.verification.wal_damage_ground_truth import compare_bytes


def create_fixture(input_path: str | Path, ground_truth_path: str | Path, output_dir: str | Path,
                   transactions: int = 20, seed: int = 12345, updates_per_transaction: int = 2) -> dict:
    if (type(seed) is not int or type(transactions) is not int or not 1 <= transactions <= 999
            or type(updates_per_transaction) is not int or not 1 <= updates_per_transaction <= 8):
        raise ValueError("Expected an integer seed, 1..999 transactions and 1..8 updates per transaction.")
    source = Path(input_path).resolve(strict=True)
    truth_path = Path(ground_truth_path).resolve(strict=True)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing fixture folder.")
    artifact = read_standalone_database(source)
    truth_bytes = truth_path.read_bytes()
    original_truth = json.loads(truth_bytes)
    records = {row["record_id"]: copy.deepcopy(row) for row in original_truth["records"]}
    width = updates_per_transaction + 1
    if len(records) != original_truth["record_count"] or transactions * width > len(records):
        raise ValueError("Source must have unique records and enough distinct rows for all updates/deletes.")
    chosen = random.Random(seed).sample(sorted(records), transactions * width)
    first_insert_id = max(records) + 1
    log = []
    with tempfile.TemporaryDirectory(prefix="synthdfbench_mixed_wal_") as directory:
        live = Path(directory) / "history.db"
        live.write_bytes(artifact.data)
        urls, notes = read_db(str(live))
        intact, modified, missing, extra = compare(original_truth, urls)
        if notes or modified or missing or extra or len(intact) != len(records):
            raise ValueError("Source does not match its clean ground truth.")
        with closing(sqlite3.connect(live)) as conn:
            first_visit_id = conn.execute("SELECT coalesce(max(id),0)+1 FROM visits").fetchone()[0]
            if conn.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
                raise ValueError("SQLite could not enter WAL mode.")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("PRAGMA cache_spill=OFF")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            database = live.read_bytes()
            previous = 0
            for number in range(1, transactions + 1):
                operations = []
                ids = chosen[(number - 1) * width:number * width]
                for record_id in ids[:-1]:
                    before = records[record_id]["title"]
                    if not isinstance(before, str) or len(before) < 5:
                        raise ValueError("Expected titles with at least five characters.")
                    after = f"M{number:03d}:" + before[5:]
                    if after == before or len(after.encode('utf-8')) != len(before.encode('utf-8')):
                        raise ValueError("Update must change a title without changing its byte length.")
                    conn.execute("UPDATE urls SET title=? WHERE id=?", (after, record_id))
                    records[record_id]["title"] = after
                    operations.append({"operation": "update_title", "record_id": record_id,
                                       "before_title": before, "after_title": after})
                deleted = records.pop(ids[-1])
                conn.execute("DELETE FROM visits WHERE url=?", (ids[-1],))
                conn.execute("DELETE FROM urls WHERE id=?", (ids[-1],))
                operations.append({"operation": "delete_url_and_visits", "record": deleted})
                record_id = first_insert_id + number - 1
                visit_id = first_visit_id + number - 1
                when = datetime(2026, 4, 1, tzinfo=timezone.utc) + timedelta(seconds=number)
                url = f"https://wal-fixture.example.test/{seed}/{number}"
                title = f"WAL inserted record {number:04d}"
                chrome_time = to_chrome_time(when)
                conn.execute("INSERT INTO urls VALUES(?,?,?,?,?,?,0)", (record_id, url, title, 1, 0, chrome_time))
                conn.execute("INSERT INTO visits VALUES(?,?,?,?,?,NULL,?)", (visit_id, record_id, chrome_time, 0, 0, 0))
                inserted = {"record_id": record_id, "url": url, "title": title, "visit_count": 1,
                            "timestamp": when.strftime("%Y-%m-%dT%H:%M:%S"), "visit_ids": [visit_id]}
                records[record_id] = inserted
                operations.append({"operation": "insert_url_and_visit", "record": inserted})
                conn.commit()
                wal = parse_wal(Path(str(live) + "-wal").read_bytes(), artifact.page_size)
                if len(wal.commit_frames) != number:
                    raise ValueError("Unexpected WAL reset or transaction count.")
                log.append({"transaction_number": number, "first_frame": previous + 1,
                            "commit_frame": wal.commit_frames[-1], "operations": operations})
                previous = wal.commit_frames[-1]
            if live.read_bytes() != database:
                raise ValueError("Mixed transactions were unexpectedly checkpointed.")
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Mixed fixture has integrity errors.")
            captured = parse_wal(Path(str(live) + "-wal").read_bytes(), artifact.page_size)
        salt = sha256(b"SynthDFBench mixed WAL fixture v1\x00" + str(seed).encode('ascii')
                      + sha256(database).digest()).digest()[:8]
        wal_bytes = canonicalize_wal(captured, salt)
        final_truth = copy.deepcopy(original_truth)
        final_truth["records"] = [records[key] for key in sorted(records)]
        final_truth["record_count"] = len(records)
        final_bytes = (json.dumps(final_truth, indent=2, sort_keys=True, allow_nan=False) + "\n").encode('utf-8')
        verification = compare_bytes(database, wal_bytes, final_truth)
        if verification["notes"] or verification["modified"] or verification["missing"] or verification["extra"]:
            raise ValueError("Canonical mixed fixture does not match its final ground truth.")
    if source.read_bytes() != artifact.data or truth_path.read_bytes() != truth_bytes:
        raise ValueError("Original source or ground truth changed while building the mixed fixture.")
    manifest = {
        "schema_version": "1.0", "fixture": "uncheckpointed_browser_history_mixed_transactions",
        "fixture_version": "1.0", "seed": seed, "transactions": transactions,
        "updates_per_transaction": updates_per_transaction, "record_count": len(records),
        "page_size": artifact.page_size, "sqlite_version": sqlite3.sqlite_version,
        "source_database_sha256": sha256_bytes(artifact.data), "source_ground_truth_sha256": sha256_bytes(truth_bytes),
        "database_sha256": sha256_bytes(database), "wal_sha256": sha256_bytes(wal_bytes),
        "ground_truth_sha256": sha256_bytes(final_bytes), "wal_frames": len(captured.frames),
        "database_not_checkpointed_after_updates": True,
        "salt_policy": "synthetic canonical salts derived from seed and baseline WAL-mode database hash",
        "wal_checksum_byteorder": "little", "wal_checkpoint_sequence": 0, "transaction_log": log,
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, data in (("history.db", database), ("history.db-wal", wal_bytes),
                       ("ground_truth.json", final_bytes), ("baseline_ground_truth.json", truth_bytes)):
        with (output / name).open("xb") as stream:
            stream.write(data)
    for name, data in (("fixture.json", manifest), ("verification.json", verification)):
        with (output / name).open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--ground-truth", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--transactions", type=int, default=20)
    parser.add_argument("--updates-per-transaction", type=int, default=2)
    parser.add_argument("--seed", type=int, default=12345)
    args = parser.parse_args()
    try:
        result = create_fixture(args.input, args.ground_truth, args.output_dir, args.transactions,
                                args.seed, args.updates_per_transaction)
    except (OSError, ValueError, sqlite3.DatabaseError) as exc:
        parser.error(str(exc))
    print(f"Mixed fixture: {result['transactions']} transactions, {result['wal_frames']} WAL frames")


if __name__ == "__main__":
    main()
