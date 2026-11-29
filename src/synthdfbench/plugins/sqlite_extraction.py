"""A small, reviewable active-row extraction task, independent of tool output."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from ..adapters.csv_adapter import CSVAdapterOptions
from ..errors import SynthDFBenchError
from ..models import ArtifactSet, EmptyOptions, GroundTruth, Record
from .base import Generator, GenerationResult, Evaluator
from .result_evaluators import GenericCSVEvaluator

TASK_ID = "SQLITE-ACTIVE-ROWS-001"
PROFILE = "sqlite-active-rows-v1"
GENERATOR = "sqlite-extraction-fixture"
EVALUATOR = "sqlite-extraction-csv"
TABLE = "extraction_records"
COLUMNS = ("record_id", "url", "title", "visit_count", "visited_at")
# Literal expected answers exist before SQLite creation. Never derive truth from
# the tested tool's export, or change it to make an export pass.
ROWS = (
    ("0001", "https://example.test/ordinary", "Ordinary title", 1, "2026-01-01T00:00:00Z"),
    ("0002", "https://example.test/comma", "News, weather and travel", 2, "2026-01-02T03:04:05Z"),
    ("0003", "https://example.test/quotes", 'He said "hello"', 3, "2026-01-03T12:30:00Z"),
    ("0004", "https://example.test/accent", "Café déjà vu", 4, "2026-01-04T23:59:59Z"),
    ("0005", "https://example.test/unicode", "中文 日本語", 5, "2026-01-05T08:00:00Z"),
    ("0006", "https://example.test/empty", "", 0, "2026-01-06T00:00:01Z"),
    ("0007", "https://example.test/spaces", "  Keep these spaces  ", 7, "2026-01-07T09:10:11Z"),
    ("0008", "https://example.test/repeated", "First visit", 1, "2026-01-08T10:00:00Z"),
    ("0009", "https://example.test/repeated", "Later visit", 2, "2026-01-09T10:00:00Z"),
    ("0010", "https://example.test/search?q=a%2Bb&lang=en", "Query & encoding", 10, "2026-01-10T00:00:00Z"),
    ("0011", "https://example.test/large-count", "Large integer", 2147483647, "2026-01-11T00:00:00Z"),
    ("0012", "https://example.test/mixed", 'Résumé, "quoted" 中文', 12, "2026-01-12T00:00:00Z"),
)


def expected_records():
    return [Record(record_id=row[0], fields=dict(zip(COLUMNS[1:], row[1:]))) for row in ROWS]


def test_description():
    return {"task_id": TASK_ID, "title": "Extract all active SQLite rows",
            "table": TABLE, "record_count": len(ROWS), "columns": list(COLUMNS),
            "evaluator": EVALUATOR,
            "purpose": "Export all 12 current rows and preserve every listed value. Row order does not matter.",
            "scope": "SQLite table viewer and UTF-8 CSV export; no deletion, corruption, browser interpretation, SQL NULL, BLOB or timestamp conversion.",
            "pass_rule": "12 correct unique records; no missing, extra, duplicate or changed records.",
            "expected_metrics": {"true_positives": 12, "false_positives": 0, "false_negatives": 0,
                                 "precision": 1.0, "recall": 1.0, "f1": 1.0}}


def _verify_database(path: Path) -> None:
    """Read-only independent readback against the predeclared literal task data."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
        if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SynthDFBenchError("extraction fixture failed SQLite integrity_check")
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        if names != [TABLE]:
            raise SynthDFBenchError("extraction fixture table set differs from the test specification")
        columns = [r[1] for r in con.execute(f"PRAGMA table_info({TABLE})")]
        rows = con.execute(f"SELECT {', '.join(COLUMNS)} FROM {TABLE} ORDER BY record_id").fetchall()
        if columns != list(COLUMNS) or rows != list(ROWS):
            raise SynthDFBenchError("extraction fixture differs from the predeclared expected rows")


def verify_database(path: Path) -> None:
    try:
        _verify_database(path)
    except sqlite3.Error as error:
        raise SynthDFBenchError(f"extraction fixture cannot be read: {error}") from error


class SQLiteExtractionGenerator(Generator):
    name = GENERATOR
    version = "1.0.0"
    options_model = EmptyOptions

    def generate(self, ctx, options):
        truth = GroundTruth(case_id=ctx.case_id, artifact_type="sqlite", profile=PROFILE,
            records=expected_records(),
            notes=f"{TASK_ID}: fixed 12-row active extraction fixture. Seed is recorded but does not alter this fixed fixture. No corruption. Timestamps are literal UTC text, not a timezone conversion test. Synthetic table, not Chrome History or a NIST dataset.")
        path = ctx.work_dir / "extraction.sqlite"
        if path.exists():
            raise FileExistsError(path)
        with closing(sqlite3.connect(path)) as con:
            con.execute("PRAGMA page_size=4096")
            con.execute("PRAGMA encoding='UTF-8'")
            con.execute("PRAGMA journal_mode=DELETE")
            con.execute(f"CREATE TABLE {TABLE} (record_id TEXT PRIMARY KEY NOT NULL, "
                        "url TEXT NOT NULL, title TEXT NOT NULL, visit_count INTEGER NOT NULL, visited_at TEXT NOT NULL)")
            con.executemany(f"INSERT INTO {TABLE} VALUES (?, ?, ?, ?, ?)", ROWS)
            con.commit()
        verify_database(path)
        ctx.logger.info("verified %s: %d literal expected rows", TASK_ID, len(ROWS))
        return GenerationResult(ArtifactSet(format="sqlite", primary=path.name, files=[path.name]), truth)


class SQLiteExtractionEvaluator(Evaluator):
    name = EVALUATOR
    version = "1.0.1"
    options_model = EmptyOptions

    def evaluate(self, ctx, truth, results_path, options):
        if (truth.profile != PROFILE or truth.artifact_type != "sqlite"
                or sorted(truth.records, key=lambda r: r.record_id) != expected_records()):
            raise SynthDFBenchError("sqlite-extraction-csv requires the unchanged SQLITE-ACTIVE-ROWS-001 ground truth")
        rules = CSVAdapterOptions(match_fields=["record_id"], compare_fields=list(COLUMNS[1:]),
                                  null_values=[], duplicate_policy="count-fp")
        result = GenericCSVEvaluator().evaluate(ctx, truth, results_path, rules, strict_quotes=True)
        m = result.metrics
        passed = m.true_positives == len(ROWS) and m.false_positives == 0 and m.false_negatives == 0
        diagnostics = dict(result.diagnostics)
        diagnostics["extraction_test"] = {**test_description(), "outcome": "pass" if passed else "fail"}
        return replace(result, diagnostics=diagnostics,
            matching_policy=f"{TASK_ID}: strict CSV quoting; all five declared columns; exact text/scalar values, no whitespace or timestamp normalization, empty text preserved, IDs including leading zeros significant, order ignored, duplicates counted as FP. " + result.matching_policy)
