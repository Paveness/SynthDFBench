"""Remove complete latest committed transactions from a COPY of a SQLite WAL.

The main database is copied unchanged. Severity is the fraction of WAL
transactions removed from the tail, rounded down; the 32-byte header is kept.
This scenario requires a pre-verified, uncheckpointed database/WAL fixture.
"""

import argparse
import json
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from .base import sha256_bytes, validate_severity
from .wal import parse_wal, read_wal_pair


def mutate(input_path: str | Path, output_dir: str | Path,
           severity: str | float | Decimal, seed: int = 12345) -> dict:
    level = validate_severity(severity)
    if type(seed) is not int:
        raise ValueError("Seed must be an integer.")
    source = Path(input_path).resolve(strict=True)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing case folder.")
    pair = read_wal_pair(source)
    commits = pair.wal.commit_frames
    removed = int((level * len(commits)).to_integral_value(rounding=ROUND_FLOOR))
    remaining = len(commits) - removed
    kept_frames = commits[remaining - 1] if remaining else 0
    cut = 32 + kept_frames * (24 + pair.wal.page_size)
    mutated_wal = pair.wal.data[:cut]
    parse_wal(mutated_wal, pair.wal.page_size)
    removed_frames = pair.wal.frames[kept_frames:]
    report = {
        "schema_version": "1.0",
        "mutation": "sqlite_wal_tail_truncation",
        "operator_version": "1.0",
        "scenario": "incomplete_acquisition_of_latest_uncheckpointed_WAL_transactions",
        "severity": float(level),
        "severity_definition": "fraction of complete committed WAL transactions removed from tail; rounded down",
        "effective_severity": removed / len(commits) if commits else 0.0,
        "seed": seed, "seed_used": False,
        "page_size": pair.wal.page_size,
        "checksum_byteorder": pair.wal.checksum_byteorder,
        "original_transactions": len(commits), "mutated_transactions": remaining,
        "transactions_removed": removed,
        "original_frames": len(pair.wal.frames), "mutated_frames": kept_frames,
        "frames_removed": len(removed_frames),
        "original_wal_size": len(pair.wal.data), "mutated_wal_size": len(mutated_wal),
        "wal_bytes_removed": len(pair.wal.data) - cut,
        "database_size": len(pair.database),
        "database_sha256": sha256_bytes(pair.database),
        "database_unchanged": True,
        "original_wal_sha256": sha256_bytes(pair.wal.data),
        "mutated_wal_sha256": sha256_bytes(mutated_wal),
        "original_commit_frames": list(commits),
        "changes": [{
            "target": "wal", "operation": "truncate",
            "byte_offset": cut, "byte_end_exclusive": len(pair.wal.data),
            "bytes_removed": len(pair.wal.data) - cut,
            "removed_sha256": sha256_bytes(pair.wal.data[cut:]),
            "first_frame_removed": kept_frames + 1,
            "last_frame_removed": len(pair.wal.frames),
            "first_transaction_removed": remaining + 1,
            "last_transaction_removed": len(commits),
        }] if removed else [],
        "removed_frames": [{
            "frame_number": frame.number, "page_number": frame.page_number,
            "commit_page_count": frame.commit_page_count,
            "byte_offset": frame.byte_offset, "byte_end_exclusive": frame.byte_end_exclusive,
            "frame_sha256": sha256_bytes(pair.wal.data[frame.byte_offset:frame.byte_end_exclusive]),
        } for frame in removed_frames],
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, data in (("corrupted.db", pair.database), ("corrupted.db-wal", mutated_wal)):
        with (output / name).open("xb") as stream:
            stream.write(data)
    with (output / "mutation.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Offline main database; requires adjacent database-wal")
    parser.add_argument("--output-dir", required=True, help="New case folder")
    parser.add_argument("--severity", required=True)
    parser.add_argument("--seed", type=int, default=12345, help="Logged only; tail truncation is deterministic")
    args = parser.parse_args()
    try:
        report = mutate(args.input, args.output_dir, args.severity, args.seed)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Transactions removed: {report['transactions_removed']} / {report['original_transactions']}")
    print(f"Frames removed: {report['frames_removed']}; WAL bytes removed: {report['wal_bytes_removed']}")
    print(f"Main database unchanged; effective severity: {report['effective_severity']:.2%}")


if __name__ == "__main__":
    main()
