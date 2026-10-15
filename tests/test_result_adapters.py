"""Synthetic export fixtures only: these do not assert real Autopsy validation."""

import csv
import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from synthdfbench.adapters import CSVAdapterOptions, TimestampRule
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import GroundTruth, Record
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.result_evaluators import AutopsyCSVEvaluator, GenericCSVEvaluator


@pytest.fixture
def truth():
    return GroundTruth(
        case_id="CASE-ADAPTER", artifact_type="sqlite", profile="demo-history-v1",
        records=[
            Record(record_id="one", fields={
                "url": "https://Example.test/Case?a=1&b=2", "title": "  A title  ",
                "visit_count": 2, "visited_at": "2025-01-01T00:00:00+00:00",
            }),
            Record(record_id="two", fields={
                "url": "https://example.test/next", "title": "Next",
                "visit_count": 1, "visited_at": "2025-01-02T00:00:00+00:00",
            }),
        ],
    )


def export(tmp_path, truth, *, headers=None, rows=None, encoding="utf-8"):
    path = tmp_path / "synthetic-export.csv"
    headers = headers or ["record_id", "url", "title", "visit_count", "visited_at"]
    if rows is None:
        rows = [dict(record_id=record.record_id, **record.fields) for record in truth.records]
    with path.open("w", encoding=encoding, newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)
    return path


def evaluate(path, truth, options=None, plugin=None):
    context = PluginContext(truth.case_id, 1, path.parent, logging.getLogger("test"))
    return (plugin or GenericCSVEvaluator()).evaluate(
        context, truth, path, options or CSVAdapterOptions(),
    )


def counts(result):
    metrics = result.metrics
    return metrics.true_positives, metrics.false_positives, metrics.false_negatives


def test_exact_export_bom_and_input_preservation(tmp_path, truth):
    path = export(tmp_path, truth, encoding="utf-8-sig")
    before = path.read_bytes()
    result = evaluate(path, truth)
    assert counts(result) == (2, 0, 0)
    assert result.metrics.f1 == 1
    assert path.read_bytes() == before
    assert result.diagnostics["result_rows"] == 2
    assert result.diagnostics["adapter"] == {"name": "generic-csv", "version": "1.0.0"}
    assert not result.diagnostics["partial_field_comparison"]
    assert result.diagnostics["normalization"]["null_values"] == [""]


def test_explicit_column_map_and_semantic_key_without_record_id(tmp_path, truth):
    headers = ["Address", "Page title", "Count", "Seen"]
    rows = [{"Address": record.fields["url"], "Page title": record.fields["title"],
             "Count": record.fields["visit_count"], "Seen": record.fields["visited_at"]}
            for record in truth.records]
    options = CSVAdapterOptions(
        column_map={"url": "Address", "title": "Page title", "visit_count": "Count", "visited_at": "Seen"},
        match_fields=["url", "visited_at"],
    )
    result = evaluate(export(tmp_path, truth, headers=headers, rows=rows), truth, options)
    assert counts(result) == (2, 0, 0)
    assert result.diagnostics["resolved_column_map"]["url"] == "Address"


def test_synthetic_autopsy_headers_require_explicit_partial_task(tmp_path, truth):
    path = export(tmp_path, truth, headers=["URL", "Title", "Date Accessed", "Artifact ID"], rows=[
        {"URL": record.fields["url"], "Title": record.fields["title"],
         "Date Accessed": record.fields["visited_at"], "Artifact ID": index + 300}
        for index, record in enumerate(truth.records)
    ])
    with pytest.raises(SynthDFBenchError, match="record_id"):
        evaluate(path, truth, plugin=AutopsyCSVEvaluator())
    with pytest.raises(SynthDFBenchError, match="visit_count"):
        evaluate(path, truth, CSVAdapterOptions(match_fields=["url", "visited_at"]), AutopsyCSVEvaluator())
    options = CSVAdapterOptions(match_fields=["url", "visited_at"], compare_fields=["title"])
    result = evaluate(path, truth, options, AutopsyCSVEvaluator())
    assert counts(result) == (2, 0, 0)
    assert result.diagnostics["partial_field_comparison"]
    assert result.diagnostics["unscored_truth_fields"] == ["visit_count"]
    assert result.diagnostics["ignored_result_columns"] == ["Artifact ID"]


