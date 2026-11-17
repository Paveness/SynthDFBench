"""Isolated stdlib-only active-URL query on a disposable TSK-extracted copy.

Inputs are a database path and an output directory. This process never receives
case manifests, ground truth, expectations, mutation metadata, or an evaluator.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import platform
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HEADERS = ("id", "url", "title", "visit_count", "typed_count", "last_visit_time", "hidden")
QUERY = "SELECT id, url, title, visit_count, typed_count, last_visit_time, hidden FROM urls ORDER BY id"


def scalar_row(row):
    if len(row) != len(HEADERS):
        raise ValueError("expected exactly seven URL columns")
    for value in row:
        if value is None or type(value) in (int, str):
            continue
        if type(value) is float and math.isfinite(value):
            continue
        raise ValueError(f"unsupported CSV scalar: {type(value).__name__}")
    return list(row)


def now():
    return datetime.now(timezone.utc).isoformat()


def save(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
    os.replace(temporary, path)


def run(database: Path, output: Path):
    started = time.perf_counter()
    output.mkdir(parents=True, exist_ok=False)
    state = {"started_at": now(), "ended_at": None, "duration_seconds": None,
             "completed": False, "rows": 0, "error": None,
             "runtime": {"python": platform.python_version(), "python_full": sys.version,
                         "sqlite": sqlite3.sqlite_version, "executable": sys.executable},
             "query": QUERY,
             "controls": {"uri_mode": "ro", "immutable": False, "query_only": True,
                          "trusted_schema": False, "extension_loading": False,
                          "private_writable_directory": True}}
    connection = None
    stage = "open"
    save(output / "worker.json", state)
    try:
        # immutable=1 would ignore the WAL. The entire input pair is disposable;
        # SQLite may create SHM there while the authoritative extracted pair stays untouched.
        connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=0)
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        if connection.execute("PRAGMA query_only").fetchone() != (1,) or connection.execute("PRAGMA trusted_schema").fetchone() != (0,):
            raise RuntimeError("SQLite did not confirm read-only query controls")
        state["runtime"]["sqlite_source_id"] = connection.execute("SELECT sqlite_source_id()").fetchone()[0]
        stage = "schema"
        tables = connection.execute("PRAGMA main.table_list").fetchall()
        if len([row for row in tables if row[0] == "main" and row[1] == "urls" and row[2] == "table"]) != 1:
            raise ValueError("urls must be an ordinary main-database table")
        stage = "query"
        cursor = connection.execute(QUERY)
        with (output / "urls.csv").open("x", encoding="utf-8", newline="") as csv_file, (output / "rows.jsonl").open("x", encoding="utf-8", newline="\n") as journal:
            writer = csv.writer(csv_file)
            writer.writerow(HEADERS)
            csv_file.flush()
            while True:
                stage = "fetch"
                row = cursor.fetchone()
                if row is None:
                    break
                stage = "serialization"
                values = scalar_row(row)
                frame = json.dumps(values, ensure_ascii=False, allow_nan=False)
                writer.writerow(values)
                journal.write(frame + "\n")
                csv_file.flush()
                journal.flush()
                state["rows"] += 1
                save(output / "worker.json", state)
        stage = "close"
        connection.close()
        connection = None
        state["completed"] = True
    except Exception as exc:
        state["error"] = {"stage": stage, "type": type(exc).__name__, "message": str(exc),
                          "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None),
                          "sqlite_errorname": getattr(exc, "sqlite_errorname", None)}
        print(f"{stage}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    finally:
        if connection is not None:
            connection.close()
        state["ended_at"] = now()
        state["duration_seconds"] = time.perf_counter() - started
        save(output / "worker.json", state)
    return 0 if state["completed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    return run(args.database, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
