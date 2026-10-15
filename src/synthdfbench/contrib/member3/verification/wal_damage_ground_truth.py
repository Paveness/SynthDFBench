"""Measure SQLite visibility of a damaged WAL using disposable copies only."""

import argparse
import json
import math
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history import from_chrome_time
from synthdfbench.contrib.member3.mutations.base import sha256_bytes
from synthdfbench.contrib.member3.mutations.wal_damage import read_damaged_pair
from synthdfbench.contrib.member3.test_scripts.verify_ground_truth import compare


def json_value(value):
    if isinstance(value, bytes):
        return {"storage_type": "blob", "hex": value.hex()}
    if isinstance(value, float) and not math.isfinite(value):
        return {"storage_type": "real", "value": repr(value)}
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return value


def read_semantics(path: Path) -> tuple[dict, list[str]]:
    urls, visits, notes = {}, {}, []
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchall()
                if integrity != [("ok",)]:
                    notes.append(f"integrity_check: {len(integrity)} issue(s), first: {integrity[0][0]}")
            except sqlite3.DatabaseError as exc:
                notes.append(f"integrity_check failed: {exc}")
            try:
                for visit_id, url_id in conn.execute("SELECT id, url FROM visits"):
                    visits.setdefault(url_id, []).append(visit_id)
            except sqlite3.DatabaseError as exc:
                notes.append(f"visits table partially unreadable: {exc}")
            try:
                for record_id, url, title, count, last_time in conn.execute(
                        "SELECT id, url, title, visit_count, last_visit_time FROM urls"):
                    timestamp = last_time
                    if isinstance(last_time, int):
                        try:
                            timestamp = from_chrome_time(last_time).strftime("%Y-%m-%dT%H:%M:%S")
                        except (OverflowError, ValueError):
                            notes.append(f"record {record_id}: Chrome timestamp outside supported datetime range")
                    urls[record_id] = {"url": url, "title": title, "visit_count": count,
                                       "timestamp": timestamp, "visit_ids": sorted(visits.get(record_id, []))}
            except sqlite3.DatabaseError as exc:
                notes.append(f"urls table partially unreadable: {exc}")
    except sqlite3.DatabaseError as exc:
        notes.append(f"cannot open database: {exc}")
    return urls, notes


def compare_bytes(database: bytes, wal: bytes, truth: dict) -> dict:
    with tempfile.TemporaryDirectory(prefix="synthdfbench_damaged_wal_") as directory:
        copied = Path(directory) / "history.db"
        copied.write_bytes(database)
        Path(str(copied) + "-wal").write_bytes(wal)
        urls, notes = read_semantics(copied)
    intact, modified, missing, extra = compare(truth, urls)
    return json_value({"intact": len(intact), "modified": modified, "missing": missing,
                       "extra": extra, "notes": notes})


def verify_pair(database_path: str | Path, ground_truth_path: str | Path) -> dict:
    source = Path(database_path).resolve(strict=True)
    truth_path = Path(ground_truth_path).resolve(strict=True)
    database, scan = read_damaged_pair(source)
    truth_bytes = truth_path.read_bytes()
    truth = json.loads(truth_bytes)
    result = compare_bytes(database, scan.artifact.data, truth)
    if (source.read_bytes() != database
            or Path(str(source) + "-wal").read_bytes() != scan.artifact.data
            or truth_path.read_bytes() != truth_bytes):
        raise ValueError("Evidence or ground truth changed during damaged-WAL verification.")
    return {
        **result, "wal_scan": scan.report(),
        "verification_method": "ordinary SQLite queries on a disposable damaged database/WAL copy",
        "source_files_preserved": True, "database_sha256": sha256_bytes(database),
        "wal_sha256": sha256_bytes(scan.artifact.data), "ground_truth_sha256": sha256_bytes(truth_bytes),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    parser.add_argument("ground_truth")
    parser.add_argument("--json", help="New report path")
    args = parser.parse_args()
    try:
        if args.json and Path(args.json).exists():
            raise FileExistsError("Verification report already exists.")
        result = verify_pair(args.database, args.ground_truth)
        if args.json:
            output = Path(args.json)
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
                stream.write("\n")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Intact {result['intact']}; modified {len(result['modified'])}; "
          f"missing {len(result['missing'])}; extra {len(result['extra'])}; notes {len(result['notes'])}")
    print(f"WAL scan: {result['wal_scan']['stop_reason']}; reader frame count {result['wal_scan']['reader_frame_count']}")
    raise SystemExit(1 if result["modified"] or result["missing"] or result["extra"] or result["notes"]
                     or result["wal_scan"]["stop_reason"] else 0)


if __name__ == "__main__":
    main()