@pytest.mark.parametrize("value", ["A title", "  a title  ", "  A  title  "])
def test_title_case_and_whitespace_preserved(tmp_path, truth, value):
    path = export(tmp_path, truth)
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    rows[0]["title"] = value
    result = evaluate(export(tmp_path, truth, rows=rows), truth)
    assert counts(result) == (1, 1, 1)
    assert result.diagnostics["mismatched_rows"] == [{"record_id": "one", "line": 2, "fields": ["title"]}]


@pytest.mark.parametrize("url", ["https://example.test/Case?a=1&b=2", "https://Example.test/Case", "https://Example.test/Case?b=2&a=1"])
def test_url_case_query_and_order_are_preserved(tmp_path, truth, url):
    path = export(tmp_path, truth)
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    rows[0]["url"] = url
    assert counts(evaluate(export(tmp_path, truth, rows=rows), truth)) == (1, 1, 1)


def test_only_explicit_whitespace_strip_applies_on_both_sides(tmp_path, truth):
    rows = [{"record_id": "one", "title": "A title"}]
    path = export(tmp_path, truth, headers=["record_id", "title"], rows=rows)
    result = evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"], strip_fields=["title"]))
    assert counts(result) == (1, 0, 1)


def test_explicit_identity_only_comparison_reports_restricted_scope(tmp_path, truth):
    path = export(tmp_path, truth, headers=["record_id"], rows=[{"record_id": "one"}])
    result = evaluate(path, truth, CSVAdapterOptions(compare_fields=[]))
    assert counts(result) == (1, 0, 1)
    assert result.diagnostics["identity_only_comparison"]
    assert result.diagnostics["partial_field_comparison"]
    assert result.diagnostics["compare_fields"] == []
    assert "compare_fields=[]" in result.matching_policy


def test_missing_extra_and_wrong_records_are_counted_separately(tmp_path, truth):
    path = export(tmp_path, truth, headers=["record_id", "title"], rows=[
        {"record_id": "one", "title": "wrong"}, {"record_id": "unexpected", "title": "Next"},
    ])
    result = evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"]))
    assert counts(result) == (0, 2, 2)
    assert result.diagnostics["missing_records_count"] == 1
    assert result.diagnostics["unexpected_records_count"] == 1
    assert result.diagnostics["mismatched_rows_count"] == 1


def test_duplicate_result_keys_rejected_by_default(tmp_path, truth):
    path = export(tmp_path, truth, headers=["record_id", "title"], rows=[
        {"record_id": "one", "title": "wrong"}, {"record_id": "one", "title": "  A title  "},
    ])
    with pytest.raises(SynthDFBenchError, match="duplicate result match key"):
        evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"]))


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_count_fp_is_order_independent_and_never_reuses_truth(tmp_path, truth, reverse):
    rows = [{"record_id": "one", "title": "wrong"},
            {"record_id": "one", "title": "  A title  "},
            {"record_id": "one", "title": "  A title  "}]
    path = export(tmp_path, truth, headers=["record_id", "title"], rows=rows[::-1] if reverse else rows)
    result = evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"], duplicate_policy="count-fp"))
    assert counts(result) == (1, 2, 1)
    assert result.diagnostics["duplicate_result_rows"] == 2


def test_duplicate_semantic_truth_keys_rejected(tmp_path, truth):
    modified = truth.model_copy(update={"records": [record.model_copy(update={"fields": {"title": "same"}})
                                                   for record in truth.records]})
    path = export(tmp_path, truth, headers=["title"], rows=[{"title": "same"}])
    with pytest.raises(SynthDFBenchError, match="duplicate ground-truth match key"):
        evaluate(path, modified, CSVAdapterOptions(match_fields=["title"]))


