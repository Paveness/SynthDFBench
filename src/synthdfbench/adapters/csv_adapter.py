"""Strict CSV input, without silently repairing a forensic tool's findings.

Autopsy support is deliberately limited to a single exported table and the English
web-history headers in the upstream table-report implementation. It is NOT a
parser for mixed report sections, every Autopsy version, or every localization.
No real Autopsy export was supplied; the tests use explicitly synthetic tables.

Header references, checked 2026-10-15:
https://github.com/sleuthkit/autopsy/blob/develop/Core/src/org/sleuthkit/autopsy/report/infrastructure/Bundle.properties
https://github.com/sleuthkit/autopsy/blob/develop/Core/src/org/sleuthkit/autopsy/report/infrastructure/TableReportGenerator.java
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from ..errors import SynthDFBenchError
from ..models import Contract


FieldName = Annotated[str, Field(strict=True, min_length=1)]
TimestampFormat = Literal["iso8601", "unix_s", "unix_ms", "chrome_us"]


class TimestampRule(Contract):
    """Formats are declared separately; never inferred from a truth value.

    iso8601 accepts an offset or Z. Naive ISO strings require a fixed timezone,
    UTC or +/-HH:MM; no machine-local timezone or daylight-saving guesses apply.
    Numeric formats use exact decimal arithmetic, at microsecond resolution.
    """

    truth_format: TimestampFormat = "iso8601"
    result_format: TimestampFormat = "iso8601"
    naive_timezone: Annotated[
        str, Field(strict=True, pattern=r"^(UTC|[+-](0\d|1\d|2[0-3]):[0-5]\d)$")
    ] | None = None


class CSVAdapterOptions(Contract):
    column_map: dict[FieldName, FieldName] = Field(default_factory=dict)
    match_fields: list[FieldName] = Field(default_factory=lambda: ["record_id"], min_length=1)
    compare_fields: list[FieldName] | None = None
    timestamp_fields: dict[FieldName, TimestampRule] = Field(default_factory=dict)
    field_types: dict[FieldName, Literal["integer", "number", "boolean"]] = Field(default_factory=dict)
    strip_fields: list[FieldName] = Field(default_factory=list)
    null_values: list[str] = Field(default_factory=lambda: [""])
    duplicate_policy: Literal["reject", "count-fp"] = "reject"
    delimiter: Annotated[str, Field(strict=True, min_length=1, max_length=1)] = ","
    diagnostic_limit: int = Field(default=100, strict=True, ge=0, le=10_000)

    @model_validator(mode="after")
    def check_options(self) -> Self:
        for name in ("match_fields", "compare_fields", "strip_fields", "null_values"):
            values = getattr(self, name)
            if values is not None and len(values) != len(set(values)):
                raise ValueError(f"{name} must contain unique values")
        if set(self.timestamp_fields) & set(self.field_types):
            raise ValueError("a field cannot declare both timestamp_fields and field_types")
        if len(set(self.column_map.values())) != len(self.column_map):
            raise ValueError("column_map must map to distinct source columns")
        if self.delimiter in {'"', "\r", "\n", "\x00"}:
            raise ValueError("delimiter cannot be a quote, newline, or NUL")
        return self


# Attribute IDs are also accepted when a user's upstream export uses those names.
# An Autopsy artifact ID is NOT a synthetic record_id and is never aliased to it.
AUTOPSY_ALIASES: dict[str, tuple[str, ...]] = {
    "url": ("URL", "TSK_URL"),
    "title": ("Title", "TSK_TITLE"),
    "visited_at": ("Date Accessed", "TSK_DATETIME_ACCESSED"),
}


@dataclass(frozen=True)
class CSVTable:
    headers: list[str]
    column_map: dict[str, str]
    rows: list[tuple[int, dict[str, str]]]


def _strict_quote_lines(lines: Iterable[str], delimiter: str) -> Iterator[str]:
    """Check CSV quoting across line boundaries before passing text to csv.reader."""
    field_start, unquoted, quoted, after_quote = range(4)
    state = field_start
    line_number = 0
    for line_number, line in enumerate(lines, start=1):
        for character in line:
            if state == quoted:
                if character == '"':
                    state = after_quote
            elif character == delimiter or character in "\r\n":
                state = field_start
            elif character == '"':
                if state == unquoted:
                    raise SynthDFBenchError(f"malformed CSV quote in an unquoted field at line {line_number}")
                state = quoted
            elif state == after_quote:
                raise SynthDFBenchError(f"malformed CSV text after a closing quote at line {line_number}")
            else:
                state = unquoted
        yield line
    if state == quoted:
        raise SynthDFBenchError(f"malformed CSV unterminated quoted field near line {line_number}")


def validate_csv_quotes(path: Path) -> None:
    """Check the quote grammar of an attached UTF-8 comma-separated export."""
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            for _ in _strict_quote_lines(stream, ","):
                pass
    except UnicodeError as exc:
        raise SynthDFBenchError(f"malformed CSV: {exc}") from exc


def read_csv(
    path: Path, required_fields: list[str], options: CSVAdapterOptions,
    *, aliases: dict[str, tuple[str, ...]] | None = None, strict_quotes: bool = False,
) -> CSVTable:
    """Read every row or fail. Blank physical rows and width mismatches fail too."""
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            lines = _strict_quote_lines(stream, options.delimiter) if strict_quotes else stream
            reader = csv.reader(lines, delimiter=options.delimiter, strict=True)
            headers = next(reader, None)
            if not headers or any(not name or "\x00" in name for name in headers):
                raise SynthDFBenchError("CSV requires nonempty, unique headers")
            if len(headers) != len(set(headers)):
                raise SynthDFBenchError("CSV requires nonempty, unique headers; duplicate header found")
            mapping: dict[str, str] = {}
            for field in required_fields:
                if field in options.column_map:
                    candidates = [options.column_map[field]]
                else:
                    candidates = [field, *(aliases or {}).get(field, ())]
                found = [candidate for candidate in candidates if candidate in headers]
                if not found:
                    raise SynthDFBenchError(
                        f"CSV missing required column for {field!r}; expected one of {candidates!r}. "
                        "Use column_map or explicitly select compare_fields for a partial task."
                    )
                if len(found) > 1:
                    raise SynthDFBenchError(
                        f"ambiguous CSV columns for {field!r}: {found!r}; set column_map explicitly"
                    )
                mapping[field] = found[0]
            if len(set(mapping.values())) != len(mapping):
                raise SynthDFBenchError("multiple canonical fields resolve to the same CSV column")
            rows: list[tuple[int, dict[str, str]]] = []
            for values in reader:
                if len(values) != len(headers) or any("\x00" in value for value in values):
                    raise SynthDFBenchError(f"malformed CSV row at line {reader.line_num}")
                source = dict(zip(headers, values))
                rows.append((reader.line_num, {field: source[column] for field, column in mapping.items()}))
            return CSVTable(headers=headers, column_map=mapping, rows=rows)
    except (csv.Error, UnicodeError) as exc:
        line = reader.line_num if "reader" in locals() else 1
        raise SynthDFBenchError(f"malformed CSV near line {line}: {exc}") from exc
