"""Overwrite one seeded 64-byte window on selected browser-history data pages.

Severity is the fraction of eligible urls/visits table-leaf pages, rounded down.
Each window starts at a live cell and stays within the page's cell content area.
It may span neighboring cells/freeblocks; this is physical corruption, not SQL
record editing. Database/page headers and cell-pointer arrays are preserved.
"""

import argparse
import json
import random
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from .base import SQLiteArtifact, read_standalone_database, sha256_bytes, validate_severity


OPERATOR = "sqlite_partial_page_overwrite"
OPERATOR_VERSION = "1.0"
TARGET_TABLES = ("urls", "visits")
OVERWRITE_LENGTH = 64
OVERWRITE_PATTERN = b"\x00" * OVERWRITE_LENGTH


@dataclass(frozen=True)
class EligiblePage:
    table: str
    number: int
    cell_offsets: tuple[int, ...]


def discover_eligible_pages(artifact: SQLiteArtifact) -> list[EligiblePage]:
    """Use DBSTAT on an in-memory snapshot to establish table/page ownership.

    The source is never opened by SQLite, avoiding journal writes and preserving
    exactly the bytes used for both discovery and mutation. DBSTAT is a required
    SQLite build feature; there is no fallback to guessing page ownership.
    """
    usable_size = artifact.page_size - artifact.data[20]
    if usable_size < 480:
        raise ValueError("SQLite usable page size is less than 480 bytes.")
    pages = []
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.deserialize(artifact.data)
            conn.execute("PRAGMA trusted_schema=OFF")
            integrity = conn.execute("PRAGMA integrity_check").fetchall()
            if integrity != [("ok",)]:
                raise ValueError(f"Input database is not clean: {integrity[0][0]}")
            tables = {
                name for name, in conn.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' "
                    "AND rootpage > 0 AND name IN ('urls', 'visits')"
                )
            }
            if not tables:
                raise ValueError("Input must contain a urls or visits rowid table.")
            for schema, name, kind, columns, without_rowid, strict in conn.execute("PRAGMA table_list"):
                if schema == "main" and name in tables and without_rowid:
                    raise ValueError("WITHOUT ROWID target tables are not supported by this operator.")
            try:
                conn.execute("CREATE VIRTUAL TABLE temp.mutation_pages USING dbstat(main)")
            except sqlite3.OperationalError as exc:
                raise ValueError("SQLite must be built with SQLITE_ENABLE_DBSTAT_VTAB.") from exc
            conn.execute("PRAGMA query_only=ON")
            rows = conn.execute(
                "SELECT name, pageno FROM temp.mutation_pages "
                "WHERE name IN ('urls', 'visits') AND pagetype='leaf' "
                "AND ncell > 0 AND pageno > 1 ORDER BY pageno"
            ).fetchall()
            for table, number in rows:
                if not 1 < number <= artifact.page_count:
                    raise ValueError("DBSTAT returned an out-of-range page number.")
                start = (number - 1) * artifact.page_size
                page = artifact.data[start:start + artifact.page_size]
                if page[0] != 0x0D:
                    raise ValueError("Expected a rowid table-leaf page (0x0d).")
                cell_count = int.from_bytes(page[3:5], "big")
                pointer_end = 8 + 2 * cell_count
                content_start = int.from_bytes(page[5:7], "big") or 65536
                if not pointer_end <= content_start <= usable_size:
                    raise ValueError("Invalid cell content area in target page.")
                offsets = [int.from_bytes(page[i:i + 2], "big")
                           for i in range(8, pointer_end, 2)]
                if any(not content_start <= offset < usable_size for offset in offsets):
                    raise ValueError("Invalid cell pointer in target page.")
                candidates = tuple(sorted(
                    offset for offset in offsets
                    if offset + OVERWRITE_LENGTH <= usable_size
                    and page[offset:offset + OVERWRITE_LENGTH] != OVERWRITE_PATTERN
                ))
                if candidates:
                    pages.append(EligiblePage(table, number, candidates))
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Unable to inspect a clean SQLite database: {exc}") from exc
    return pages


