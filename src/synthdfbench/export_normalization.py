"""Narrow, explicit derivations of external-tool exports.

This module never consults evidence or ground truth.  A derivation repairs only
the serialization defect declared by its named profile and records every byte
inserted into the derived representation.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass

from .errors import SynthDFBenchError

AUTOPSY_SQLITE_TITLE_QUOTES = "autopsy-sqlite-title-quotes-v1"
PROFILE_VERSION = "1.0.0"
HEADER = b'"record_id","url","title","visit_count","visited_at"'
_ROW = re.compile(
    rb'^"(?P<record_id>[^"\r\n]*)","(?P<url>[^"\r\n]*)",'
    rb'"(?P<title>.*)","(?P<count>[0-9]+)","(?P<visited>[^"\r\n]*)"$'
)


@dataclass(frozen=True)
class QuoteChange:
    line: int
    record_id: str
    field: str
    inserted_quotes: int
    source_byte_offsets: tuple[int, ...]


@dataclass(frozen=True)
class NormalizationResult:
    profile: str
    profile_version: str
    description: str
    derived: bytes
    changes: tuple[QuoteChange, ...]


def _strict_row(row: bytes, line: int) -> bool:
    try:
        decoded = row.decode("utf-8")
        values = next(csv.reader(io.StringIO(decoded), strict=True))
    except (UnicodeDecodeError, csv.Error) as error:
        if isinstance(error, UnicodeDecodeError):
            raise SynthDFBenchError(f"normalization requires UTF-8; invalid data near line {line}") from error
        return False
    return len(values) == 5


def normalize_autopsy_sqlite_title_quotes(raw: bytes) -> NormalizationResult:
    """Create a strict CSV derivative for one documented Autopsy export shape."""
    try:
        raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise SynthDFBenchError("normalization requires a UTF-8 CSV export") from error
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    body = raw[len(bom):]
    lines = body.splitlines(keepends=True)
    if not lines:
        raise SynthDFBenchError("normalization requires a nonempty CSV export")

    def content(part: bytes) -> tuple[bytes, bytes]:
        if part.endswith(b"\r\n"):
            return part[:-2], b"\r\n"
        if part.endswith(b"\n") or part.endswith(b"\r"):
            return part[:-1], part[-1:]
        return part, b""

    header, _ = content(lines[0])
    if header != HEADER:
        raise SynthDFBenchError(
            "normalization supports only the exact columns "
            "record_id,url,title,visit_count,visited_at in that order"
        )

    output = [bom + lines[0]]
    changes: list[QuoteChange] = []
    source_offset = len(bom) + len(lines[0])
    for line_number, physical in enumerate(lines[1:], 2):
        row, ending = content(physical)
        if not row:
            raise SynthDFBenchError(f"normalization does not allow a blank record at line {line_number}")
        if b"\x00" in row:
            raise SynthDFBenchError(f"normalization does not allow NUL data at line {line_number}")
        match = _ROW.fullmatch(row)
        if match is None:
            raise SynthDFBenchError(
                f"normalization requires five fully quoted fields and cannot "
                f"unambiguously identify them at line {line_number}"
            )
        if _strict_row(row, line_number):
            output.append(physical)
            source_offset += len(physical)
            continue
        title = match.group("title")
        if b'","' in title or b'""' in title or b'"' not in title:
            raise SynthDFBenchError(
                f"normalization found ambiguous or mixed quote escaping in title at line {line_number}"
            )
        try:
            record_id = match.group("record_id").decode("utf-8")
        except UnicodeDecodeError as error:
            raise SynthDFBenchError(f"record ID is not UTF-8 at line {line_number}") from error
        title_start = match.start("title")
        positions = tuple(source_offset + title_start + index
                          for index, value in enumerate(title) if value == 0x22)
        escaped = title.replace(b'"', b'""')
        repaired = row[:title_start] + escaped + row[match.end("title"):]
        if not _strict_row(repaired, line_number):
            raise SynthDFBenchError(f"derived row is still malformed at line {line_number}")
        output.append(repaired + ending)
        changes.append(QuoteChange(
            line=line_number, record_id=record_id, field="title",
            inserted_quotes=len(positions), source_byte_offsets=positions,
        ))
        source_offset += len(physical)

    if not changes:
        raise SynthDFBenchError("the CSV is already strict; this normalization is unnecessary")
    derived = b"".join(output)
    # Parse the complete derivative as a final guard against cross-line effects.
    try:
        parsed = list(csv.reader(io.StringIO(derived.decode("utf-8-sig")), strict=True))
    except (UnicodeDecodeError, csv.Error) as error:
        raise SynthDFBenchError("derived CSV did not pass strict parsing") from error
    if not parsed or parsed[0] != ["record_id", "url", "title", "visit_count", "visited_at"] \
            or any(len(row) != 5 for row in parsed[1:]):
        raise SynthDFBenchError("derived CSV does not contain the required five-column rows")
    return NormalizationResult(
        profile=AUTOPSY_SQLITE_TITLE_QUOTES,
        profile_version=PROFILE_VERSION,
        description=(
            "Derived CSV serialization: duplicated isolated unescaped quotation marks "
            "inside title fields; raw export remains unchanged."
        ),
        derived=derived,
        changes=tuple(changes),
    )


def normalize_export(profile: str, raw: bytes) -> NormalizationResult:
    if profile != AUTOPSY_SQLITE_TITLE_QUOTES:
        raise SynthDFBenchError(f"unknown export normalization profile: {profile}")
    return normalize_autopsy_sqlite_title_quotes(raw)
