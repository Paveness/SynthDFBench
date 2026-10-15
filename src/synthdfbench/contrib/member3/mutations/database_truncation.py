"""Remove complete pages from the end of a COPY of a SQLite database.

Scenario: a truncated artifact copy or incomplete acquisition.
Severity: fraction of all pages except page 1, rounded DOWN.
The remaining bytes are preserved exactly, including the original header.
"""

import argparse
import json
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from .base import read_standalone_database, sha256_bytes, validate_severity


OPERATOR = "sqlite_database_truncation"
OPERATOR_VERSION = "1.0"


def mutate(
    input_path: str | Path,
    output_path: str | Path,
    severity: str | float | Decimal,
    seed: int = 12345,
) -> dict:
    """Write corrupted.db and sibling mutation.json; return the report.

    Seed is recorded for the common mutation interface. This operator uses
    no randomness. Existing output files are never replaced.
    """
    level = validate_severity(severity)
    source = Path(input_path).resolve(strict=True)
    output = Path(output_path).resolve()
    report_path = output.with_name("mutation.json")

    if source == output or source == report_path or output == report_path:
        raise ValueError("Input database, output database, and mutation log must be separate files.")
    for target in (output, report_path):
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite {target}. Use a new case folder.")

    artifact = read_standalone_database(source)
    eligible_pages = artifact.page_count - 1
    pages_removed = int((level * eligible_pages).to_integral_value(rounding=ROUND_FLOOR))
    pages_remaining = artifact.page_count - pages_removed
    new_size = pages_remaining * artifact.page_size
    mutated_data = artifact.data[:new_size]
    removed_data = artifact.data[new_size:]

    changes = []
    if pages_removed:
        changes.append({
            "target": "main_database",
            "operation": "truncate",
            "byte_offset": new_size,
            "byte_end_exclusive": len(artifact.data),
            "bytes_removed": len(removed_data),
            "first_page_removed": pages_remaining + 1,
            "last_page_removed": artifact.page_count,
            "removed_sha256": sha256_bytes(removed_data),
        })

    report = {
        "schema_version": "1.0",
        "mutation": OPERATOR,
        "operator_version": OPERATOR_VERSION,
        "scenario": "truncated_artifact_copy_or_incomplete_acquisition",
        "severity": float(level),
        "severity_definition": "fraction of non-header pages removed from the tail; rounded down",
        "effective_severity": pages_removed / eligible_pages if eligible_pages else 0.0,
        "seed": seed,
        "seed_used": False,
        "page_size": artifact.page_size,
        "eligible_pages": eligible_pages,
        "original_page_count": artifact.page_count,
        "mutated_page_count": pages_remaining,
        "pages_removed": pages_removed,
        "original_size": len(artifact.data),
        "mutated_size": len(mutated_data),
        "bytes_removed": len(removed_data),
        "original_sha256": sha256_bytes(artifact.data),
        "mutated_sha256": sha256_bytes(mutated_data),
        "changes": changes,
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also prevents overwrites if another process creates
    # a target after the preflight checks.
    with output.open("xb") as stream:
        stream.write(mutated_data)
    with report_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Clean standalone SQLite database")
    parser.add_argument("--output", required=True, help="New corrupted database path")
    parser.add_argument("--severity", required=True, help="Fraction between 0 and 1")
    parser.add_argument("--seed", type=int, default=12345, help="Logged for reproducibility; no randomness here")
    args = parser.parse_args()
    try:
        report = mutate(args.input, args.output, args.severity, args.seed)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    output = Path(args.output).resolve()
    print(f"Database written: {output}")
    print(f"Mutation log:     {output.with_name('mutation.json')}")
    print(f"Pages removed:    {report['pages_removed']} / {report['eligible_pages']} eligible")
    print(f"Bytes removed:    {report['bytes_removed']}")
    print(f"Effective severity: {report['effective_severity']:.2%}")
    print(f"SHA-256:          {report['mutated_sha256']}")


if __name__ == "__main__":
    main()
