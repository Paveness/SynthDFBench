"""Shared helpers for Member 2's deterministic SQLite artifact generators.

These generators avoid optional dependencies and wall-clock time: every value is
drawn from the stage RNG (``ctx.rng()``) and offsets from a fixed UTC anchor, so
one seed always produces identical database bytes and identical ground truth.
Times are generated at whole-second precision so that every on-disk encoding
(Chrome microseconds, Unix milliseconds) converts to the ISO truth value exactly.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Sequence

from ..errors import SynthDFBenchError

ANCHOR = datetime(2026, 1, 1, tzinfo=timezone.utc)
CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ISO_FORMAT = "%Y-%m-%dT%H:%M:%S"


def chrome_us(moment: datetime) -> int:
    """Microseconds since 1601-01-01 UTC (Chrome/WebKit time)."""
    return (moment - CHROME_EPOCH) // timedelta(microseconds=1)


def unix_ms(moment: datetime) -> int:
    """Milliseconds since 1970-01-01 UTC (Android provider time)."""
    return (moment - UNIX_EPOCH) // timedelta(milliseconds=1)


def iso(moment: datetime | None) -> str | None:
    """Implicit-UTC ISO text used by existing ground truth (no offset suffix)."""
    return None if moment is None else moment.astimezone(timezone.utc).strftime(ISO_FORMAT)


def write_database(
    path: Path, *, page_size: int, ddl: Sequence[str],
    rows: Iterable[tuple[str, Sequence[tuple]]],
) -> None:
    """Create a standalone rollback-journal database in one transaction."""
    if path.exists():
        raise FileExistsError(f"Refusing to overwrite {path}")
    with closing(sqlite3.connect(path)) as con:
        con.execute(f"PRAGMA page_size={int(page_size)}")
        con.execute("PRAGMA journal_mode=DELETE")
        with con:
            for statement in ddl:
                con.execute(statement)
            for sql, values in rows:
                con.executemany(sql, values)
    for suffix in ("-wal", "-shm", "-journal"):
        if path.with_name(path.name + suffix).exists():
            raise SynthDFBenchError(f"unexpected SQLite sidecar left beside {path.name}")


def read_only(path: Path) -> sqlite3.Connection:
    """Open an immutable read-only view, independent of the writing connection."""
    return sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1", uri=True)


def check_integrity(con: sqlite3.Connection, label: str) -> None:
    if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise SynthDFBenchError(f"{label} SQLite integrity_check failed")


def check_columns(con: sqlite3.Connection, table: str, expected: Sequence[str], label: str) -> None:
    actual = [row[1] for row in con.execute(f"PRAGMA table_info({table})")]
    if actual != list(expected):
        raise SynthDFBenchError(f"{label} {table} columns differ from the declared schema: {actual}")
