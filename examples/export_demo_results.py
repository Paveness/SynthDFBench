"""Simulate a perfect normalized tool export for the unmodified demo case only.

This reads the MUTATED SQLite database, never ground_truth.json.
It is an integration smoke test, not a forensic recovery tool.
"""

import argparse
import csv
import sqlite3
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_dir", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    database = (args.case_dir / "artifacts/mutated/history.sqlite").resolve()
    connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    try:
        cursor = connection.execute(
            "SELECT record_id, url, title, visit_count, visited_at FROM visits ORDER BY record_id"
        )
        with args.output.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow([column[0] for column in cursor.description])
            writer.writerows(cursor)
    finally:
        connection.close()


if __name__ == "__main__":
    main()

