"""Read-only runtime diagnostics; no installation or artifact mutation."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import sqlite3
import sys


def runtime_status(*, require_dbstat: bool = False) -> dict:
    dependencies = {}
    for name in ("pydantic", "faker", "pytest"):
        try:
            dependencies[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            dependencies[name] = None
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE probe (id INTEGER)")
        try:
            connection.execute("SELECT pageno FROM dbstat LIMIT 1").fetchall()
            dbstat = True
        except sqlite3.OperationalError:
            dbstat = False
        integrity = connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        connection.close()
    issues = []
    if sys.version_info < (3, 11):
        issues.append("Python 3.11 or newer is required.")
    if not dependencies["faker"]:
        issues.append('Install the Chrome/WAL generator dependency: pip install -c constraints.txt -e ".[dev,member3]"')
    if not integrity:
        issues.append("SQLite integrity check failed.")
    if require_dbstat and not dbstat:
        issues.append("This Python SQLite build lacks DBSTAT. Use a Python runtime built with SQLITE_ENABLE_DBSTAT_VTAB for page-overwrite and WAL-damage tests.")
    deserialize = hasattr(sqlite3.Connection, "deserialize")
    if require_dbstat and not deserialize:
        issues.append("This Python SQLite build lacks Connection.deserialize, required for WAL payload page targeting.")
    return {
        "ready": not issues,
        "python_executable": sys.executable,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sqlite": sqlite3.sqlite_version,
        "sqlite_integrity_check": integrity,
        "sqlite_dbstat": dbstat,
        "sqlite_deserialize": deserialize,
        "dependencies": dependencies,
        "external_commands": {name: shutil.which(name) for name in ("mmls", "fls", "icat")},
        "issues": issues,
        "notes": [
            "Autopsy and Sleuth Kit are external examination tools; neither is needed for the framework smoke test.",
            "DBSTAT is required for positive partial-page overwrite and contributed WAL damage fixtures. Basic generation and truncation do not require it.",
            "A command absent from PATH may still be installed in a local tools folder.",
        ],
    }
