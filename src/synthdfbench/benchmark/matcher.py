"""Score records rather than cells, using unambiguous one-to-one keys."""

from __future__ import annotations

from collections import defaultdict

from ..adapters.csv_adapter import CSVAdapterOptions, CSVTable
from ..errors import SynthDFBenchError
from ..models import GroundTruth, JsonValue, Metrics
from .normalization import canonical_scalar


def task_fields(truth: GroundTruth, options: CSVAdapterOptions) -> tuple[list[str], list[str]]:
    available = {field for record in truth.records for field in record.fields}
    if "record_id" in available:
        raise SynthDFBenchError("truth fields cannot shadow the record_id identity")
    compare = sorted(available) if options.compare_fields is None else options.compare_fields
    required = list(dict.fromkeys([*options.match_fields, *compare]))
    if truth.records:
        unknown = set(required) - available - {"record_id"}
        if unknown:
            raise SynthDFBenchError(f"task references unknown ground-truth fields: {sorted(unknown)}")
        for record in truth.records:
            missing = set(required) - set(record.fields) - {"record_id"}
            if missing:
                raise SynthDFBenchError(f"truth record {record.record_id!r} lacks task fields: {sorted(missing)}")
    configured = set(options.column_map) | set(options.timestamp_fields) | set(options.field_types) | set(options.strip_fields)
    unused = configured - set(required)
    if unused:
        raise SynthDFBenchError(f"options reference fields outside the selected task: {sorted(unused)}")
    return required, list(compare)


def score_table(
    truth: GroundTruth, table: CSVTable, options: CSVAdapterOptions,
    required: list[str], compare: list[str],
) -> tuple[Metrics, dict[str, JsonValue]]:
    expected: dict[tuple[str, ...], tuple[str, dict[str, str | None]]] = {}
    actual: dict[tuple[str, ...], list[tuple[int, dict[str, str | None]]]] = defaultdict(list)

    def normalize(values: dict[str, object], *, side: str) -> dict[str, str | None]:
        return {field: canonical_scalar(values[field], field, options, side=side) for field in required}

    def key(values: dict[str, str | None], context: str) -> tuple[str, ...]:
        parts = [values[field] for field in options.match_fields]
        if any(value is None or value == "" for value in parts):
            raise SynthDFBenchError(f"empty/null match field in {context}; match_fields={options.match_fields}")
        return tuple(parts)  # type: ignore[arg-type]

    for record in truth.records:
        values = normalize({"record_id": record.record_id, **record.fields}, side="truth")
        identity = key(values, f"truth record {record.record_id!r}")
        if identity in expected:
            raise SynthDFBenchError(
                f"ambiguous duplicate ground-truth match key {identity!r}; choose more match_fields"
            )
        expected[identity] = (record.record_id, values)
    for line, row in table.rows:
        try:
            values = normalize(row, side="result")
            identity = key(values, f"CSV line {line}")
        except SynthDFBenchError as exc:
            raise SynthDFBenchError(f"CSV line {line}: {exc}") from exc
        if identity in actual and options.duplicate_policy == "reject":
            raise SynthDFBenchError(f"duplicate result match key at CSV line {line}: {identity!r}")
        actual[identity].append((line, values))

    tp = 0
    mismatched: list[JsonValue] = []
    missing: list[JsonValue] = []
    unexpected: list[JsonValue] = []
    for identity, (record_id, values) in expected.items():
        candidates = actual.get(identity, [])
        if not candidates:
            missing.append({"record_id": record_id, "key": list(identity)})
            continue
        # Maximum one TP even when count-fp allows duplicate exports. Select an
        # exact candidate if present so row order cannot change benchmark metrics.
        if any(all(candidate[field] == values[field] for field in compare) for _, candidate in candidates):
            tp += 1
        for line, candidate in candidates:
            fields = [field for field in compare if candidate[field] != values[field]]
            if fields:
                mismatched.append({"record_id": record_id, "line": line, "fields": fields})
    for identity, candidates in actual.items():
        if identity not in expected:
            unexpected.extend({"line": line, "key": list(identity)} for line, _ in candidates)

    limit = options.diagnostic_limit
    available = {field for record in truth.records for field in record.fields}
    diagnostics: dict[str, JsonValue] = {
        "truth_records": len(truth.records),
        "result_rows": len(table.rows),
        "unique_result_keys": len(actual),
        "duplicate_result_rows": len(table.rows) - len(actual),
        "match_fields": options.match_fields,
        "compare_fields": compare,
        "identity_only_comparison": not compare,
        "unscored_truth_fields": sorted(available - set(compare) - set(options.match_fields)),
        "partial_field_comparison": bool(available - set(compare) - set(options.match_fields)),
        "resolved_column_map": table.column_map,
        "ignored_result_columns": sorted(set(table.headers) - set(table.column_map.values())),
        "normalization": options.model_dump(mode="json"),
        "missing_records_count": len(missing),
        "unexpected_records_count": len(unexpected),
        "mismatched_rows_count": len(mismatched),
        "missing_records": missing[:limit],
        "unexpected_records": unexpected[:limit],
        "mismatched_rows": mismatched[:limit],
        "diagnostics_truncated": any(len(items) > limit for items in (missing, unexpected, mismatched)),
        "duplicate_matching": "at most one exact candidate per truth key; every remaining output is FP",
    }
    return Metrics.from_counts(tp, len(table.rows) - tp, len(truth.records) - tp), diagnostics
