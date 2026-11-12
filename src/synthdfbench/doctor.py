"""Read-only runtime diagnostics; no installation or evidence modification."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import sqlite3
import sys
from pathlib import Path


def runtime_status(*, require_dbstat: bool = False) -> dict:
    dependencies = {}
    for name in ("pydantic", "faker", "pytest"):
        try:
            dependencies[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            dependencies[name] = None
    errors = {}
    dbstat = deserialize = integrity = False
    deserialize_available = hasattr(sqlite3.Connection, "deserialize")
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE probe (id INTEGER)")
        connection.execute("INSERT INTO probe VALUES (42)")
        connection.commit()
        integrity = connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        try:
            connection.execute("CREATE VIRTUAL TABLE temp.runtime_dbstat USING dbstat(main)")
            dbstat = connection.execute(
                "SELECT count(*) FROM runtime_dbstat WHERE name='probe'"
            ).fetchone()[0] > 0
        except sqlite3.Error as error:
            errors["dbstat"] = str(error)
        target = sqlite3.connect(":memory:")
        try:
            target.deserialize(connection.serialize())
            deserialize = target.execute("SELECT id FROM probe").fetchall() == [(42,)]
            if not deserialize:
                errors["deserialize"] = "The round-trip query did not return the known probe row."
        except (sqlite3.Error, AttributeError) as error:
            errors["deserialize"] = str(error)
        finally:
            target.close()
    finally:
        connection.close()
    issues = []
    if sys.version_info < (3, 11):
        issues.append("Python 3.11 or newer is required.")
    for dependency in ("pydantic", "faker"):
        if not dependencies[dependency]:
            issues.append(f"Missing {dependency}; install the project with its member3 extra.")
    if not integrity:
        issues.append("SQLite integrity check failed.")
    if require_dbstat and not dbstat:
        issues.append("This SQLite build lacks working DBSTAT; use the documented full-feature Python runtime.")
    if require_dbstat and not deserialize:
        issues.append("SQLite serialize/deserialize round-trip failed; page-targeting mutations require this capability.")
    return {
        "ready": not issues,
        "python_executable": sys.executable,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "framework_source": str(Path(__file__).resolve().parent / "__init__.py"),
        "sqlite": sqlite3.sqlite_version,
        "sqlite_integrity_check": integrity,
        "sqlite_dbstat": dbstat,
        "sqlite_deserialize_available": deserialize_available,
        "sqlite_deserialize": deserialize,
        "sqlite_capability_errors": errors,
        "dependencies": dependencies,
        "external_commands": {name: shutil.which(name) for name in ("mmls", "fsstat", "fls", "icat")},
        "issues": issues,
        "notes": [
            "DBSTAT and deserialize are exercised in memory; no saved case is opened or changed.",
            "Positive page overwrite and contributed WAL damage fixtures require both capabilities.",
            "Basic standalone generation, truncation and saved-case inspection do not require DBSTAT.",
            "An external command absent from PATH may still be installed in a local tools folder.",
        ],
    }