@pytest.mark.parametrize("payload,message", [
    ("", "headers"),
    ("record_id,title,title\none,a,a\n", "duplicate header"),
    ("record_id,title\none\n", "malformed CSV row"),
    ("record_id,title\none,a,extra\n", "malformed CSV row"),
    ('record_id,title\none,"unterminated\n', "malformed CSV"),
    ("record_id,title\n\n", "malformed CSV row"),
    ("record_id,title\n,a\n", "empty/null match field"),
])
def test_missing_headers_and_malformed_rows_fail_clearly(tmp_path, truth, payload, message):
    path = tmp_path / "bad.csv"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(SynthDFBenchError, match=message):
        evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"]))


def test_invalid_utf8_is_reported_as_input_error(tmp_path, truth):
    path = tmp_path / "bad.csv"
    path.write_bytes(b"record_id,title\none,\xff\n")
    with pytest.raises(SynthDFBenchError, match="malformed CSV"):
        evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"]))


def test_ambiguous_aliases_require_column_map(tmp_path, truth):
    path = export(tmp_path, truth, headers=["url", "URL"], rows=[])
    with pytest.raises(SynthDFBenchError, match="ambiguous CSV columns"):
        evaluate(path, truth, CSVAdapterOptions(match_fields=["url"], compare_fields=[]), AutopsyCSVEvaluator())
    result = evaluate(path, truth, CSVAdapterOptions(
        match_fields=["url"], compare_fields=[], column_map={"url": "URL"},
    ), AutopsyCSVEvaluator())
    assert counts(result) == (0, 0, 2)


@pytest.mark.parametrize("result_format,values", [
    ("iso8601", ["2025-01-01T08:00:00+08:00", "2025-01-02T00:00:00Z"]),
    ("unix_s", ["1735689600", "1735776000"]),
    ("unix_ms", ["1735689600000", "1735776000000"]),
    ("chrome_us", ["13380163200000000", "13380249600000000"]),
])
def test_timestamp_formats_use_explicit_epochs_and_utc(tmp_path, truth, result_format, values):
    path = export(tmp_path, truth, headers=["record_id", "visited_at"], rows=[
        {"record_id": record.record_id, "visited_at": value}
        for record, value in zip(truth.records, values)
    ])
    result = evaluate(path, truth, CSVAdapterOptions(
        compare_fields=["visited_at"], timestamp_fields={"visited_at": TimestampRule(result_format=result_format)},
    ))
    assert counts(result) == (2, 0, 0)


def test_naive_timestamp_requires_explicit_fixed_timezone(tmp_path, truth):
    path = export(tmp_path, truth, headers=["record_id", "visited_at"], rows=[
        {"record_id": "one", "visited_at": "2025-01-01 08:00:00"},
    ])
    options = CSVAdapterOptions(compare_fields=["visited_at"], timestamp_fields={"visited_at": TimestampRule()})
    with pytest.raises(SynthDFBenchError, match="naive timestamp requires"):
        evaluate(path, truth, options)
    options = options.model_copy(update={"timestamp_fields": {"visited_at": TimestampRule(naive_timezone="+08:00")}})
    assert counts(evaluate(path, truth, options)) == (1, 0, 1)


@pytest.mark.parametrize("fmt,value", [("unix_s", "1.0000001"), ("iso8601", "2025-01-01T00:00:00.0000001Z"),
                                       ("unix_s", "nan"), ("unix_s", "1e100")])
def test_timestamp_rejects_lossy_precision_nonfinite_and_overflow(tmp_path, truth, fmt, value):
    path = export(tmp_path, truth, headers=["record_id", "visited_at"], rows=[
        {"record_id": "one", "visited_at": value},
    ])
    with pytest.raises(SynthDFBenchError, match="invalid result value"):
        evaluate(path, truth, CSVAdapterOptions(
            compare_fields=["visited_at"], timestamp_fields={"visited_at": TimestampRule(result_format=fmt)},
        ))


