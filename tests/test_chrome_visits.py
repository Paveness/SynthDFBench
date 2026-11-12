"""Independent acceptance checks for the fixed Chrome visits task."""

from __future__ import annotations

import csv
import logging
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import EmptyOptions, GroundTruth, Record
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.chrome_visits import (
    COLUMNS, FIELDS, PROFILE, SQLiteChromeVisitsGenerator,
    ChromeVisitsCSVEvaluator, expected_records, validate_truth,
)
from synthdfbench.plugins.member3 import ChromeHistoryOptions


def small_urls():
    """Literal, hand-declared profile input; expected rows below are not queried."""
    return [
        {"id": 1, "url": "https://one.test/", "title": "one", "typed_count": 1,
         "last_visit_time": 13416648750000000, "visits": [
             {"id": 1, "visit_time": 13416648750000000, "from_visit": 0,
              "transition": 1, "visit_duration": 208000000},
             {"id": 2, "visit_time": 13416648800000000, "from_visit": 1,
              "transition": 5, "visit_duration": 202000000},
         ]},
        {"id": 2, "url": "https://two.test/", "title": "two", "typed_count": 0,
         "last_visit_time": 13416648900000000, "visits": [
             {"id": 3, "visit_time": 13416648900000000, "from_visit": 0,
              "transition": 0, "visit_duration": 0},
         ]},
    ]


EXPECTED_SMALL = [
    ("1", 1, 13416648750000000, 0, 1, None, 208000000),
    ("2", 1, 13416648800000000, 1, 5, None, 202000000),
    ("3", 2, 13416648900000000, 0, 0, None, 0),
]


