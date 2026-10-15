"""Verify a database/WAL pair using ordinary SQLite on a disposable copy."""

import argparse
import json
import tempfile
from pathlib import Path

from synthdfbench.contrib.member3.mutations.base import sha256_bytes
from synthdfbench.contrib.member3.mutations.wal import read_wal_pair
from synthdfbench.contrib.member3.test_scripts.verify_ground_truth import compare, read_db


def verify_pair(database_path: str | Path, ground_truth_path: str | Path) -> dict:
    source = Path(database_path).resolve(strict=True)
    truth_path = Path(ground_truth_path).resolve(strict=True)
    pair = read_wal_pair(source)
    truth_bytes = truth_path.read_bytes()
    truth = json.loads(truth_bytes)
    # Opening WAL evidence directly can create SHM or checkpoint/delete WAL.
    # Only these disposable bytes are ever passed to the SQLite reader.
    with tempfile.TemporaryDirectory(prefix="synthdfbench_wal_verify_") as directory:
        copied = Path(directory) / "history.db"
        copied.write_bytes(pair.database)
        copied.with_name("history.db-wal").write_bytes(pair.wal.data)
        urls, notes = read_db(str(copied))
    intact, modified, missing, extra = compare(truth, urls)
    if (source.read_bytes() != pair.database
            or Path(str(source) + "-wal").read_bytes() != pair.wal.data
            or truth_path.read_bytes() != truth_bytes):
        raise ValueError("Evidence or ground truth changed during verification.")
    return {
        "intact": len(intact), "modified": modified, "missing": missing,
        "extra": extra, "notes": notes,
        "verification_method": "ordinary SQLite queries on a disposable database/WAL copy",
        "source_files_preserved": True,
        "database_sha256": sha256_bytes(pair.database),
        "wal_sha256": sha256_bytes(pair.wal.data),
        "ground_truth_sha256": sha256_bytes(truth_bytes),
        "wal_frames": len(pair.wal.frames),
        "wal_transactions": len(pair.wal.commit_frames),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", help="Offline database with an adjacent database-wal file")
    parser.add_argument("ground_truth")
    parser.add_argument("--json", help="New report path; existing files are never overwritten")
    args = parser.parse_args()
    try:
        if args.json and Path(args.json).exists():
            raise FileExistsError("Verification output already exists.")
        report = verify_pair(args.database, args.ground_truth)
        if args.json:
            output = Path(args.json)
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
                stream.write("\n")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Intact: {report['intact']}; modified: {len(report['modified'])}; "
          f"missing: {len(report['missing'])}; extra: {len(report['extra'])}")
    print(f"WAL: {report['wal_frames']} frames, {report['wal_transactions']} committed transactions")
    print(f"Integrity/reading notes: {len(report['notes'])}; source files preserved")
    raise SystemExit(1 if report["modified"] or report["missing"] or report["extra"] or report["notes"] else 0)


if __name__ == "__main__":
    main()
