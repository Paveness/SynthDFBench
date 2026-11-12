"""Standalone stdlib-only worker for fixed active-row extraction tasks.

The runner archives this file and executes that archived copy with Python -I -B.
It is deliberately independent of case metadata, expected answers and evaluators.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

METHOD_ID = "python-sqlite3-active-urls-v1"
METHOD_NAME = "Python sqlite3 urls extractor"
METHOD_VERSION = "1.0.0"
PROTOCOL_VERSION = 1
HEADERS = ("id", "url", "title", "visit_count", "typed_count", "last_visit_time", "hidden")
QUERY = "SELECT id, url, title, visit_count, typed_count, last_visit_time, hidden FROM urls ORDER BY id"
VISITS_METHOD_ID = "python-sqlite3-active-visits-v1"
VISITS_METHOD_NAME = "Python sqlite3 visits extractor"
VISITS_HEADERS = ("id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration")
VISITS_QUERY = "SELECT id, url, visit_time, from_visit, transition, segment_id, visit_duration FROM visits ORDER BY id"
# The runner and dashboard select only these definitions; no SQL or table name
# comes from a case, a request, or a command-line value.
METHODS = {
    "urls": {"id": METHOD_ID, "name": METHOD_NAME, "version": METHOD_VERSION,
             "table": "urls", "headers": HEADERS, "query": QUERY, "filename": "urls.csv"},
    "visits": {"id": VISITS_METHOD_ID, "name": VISITS_METHOD_NAME, "version": METHOD_VERSION,
               "table": "visits", "headers": VISITS_HEADERS, "query": VISITS_QUERY, "filename": "visits.csv"},
}
READ_ONLY_CONTROLS = {
    "uri_mode": "ro",
    "immutable": True,
    "query_only": True,
    "trusted_schema": False,
    "extensions_enabled": False,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def runtime_info() -> dict:
    """Measure this interpreter and SQLite build without opening evidence."""
    connection = sqlite3.connect(":memory:")
    try:
        source_id = connection.execute("SELECT sqlite_source_id()").fetchone()[0]
    finally:
        connection.close()
    return {
        "python_version": platform.python_version(),
        "python_version_full": sys.version,
        "python_build": list(platform.python_build()),
        "python_implementation": platform.python_implementation(),
        "executable": sys.executable,
        "platform": platform.platform(),
        "sqlite_version": sqlite3.sqlite_version,
        "sqlite_source_id": source_id,
    }


def validate_row(row: object) -> list:
    """Accept only the SQLite scalar types that the declared CSV can preserve."""
    if not isinstance(row, (tuple, list)) or len(row) != len(HEADERS):
        raise ValueError("row must contain exactly seven scalar values")
    values = list(row)
    for value in values:
        if value is None or type(value) in (str, int):
            continue
        if type(value) is float and math.isfinite(value):
            continue
        raise ValueError(f"unsupported SQLite scalar for CSV: {type(value).__name__}")
    return values


def error_details(exc: Exception, stage: str) -> dict:
    return {
        "stage": stage,
        "type": type(exc).__name__,
        "message": str(exc),
        "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None),
        "sqlite_errorname": getattr(exc, "sqlite_errorname", None),
    }


def _save_result(path: Path, state: dict) -> None:
    # A killed process leaves either its last whole state or an unconsumed .tmp.
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(state, stream, sort_keys=True, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
        stream.flush()
    os.replace(temporary, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fixed read-only active-row worker")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--rows", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--method", choices=tuple(METHODS), default="urls")
    args = parser.parse_args(argv)
    method = METHODS[args.method]
    started = time.perf_counter()
    state = {
        "protocol_version": PROTOCOL_VERSION,
        "completed": False,
        "row_count": 0,
        "runtime": None,
        "controls": None,
        "started_at": utc_now(),
        "ended_at": None,
        "duration_seconds": None,
        "error": None,
    }
    connection = None
    stage = "runtime"
    try:
        state["runtime"] = runtime_info()
        _save_result(args.result, state)
        stage = "open"
        # as_uri quotes spaces, %, #, ? and non-ASCII filename characters.
        uri = args.database.resolve().as_uri() + "?mode=ro&immutable=1"
        connection = sqlite3.connect(uri, uri=True, timeout=0)
        stage = "read_only_controls"
        connection.execute("PRAGMA query_only=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        query_only = connection.execute("PRAGMA query_only").fetchone()
        trusted_schema = connection.execute("PRAGMA trusted_schema").fetchone()
        if query_only != (1,) or trusted_schema != (0,):
            raise RuntimeError("SQLite did not confirm the required read-only controls")
        # No extension-loading API is called. A connection's default is disabled.
        state["controls"] = dict(READ_ONLY_CONTROLS)
        _save_result(args.result, state)
        stage = "schema"
        tables = connection.execute("PRAGMA main.table_list").fetchall()
        matches = [row for row in tables if row[0] == "main" and row[1].casefold() == method["table"]]
        if len(matches) != 1 or matches[0][2] != "table":
            raise ValueError(f"{method['table']} must be an ordinary table; missing, view and virtual tables are unsupported")
        stage = "query"
        cursor = connection.execute(method["query"])
        with args.rows.open("x", encoding="utf-8", newline="\n") as journal:
            stage = "fetch"
            for row in cursor:
                stage = "serialization"
                values = validate_row(row)
                frame = json.dumps(values, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                stage = "journal"
                journal.write(frame + "\n")
                journal.flush()
                state["row_count"] += 1
                stage = "fetch"
        stage = "close"
        connection.close()
        connection = None
        state["completed"] = True  # Only cursor exhaustion confirms a genuine empty result.
    except Exception as exc:
        state["error"] = error_details(exc, stage)
        print(f"{stage}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    finally:
        if connection is not None:
            connection.close()
        state["ended_at"] = utc_now()
        state["duration_seconds"] = time.perf_counter() - started
        _save_result(args.result, state)
    return 0 if state["completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