class ChromeVisitTruthTests(unittest.TestCase):
    def test_small_expected_rows_are_preinsertion_values_and_wrong_insert_fails(self):
        urls = small_urls()
        expected = expected_records(urls)
        actual = [(r.record_id, *(r.fields[k] for k in FIELDS)) for r in expected]
        self.assertEqual(actual, EXPECTED_SMALL)

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "history.sqlite"
            ctx = PluginContext("CASE-HAND", 99, Path(temp), logging.getLogger("visits-test"))
            profile_type = __import__(
                "synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history",
                fromlist=["ChromeHistory"],
            ).ChromeHistory
            original = profile_type.insert

            def bad_insert(profile, connection, records):
                original(profile, connection, records)
                connection.execute("UPDATE visits SET visit_time=visit_time+1 WHERE id=2")

            with patch.object(profile_type, "generate_records", return_value=urls), \
                    patch.object(profile_type, "insert", bad_insert):
                with self.assertRaisesRegex(SynthDFBenchError, "readback disagrees"):
                    SQLiteChromeVisitsGenerator().generate(ctx, ChromeHistoryOptions(records=2))

    def test_generation_calls_profile_once_uses_private_random_and_checks_all_columns(self):
        urls = small_urls()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ctx = PluginContext("CASE-HAND", 99, root, logging.getLogger("visits-test"))
            profile_type = __import__(
                "synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history",
                fromlist=["ChromeHistory"],
            ).ChromeHistory
            state = random.getstate()
            with patch.object(profile_type, "generate_records", return_value=urls) as generated:
                result = SQLiteChromeVisitsGenerator().generate(ctx, ChromeHistoryOptions(records=2))
            self.assertEqual(generated.call_count, 1)
            self.assertEqual(random.getstate(), state)
            truth = result.ground_truth
            self.assertEqual((truth.profile, truth.artifact_type), (PROFILE, "sqlite"))
            self.assertEqual([(r.record_id, *(r.fields[k] for k in FIELDS)) for r in truth.records], EXPECTED_SMALL)
            with closing(sqlite3.connect(result.artifacts.primary and root / result.artifacts.primary)) as db:
                self.assertEqual([r[1] for r in db.execute("PRAGMA table_info(visits)")], list(COLUMNS))
                rows = db.execute("SELECT id,url,visit_time,from_visit,transition,segment_id,visit_duration "
                                  "FROM visits ORDER BY id").fetchall()
                self.assertEqual(rows, [(int(row[0]), *row[1:]) for row in EXPECTED_SMALL])

    def test_truth_schema_rejects_profile_partial_fields_booleans_and_noncanonical_ids(self):
        record = Record(record_id="1", fields={"url_id": 1, "visit_time": 10,
            "from_visit": 0, "transition": 0, "segment_id": None, "visit_duration": 1})
        valid = GroundTruth(case_id="CASE-VALID", artifact_type="sqlite", profile=PROFILE, records=[record])
        validate_truth(valid, 1)
        for mutation in (
            {"profile": "chrome-history"},
            {"records": [record.model_copy(update={"fields": {**record.fields, "extra": 1}})]},
            {"records": [record.model_copy(update={"fields": {**record.fields, "visit_time": True}})]},
            {"records": [record.model_copy(update={"record_id": "01"})]},
            {"records": [record.model_copy(update={"fields": {**record.fields, "segment_id": 0}})]},
        ):
            candidate = valid.model_copy(update=mutation)
            with self.subTest(mutation=mutation), self.assertRaises(SynthDFBenchError):
                validate_truth(candidate, 1)

    def test_seeded_hundred_url_golden_anchor_has_472_preinsertion_visits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ctx = PluginContext("CASE-GOLDEN", 8235994649205180414, root,
                                logging.getLogger("visits-golden-test"))
            result = SQLiteChromeVisitsGenerator().generate(ctx, ChromeHistoryOptions(records=100))
            truth = result.ground_truth
            self.assertEqual((len(truth.records), truth.records[0].record_id, truth.records[-1].record_id),
                             (472, "1", "472"))
            self.assertEqual(tuple(truth.records[0].fields[field] for field in FIELDS),
                (1, 13416648750000000, 0, 0, None, 208000000))
            self.assertEqual(tuple(truth.records[-1].fields[field] for field in FIELDS),
                (100, 13419328677000000, 471, 5, None, 202000000))
            with closing(sqlite3.connect(root / result.artifacts.primary)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                rows = db.execute("SELECT id,url,visit_time,from_visit,transition,segment_id,visit_duration "
                                  "FROM visits ORDER BY id").fetchall()
            self.assertEqual(len(rows), 472)
            self.assertEqual(rows[0], (1, 1, 13416648750000000, 0, 0, None, 208000000))
            self.assertEqual(rows[-1], (472, 100, 13419328677000000, 471, 5, None, 202000000))


class ChromeVisitScoringTests(unittest.TestCase):
    def setUp(self):
        self.truth = GroundTruth(case_id="CASE-SCORE", artifact_type="sqlite", profile=PROFILE,
            records=[Record(record_id=row[0], fields=dict(zip(FIELDS, row[1:]))) for row in EXPECTED_SMALL])

    def score(self, rows, *, header=None):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "synthetic-visits.csv"
            headers = header or ["id", "url", "visit_time", "from_visit", "transition",
                                 "segment_id", "visit_duration"]
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
                writer.writerow(headers)
                writer.writerows(rows)
            ctx = PluginContext("CASE-SCORE", 3, Path(temp), logging.getLogger("visits-score-test"))
            return ChromeVisitsCSVEvaluator().evaluate(ctx, self.truth, path, EmptyOptions())

    def csv_rows(self):
        return [[r.record_id, str(r.fields["url_id"]), str(r.fields["visit_time"]),
                 str(r.fields["from_visit"]), str(r.fields["transition"]), "",
                 str(r.fields["visit_duration"])] for r in self.truth.records]

    def test_complete_quoted_raw_integer_export_order_independent_and_diagnostic(self):
        rows = self.csv_rows()
        result = self.score([rows[2], rows[0], rows[1]])
        self.assertEqual((result.metrics.true_positives, result.metrics.false_positives,
                          result.metrics.false_negatives), (3, 0, 0))
        self.assertEqual(result.metrics.f1, 1)
        self.assertEqual(result.diagnostics["extraction_test"]["outcome"], "pass")

    def test_missing_changed_unknown_duplicate_and_header_only_counts(self):
        rows = self.csv_rows()
        cases = [
            (rows[1:], (2, 0, 1)),
            ([rows[0][:2] + [str(int(self.truth.records[0].fields["visit_time"]) + 1)] + rows[0][3:], *rows[1:]], (2, 1, 1)),
            ([*rows, ["999", "88", "1", "0", "0", "", "0"]], (3, 1, 0)),
            ([*rows, rows[0]], (3, 1, 0)),
        ]
        for data, expected in cases:
            with self.subTest(expected=expected):
                result = self.score(data)
                self.assertEqual((result.metrics.true_positives, result.metrics.false_positives,
                                  result.metrics.false_negatives), expected)
        header_only = self.score([])
        self.assertEqual((header_only.metrics.true_positives, header_only.metrics.false_positives,
                          header_only.metrics.false_negatives), (0, 0, 3))

    def test_segment_null_policy_and_invalid_csv_inputs(self):
        rows = self.csv_rows()
        for spelling in ("", "NULL"):
            data = [row.copy() for row in rows]
            data[0][5] = spelling
            self.assertEqual(self.score(data).metrics.f1, 1)
        data = [row.copy() for row in rows]
        data[0][5] = "0"
        self.assertEqual((self.score(data).metrics.true_positives,
                          self.score(data).metrics.false_positives,
                          self.score(data).metrics.false_negatives), (2, 1, 1))
        invalid = [
            (rows, ["id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration", "id"]),
            (rows, ["id", "url", "visit_time", "from_visit", "transition", "visit_duration"]),
            ([["", *rows[0][1:]], *rows[1:]], None),
            ([[*rows[0][:2], "1.5", *rows[0][3:]], *rows[1:]], None),
            ([[*rows[0][:5], "null", *rows[0][6:]], *rows[1:]], None),
        ]
        for data, header in invalid:
            with self.subTest(header=header, row=data[0]), self.assertRaises(SynthDFBenchError):
                self.score(data, header=header)


if __name__ == "__main__":
    unittest.main()
