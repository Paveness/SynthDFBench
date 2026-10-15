"""Seeded 64-byte overwrites on browser-history table-leaf WAL frame payloads.

preserve: checksum bytes unchanged; SQLite stops at the first invalid frame.
recompute: cumulative frame checksums updated; altered page data is accepted as
WAL data but can violate SQLite record/b-tree integrity.
"""

import argparse
import random
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from .base import sha256_bytes, validate_severity
from .partial_page_overwrite import OVERWRITE_LENGTH
from .wal import parse_wal, read_wal_pair
from .wal_damage import discover_frame_targets, recompute_frame_checksums, scan_wal, write_case


def mutate(input_path: str | Path, output_dir: str | Path,
           severity: str | float | Decimal, seed: int = 12345,
           checksum_policy: str = "preserve") -> dict:
    level = validate_severity(severity)
    if type(seed) is not int or checksum_policy not in ("preserve", "recompute"):
        raise ValueError("Expected an integer seed and preserve/recompute checksum policy.")
    source = Path(input_path).resolve(strict=True)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing case folder.")
    pair = read_wal_pair(source)
    targets = discover_frame_targets(pair)
    count = int((level * len(targets)).to_integral_value(rounding=ROUND_FLOOR))
    rng = random.Random(seed)
    selected = sorted(rng.sample(targets, count), key=lambda target: target.number)
    changed = bytearray(pair.wal.data)
    changes = []
    for target in selected:
        frame = pair.wal.frames[target.number - 1]
        relative = rng.choice(target.cell_offsets)
        offset = frame.byte_offset + 24 + relative
        before = pair.wal.data[offset:offset + OVERWRITE_LENGTH]
        after = b"\x00" * OVERWRITE_LENGTH
        changed[offset:offset + OVERWRITE_LENGTH] = after
        changes.append({
            "target": "wal", "operation": "overwrite_payload", "table": target.table,
            "frame_number": target.number, "page_number": target.page_number,
            "page_byte_offset": relative, "byte_offset": offset,
            "byte_end_exclusive": offset + OVERWRITE_LENGTH, "bytes_overwritten": OVERWRITE_LENGTH,
            "bytes_changed": sum(a != b for a, b in zip(before, after)),
            "before_sha256": sha256_bytes(before), "after_sha256": sha256_bytes(after),
        })
    checksum_changes = []
    if selected and checksum_policy == "recompute":
        for frame, offset, before, after in recompute_frame_checksums(changed, pair.wal, selected[0].number):
            checksum_changes.append({
                "target": "wal", "operation": "recompute_checksum", "frame_number": frame,
                "byte_offset": offset, "byte_end_exclusive": offset + 8,
                "bytes_overwritten": 8, "bytes_changed": sum(a != b for a, b in zip(before, after)),
                "before_sha256": sha256_bytes(before), "after_sha256": sha256_bytes(after),
                "after_hex": after.hex(),
            })
        parse_wal(bytes(changed), pair.wal.page_size)
    scan = scan_wal(bytes(changed), pair.wal.page_size)
    report = {
        "schema_version": "1.0", "mutation": "sqlite_wal_frame_payload_overwrite", "operator_version": "1.0",
        "scenario": "localized_WAL_payload_corruption" if checksum_policy == "preserve" else "controlled_checksum_valid_WAL_payload_corruption",
        "severity": float(level), "severity_definition": "fraction of eligible table-leaf WAL frames overwritten; rounded down",
        "effective_severity": count / len(targets) if targets else 0.0,
        "seed": seed, "seed_used": bool(selected), "checksum_policy": checksum_policy,
        "page_discovery": "table ownership at each committed snapshot; cell starts in each frame image",
        "window_definition": "64 zero bytes starting at a live cell; can span neighboring cells/freeblocks",
        "overwrite_length": OVERWRITE_LENGTH, "overwrite_pattern_hex": "00",
        "page_size": pair.wal.page_size, "eligible_frames": len(targets), "frames_overwritten": count,
        "eligible_population": [{"frame_number": item.number, "table": item.table, "page_number": item.page_number}
                                for item in targets],
        "checksum_fields_changed": len(checksum_changes),
        "payload_bytes_overwritten": count * OVERWRITE_LENGTH,
        "checksum_bytes_overwritten": len(checksum_changes) * 8,
        "bytes_changed": sum(change["bytes_changed"] for change in changes + checksum_changes),
        "database_unchanged": True, "database_sha256": sha256_bytes(pair.database),
        "original_wal_size": len(pair.wal.data), "mutated_wal_size": len(changed),
        "original_wal_sha256": sha256_bytes(pair.wal.data), "mutated_wal_sha256": sha256_bytes(changed),
        "wal_scan": scan.report(), "changes": sorted(changes + checksum_changes, key=lambda change: change["byte_offset"]),
    }
    write_case(output, pair.database, bytes(changed), report)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--severity", required=True)
    parser.add_argument("--seed", type=int, default=12345)
    parser.add_argument("--checksum-policy", choices=("preserve", "recompute"), default="preserve")
    args = parser.parse_args()
    try:
        report = mutate(args.input, args.output_dir, args.severity, args.seed, args.checksum_policy)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Overwritten frames: {report['frames_overwritten']} / {report['eligible_frames']}; policy: {args.checksum_policy}")
    print(f"Reader-visible committed transactions: {report['wal_scan']['valid_committed_transactions']}")


if __name__ == "__main__":
    main()
