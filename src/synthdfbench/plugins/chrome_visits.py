"""Visit-level Chrome history task with pre-insertion semantic ground truth."""
from __future__ import annotations

import importlib.metadata
import random
import re
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from ..adapters.csv_adapter import CSVAdapterOptions
from ..errors import SynthDFBenchError
from ..models import ArtifactSet, EmptyOptions, GroundTruth, Record
from .base import Evaluator, GenerationResult, Generator
from .member3 import ChromeHistoryOptions, _destination
from .result_evaluators import GenericCSVEvaluator

TASK_ID = "CHROME-VISITS-EXTRACTION-001"
PROFILE = "chrome-visits-v1"
GENERATOR = "sqlite-chrome-visits"
EVALUATOR = "chrome-visits-csv"
TABLE = "visits"
COLUMNS = ("id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration")
FIELDS = ("url_id", "visit_time", "from_visit", "transition", "segment_id", "visit_duration")
CSV_OPTIONS = {
    "column_map": dict(zip(("record_id", *FIELDS), COLUMNS)),
    "match_fields": ["record_id"],
    "compare_fields": list(FIELDS),
    "field_types": {field: "integer" for field in FIELDS},
    "null_values": ["", "NULL"],
    "duplicate_policy": "count-fp",
}


def expected_records(urls: list[dict]) -> list[Record]:
    """Flatten the generated values before any database is opened or populated."""
    return [
        Record(record_id=str(visit["id"]), fields={
            "url_id": url["id"], "visit_time": visit["visit_time"],
            "from_visit": visit["from_visit"], "transition": visit["transition"],
            "segment_id": None, "visit_duration": visit["visit_duration"],
        })
        for url in urls for visit in url["visits"]
    ]


def validate_truth(truth: GroundTruth, url_count: int | None = None) -> None:
    """Reject another profile or malformed/partial truth before fixed-task scoring."""
    if truth.profile != PROFILE or truth.artifact_type != "sqlite" or not truth.records:
        raise SynthDFBenchError(f"{EVALUATOR} requires nonempty {PROFILE} SQLite truth")
    url_ids: set[int] = set()
    for record in truth.records:
        fields = record.fields
        if not re.fullmatch(r"[1-9][0-9]*", record.record_id) or set(fields) != set(FIELDS):
            raise SynthDFBenchError(f"invalid visit identity or fields: {record.record_id!r}")
        if any(type(fields[field]) is not int for field in FIELDS if field != "segment_id"):
            raise SynthDFBenchError(f"visit fields must be integers: {record.record_id!r}")
        if (fields["url_id"] < 1 or fields["visit_time"] < 0 or fields["from_visit"] < 0
                or fields["from_visit"] >= int(record.record_id)
                or fields["transition"] not in (0, 1, 2, 5, 805306368)
                or fields["segment_id"] is not None
                or not 0 <= fields["visit_duration"] <= 600_000_000):
            raise SynthDFBenchError(f"visit values are outside the generated profile: {record.record_id!r}")
        url_ids.add(fields["url_id"])
    if url_count is not None and (
        type(url_count) is not int or url_count < 1 or url_ids != set(range(1, url_count + 1))
    ):
        raise SynthDFBenchError("Chrome visit truth disagrees with the configured URL count")


def verify_database(path: Path, truth: GroundTruth) -> None:
    """Read all literal visits columns independently of generation and insertion."""
    validate_truth(truth)
    expected = sorted(
        ((int(r.record_id), *(r.fields[field] for field in FIELDS)) for r in truth.records),
        key=lambda row: row[0],
    )
    try:
        with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
            if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SynthDFBenchError("Chrome visits SQLite integrity_check failed")
            columns = con.execute("PRAGMA table_info(visits)").fetchall()
            schema = [(row[1], row[2].upper(), row[3], row[4], row[5]) for row in columns]
            if schema != [("id", "INTEGER", 0, None, 1), ("url", "INTEGER", 1, None, 0),
                          ("visit_time", "INTEGER", 1, None, 0), ("from_visit", "INTEGER", 0, None, 0),
                          ("transition", "INTEGER", 1, "0", 0), ("segment_id", "INTEGER", 0, None, 0),
                          ("visit_duration", "INTEGER", 1, "0", 0)]:
                raise SynthDFBenchError("Chrome visits schema differs from the declared seven columns")
            rows = con.execute(
                "SELECT id, url, visit_time, from_visit, transition, segment_id, visit_duration "
                "FROM visits ORDER BY id"
            ).fetchall()
        if rows != expected:
            raise SynthDFBenchError("Chrome visits readback disagrees with pre-insertion truth")
    except sqlite3.Error as exc:
        raise SynthDFBenchError(f"cannot read clean Chrome visits database: {exc}") from exc


