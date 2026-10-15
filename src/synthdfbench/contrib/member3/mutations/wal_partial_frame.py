"""Cut bytes from the last WAL frame while deliberately leaving it incomplete."""

import argparse
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from .base import sha256_bytes, validate_severity
from .wal import read_wal_pair
from .wal_damage import scan_wal, write_case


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
    frame_size = 24 + pair.wal.page_size
    eligible_bytes = frame_size - 1 if pair.wal.frames else 0
    removed = int((level * eligible_bytes).to_integral_value(rounding=ROUND_FLOOR))
    cut = len(pair.wal.data) - removed
    changed = pair.wal.data[:cut]
    scan = scan_wal(changed, pair.wal.page_size)
    report = {
        "schema_version": "1.0", "mutation": "sqlite_wal_partial_final_frame", "operator_version": "1.0",
        "scenario": "incomplete_acquisition_of_final_WAL_frame",
        "severity": float(level),
        "severity_definition": "fraction of final-frame bytes removable while leaving at least one byte; rounded down",
        "effective_severity": removed / eligible_bytes if eligible_bytes else 0.0,
        "seed": seed, "seed_used": False, "checksum_policy": "preserve",
        "page_size": pair.wal.page_size, "frame_size": frame_size,
        "original_frames": len(pair.wal.frames), "eligible_bytes": eligible_bytes,
        "bytes_removed": removed, "last_frame_bytes_remaining": frame_size - removed if pair.wal.frames else 0,
        "database_unchanged": True, "database_sha256": sha256_bytes(pair.database),
        "original_wal_size": len(pair.wal.data), "mutated_wal_size": len(changed),
        "original_wal_sha256": sha256_bytes(pair.wal.data), "mutated_wal_sha256": sha256_bytes(changed),
        "wal_scan": scan.report(),
        "changes": [{"target": "wal", "operation": "truncate", "byte_offset": cut,
                     "byte_end_exclusive": len(pair.wal.data), "bytes_removed": removed,
                     "frame_number": len(pair.wal.frames), "removed_sha256": sha256_bytes(pair.wal.data[cut:])}]
                   if removed else [],
    }
    write_case(output, pair.database, changed, report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--severity", required=True)
    parser.add_argument("--seed", type=int, default=12345)
    args = parser.parse_args()
    try:
        report = mutate(args.input, args.output_dir, args.severity, args.seed)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Removed {report['bytes_removed']} bytes; retained final-frame bytes: {report['last_frame_bytes_remaining']}")


if __name__ == "__main__":
    main()