def test_empty_export_and_empty_truth_use_zero_undefined_denominators(tmp_path, truth):
    result = evaluate(export(tmp_path, truth, rows=[]), truth)
    assert counts(result) == (0, 0, 2)
    assert result.metrics.precision == result.metrics.recall == result.metrics.f1 == 0
    empty = truth.model_copy(update={"records": []})
    result = evaluate(export(tmp_path, empty, headers=["record_id"], rows=[]), empty)
    assert counts(result) == (0, 0, 0)
    assert result.metrics.f1 == 0
    result = evaluate(export(tmp_path, empty, headers=["record_id"], rows=[{"record_id": "extra"}]), empty)
    assert counts(result) == (0, 1, 0)


def test_explicit_numeric_and_boolean_normalization_and_null(tmp_path):
    truth = GroundTruth(case_id="CASE-SCALAR", artifact_type="sqlite", profile="scalar", records=[
        Record(record_id="one", fields={"integer": 2, "number": 1.5, "flag": True, "nothing": None}),
    ])
    path = export(tmp_path, truth, headers=["record_id", "integer", "number", "flag", "nothing"], rows=[
        {"record_id": "one", "integer": "02.0", "number": "1.5000", "flag": "TRUE", "nothing": "NULL"},
    ])
    options = CSVAdapterOptions(field_types={"integer": "integer", "number": "number", "flag": "boolean"},
                                null_values=["", "NULL"])
    assert counts(evaluate(path, truth, options)) == (1, 0, 0)
    # Default text comparison never infers types from truth.
    assert counts(evaluate(path, truth)) == (0, 1, 1)


def test_default_boolean_and_null_scalar_spelling(tmp_path):
    truth = GroundTruth(case_id="CASE-SCALAR", artifact_type="sqlite", profile="scalar", records=[
        Record(record_id="one", fields={"flag": False, "nothing": None}),
    ])
    path = export(tmp_path, truth, headers=["record_id", "flag", "nothing"], rows=[
        {"record_id": "one", "flag": "false", "nothing": ""},
    ])
    assert counts(evaluate(path, truth)) == (1, 0, 0)


def test_nested_values_are_outside_scalar_adapter_scope(tmp_path):
    truth = GroundTruth(case_id="CASE-NESTED", artifact_type="sqlite", profile="nested", records=[
        Record(record_id="one", fields={"value": {"nested": 2}}),
    ])
    path = export(tmp_path, truth, headers=["record_id", "value"], rows=[])
    with pytest.raises(SynthDFBenchError, match="only scalar fields"):
        evaluate(path, truth)


def test_diagnostic_limit_truncates_details_but_retains_counts(tmp_path, truth):
    result = evaluate(export(tmp_path, truth, rows=[]), truth, CSVAdapterOptions(diagnostic_limit=1))
    assert result.diagnostics["missing_records_count"] == 2
    assert len(result.diagnostics["missing_records"]) == 1
    assert result.diagnostics["diagnostics_truncated"]


@pytest.mark.parametrize("options", [
    {"match_fields": []}, {"match_fields": ["record_id", "record_id"]},
    {"compare_fields": ["title", "title"]}, {"column_map": {"url": "same", "title": "same"}},
    {"field_types": {"visited_at": "number"}, "timestamp_fields": {"visited_at": {}}},
    {"timestamp_fields": {"visited_at": {"naive_timezone": "local"}}},
    {"delimiter": "\n"}, {"duplicate_policy": "ignore"}, {"typo": "value"},
])
def test_invalid_options_rejected(options):
    with pytest.raises(ValidationError):
        CSVAdapterOptions.model_validate(options)


def test_unused_normalization_or_unknown_task_fields_fail(tmp_path, truth):
    path = export(tmp_path, truth)
    with pytest.raises(SynthDFBenchError, match="outside the selected task"):
        evaluate(path, truth, CSVAdapterOptions(compare_fields=["title"], strip_fields=["url"]))
    with pytest.raises(SynthDFBenchError, match="unknown ground-truth fields"):
        evaluate(path, truth, CSVAdapterOptions(compare_fields=["missing"]))