def test_description(truth: GroundTruth, url_count: int) -> dict:
    validate_truth(truth, url_count)
    count = len(truth.records)
    return {"task_id": TASK_ID, "title": "Extract individual Chrome visits",
            "table": TABLE, "columns": list(COLUMNS), "url_count": url_count,
            "record_count": count, "evaluator": EVALUATOR,
            "purpose": "Export every visits row and preserve all seven raw SQLite values.",
            "scope": ("Individual active visits; raw integer Chrome microseconds and duration, "
                      "URL foreign-key IDs, and NULL segment IDs. This does not establish "
                      "recoverability after corruption."),
            "pass_rule": "Every expected visit matches all fields; no missing, extra or duplicate rows.",
            "expected_metrics": {"true_positives": count, "false_positives": 0,
                                 "false_negatives": 0, "precision": 1.0,
                                 "recall": 1.0, "f1": 1.0}}


class SQLiteChromeVisitsGenerator(Generator):
    name = GENERATOR
    version = "1.0.0"
    options_model = ChromeHistoryOptions

    def generate(self, ctx, options):
        options = self.options_model.model_validate(options.model_dump())
        path = _destination(ctx, "history.sqlite")
        try:
            from ..contrib.member3.generators.sqlite.generator import DEFAULT_START
            from ..contrib.member3.generators.sqlite.profiles.browser_history import ChromeHistory
            from ..contrib.member3.ground_truth.semantic import validate_clean
        except ModuleNotFoundError as exc:
            if exc.name != "faker":
                raise
            raise SynthDFBenchError(
                "sqlite-chrome-visits requires the optional member3 dependency; "
                "install with pip install -e '.[member3]'"
            ) from exc
        profile = ChromeHistory()
        urls = profile.generate_records(random.Random(ctx.seed), options.records, DEFAULT_START)
        faker_version = importlib.metadata.version("faker")
        truth = GroundTruth(case_id=ctx.case_id, artifact_type="sqlite", profile=PROFILE,
            records=expected_records(urls),
            notes=(f"{TASK_ID}: individual visits created before insertion and mutation; "
                   "url_id is the parent urls.id, times and durations are raw microseconds. "
                   f"Faker={faker_version}; fixed start_time=2026-01-01T00:00:00+00:00."))
        validate_truth(truth, options.records)
        # Keep the contributed generator's PRAGMAs, DDL order, transaction and insert.
        with closing(sqlite3.connect(path)) as con:
            con.execute(f"PRAGMA page_size={profile.page_size}")
            con.execute("PRAGMA journal_mode=DELETE")
            with con:
                for ddl in profile.schema():
                    con.execute(ddl)
                profile.insert(con, urls)
            errors = validate_clean(con, profile, urls)
        if errors:
            raise SynthDFBenchError(f"Clean artifact failed validation: {errors}")
        verify_database(path, truth)
        ctx.logger.info("generated %d URLs and verified %d Chrome visits", options.records, len(truth.records))
        return GenerationResult(ArtifactSet(format="sqlite", primary=path.name, files=[path.name]), truth)


class ChromeVisitsCSVEvaluator(Evaluator):
    name = EVALUATOR
    version = "1.0.0"
    options_model = EmptyOptions

    def evaluate(self, ctx, truth, results_path, options):
        self.options_model.model_validate(options.model_dump())
        validate_truth(truth)
        result = GenericCSVEvaluator().evaluate(ctx, truth, results_path, CSVAdapterOptions(**CSV_OPTIONS))
        metrics = result.metrics
        passed = (metrics.true_positives == len(truth.records)
                  and metrics.false_positives == 0 and metrics.false_negatives == 0)
        url_count = len({record.fields["url_id"] for record in truth.records})
        diagnostics = dict(result.diagnostics or {})
        diagnostics["extraction_test"] = {
            **test_description(truth, url_count), "outcome": "pass" if passed else "fail"
        }
        return replace(result, diagnostics=diagnostics,
            matching_policy=(f"{TASK_ID}: all seven raw SQLite columns; exact decimal text ID, "
                "integer values, only empty or uppercase NULL as null, row order ignored. "
                + result.matching_policy))