def mutate(
    input_path: str | Path,
    output_path: str | Path,
    severity: str | float | Decimal,
    seed: int = 12345,
) -> dict:
    """Write a new database and sibling mutation.json without replacing files."""
    level = validate_severity(severity)
    if type(seed) is not int:
        raise ValueError("Seed must be an integer.")
    source = Path(input_path).resolve(strict=True)
    output = Path(output_path).resolve()
    report_path = output.with_name("mutation.json")
    if source == output or source == report_path or output == report_path:
        raise ValueError("Input database, output database, and mutation log must be separate files.")
    for target in (output, report_path):
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite {target}. Use a new case folder.")

    artifact = read_standalone_database(source)
    population = discover_eligible_pages(artifact)
    selected_count = int((level * len(population)).to_integral_value(rounding=ROUND_FLOOR))
    rng = random.Random(seed)
    selected = sorted(rng.sample(population, selected_count), key=lambda page: page.number)
    mutated_data = bytearray(artifact.data)
    changes = []
    for page in selected:
        page_start = (page.number - 1) * artifact.page_size
        cell_offset = rng.choice(page.cell_offsets)
        byte_offset = page_start + cell_offset
        byte_end = byte_offset + OVERWRITE_LENGTH
        before = artifact.data[byte_offset:byte_end]
        mutated_data[byte_offset:byte_end] = OVERWRITE_PATTERN
        changes.append({
            "target": "main_database",
            "operation": "overwrite",
            "table": page.table,
            "page_number": page.number,
            "page_type": "table_leaf",
            "page_byte_offset": cell_offset,
            "byte_offset": byte_offset,
            "byte_end_exclusive": byte_end,
            "bytes_overwritten": OVERWRITE_LENGTH,
            "bytes_changed": sum(a != b for a, b in zip(before, OVERWRITE_PATTERN)),
            "before_sha256": sha256_bytes(before),
            "after_sha256": sha256_bytes(OVERWRITE_PATTERN),
            "page_before_sha256": sha256_bytes(artifact.data[page_start:page_start + artifact.page_size]),
            "page_after_sha256": sha256_bytes(mutated_data[page_start:page_start + artifact.page_size]),
        })
    report = {
        "schema_version": "1.0",
        "mutation": OPERATOR,
        "operator_version": OPERATOR_VERSION,
        "scenario": "localized_overwrite_of_browser_history_artifact_copy",
        "severity": float(level),
        "severity_definition": "fraction of eligible urls/visits table-leaf pages overwritten; rounded down",
        "effective_severity": selected_count / len(population) if population else 0.0,
        "seed": seed,
        "seed_used": bool(selected_count),
        "random_algorithm": "Python random.Random (MT19937); sample pages then choose cell starts",
        "page_discovery": "SQLite DBSTAT on the exact input-byte snapshot",
        "target_tables": list(TARGET_TABLES),
        "window_definition": "64 zero bytes starting at a live cell; may span neighboring cells/freeblocks",
        "overwrite_length": OVERWRITE_LENGTH,
        "overwrite_pattern_hex": "00",
        "page_size": artifact.page_size,
        "reserved_bytes_per_page": artifact.data[20],
        "eligible_pages": len(population),
        "eligible_pages_by_table": {
            table: sum(page.table == table for page in population) for table in TARGET_TABLES
        },
        "eligible_population": [
            {"table": page.table, "page_number": page.number,
             "candidate_cell_starts": len(page.cell_offsets)} for page in population
        ],
        "original_page_count": artifact.page_count,
        "mutated_page_count": artifact.page_count,
        "pages_overwritten": selected_count,
        "original_size": len(artifact.data),
        "mutated_size": len(mutated_data),
        "bytes_overwritten": selected_count * OVERWRITE_LENGTH,
        "bytes_changed": sum(change["bytes_changed"] for change in changes),
        "original_sha256": sha256_bytes(artifact.data),
        "mutated_sha256": sha256_bytes(mutated_data),
        "changes": changes,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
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
    parser.add_argument("--severity", required=True, help="Eligible-page fraction between 0 and 1")
    parser.add_argument("--seed", type=int, default=12345, help="Seed for page and cell selection")
    args = parser.parse_args()
    try:
        report = mutate(args.input, args.output, args.severity, args.seed)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    output = Path(args.output).resolve()
    print(f"Database written: {output}")
    print(f"Mutation log:     {output.with_name('mutation.json')}")
    print(f"Pages overwritten: {report['pages_overwritten']} / {report['eligible_pages']} eligible")
    print(f"Bytes overwritten: {report['bytes_overwritten']} ({report['bytes_changed']} changed)")
    print(f"Effective severity: {report['effective_severity']:.2%}")
    print(f"SHA-256:          {report['mutated_sha256']}")


if __name__ == "__main__":
    main()
