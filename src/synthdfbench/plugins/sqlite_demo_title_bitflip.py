"""Flip a title payload bit in sqlite-demo files while keeping SQL readable.

This is a deliberately narrow field-fidelity experiment, not generic SQLite
recovery. SQLite record encoding: https://www.sqlite.org/fileformat.html#record_format
No SQL writes are used; every changed byte is listed in the mutation log.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, MutationChange, Severity
from ..storage import safe_file
from .base import MutationResult, Mutator, PluginContext
from .sqlite_tail_truncate import inspect_standalone_sqlite


SELECT_ROWS = (
    "SELECT record_id, url, title, visit_count, visited_at "
    "FROM visits ORDER BY record_id COLLATE BINARY"
)
DEMO_SCHEMA = {
    ("table", "visits"), ("index", "sqlite_autoindex_visits_1"),
}
DEMO_COLUMNS = [
    ("record_id", "TEXT", 1), ("url", "TEXT", 0), ("title", "TEXT", 0),
    ("visit_count", "INTEGER", 0), ("visited_at", "TEXT", 0),
]


def read_demo_rows(path: Path) -> list[tuple]:
    """Read only; reject alternate schemas, title indexes and triggers."""
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        objects = set(connection.execute("SELECT type, name FROM sqlite_schema"))
        columns = [
            (row[1], row[2].upper(), row[5])
            for row in connection.execute("PRAGMA table_info(visits)")
        ]
        if objects != DEMO_SCHEMA or columns != DEMO_COLUMNS:
            raise SynthDFBenchError("title bit-flip supports only the sqlite-demo visits schema")
        if connection.execute("PRAGMA encoding").fetchone() != ("UTF-8",):
            raise SynthDFBenchError("title bit-flip requires UTF-8 SQLite encoding")
        return connection.execute(SELECT_ROWS).fetchall()
    except sqlite3.DatabaseError as exc:
        raise SynthDFBenchError(f"could not read sqlite-demo rows: {exc}") from exc
    finally:
        connection.close()


def row_encoding(row: tuple) -> tuple[bytes, int, list[int]]:
    """Expected record body, title offset in body, and serial types for a demo row.

Demo counts are 1..9: SQLite stores 1 in the serial type with no body bytes,
    and stores 2..9 in one byte. Titles are unindexed UTF-8 text.
"""
    record_id, url, title, count, visited_at = row
    if (
        not all(isinstance(value, str) for value in (record_id, url, title, visited_at))
        or type(count) is not int or not 1 <= count <= 9
        or not record_id.isascii() or not record_id.isdecimal()
        or title != f"Synthetic page {record_id}"
    ):
        raise SynthDFBenchError("title bit-flip requires original sqlite-demo row values")
    strings = [value.encode("utf-8") for value in (record_id, url, title, visited_at)]
    prefix = strings[0] + strings[1]
    integer_body = b"" if count == 1 else bytes([count])
    body = prefix + strings[2] + integer_body + strings[3]
    serials = [13 + 2 * len(value) for value in strings]
    serials.insert(3, 9 if count == 1 else 1)
    return body, len(prefix), serials


def read_varint(data: bytes, position: int, limit: int) -> tuple[int, int]:
    value = 0
    for index in range(9):
        if position >= limit:
            raise SynthDFBenchError("record varint exceeds its page or payload")
        byte = data[position]
        position += 1
        if index == 8:
            return (value << 8) | byte, position
        value = (value << 7) | (byte & 0x7f)
        if byte < 0x80:
            return value, position
    raise AssertionError("unreachable varint length")


def live_title_offsets(path: Path, data: bytes, rows: list[tuple], page_size: int) -> dict[str, int]:
    """Follow the live visits b-tree; ignore stale text in free space.

Only ordinary rowid tables with inline demo records are supported. Integrity
was checked already, and bounds/serial/body checks guard the physical patch.
"""
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        root_page = connection.execute(
            "SELECT rootpage FROM sqlite_schema WHERE type='table' AND name='visits'"
        ).fetchone()[0]
    finally:
        connection.close()
    expected = {row[0]: row_encoding(row) for row in rows}
    page_count = len(data) // page_size
    usable = page_size - data[20]
    pending = [root_page]
    visited = set()
    offsets = {}
    while pending:
        page = pending.pop()
        if page in visited or not 1 <= page <= page_count:
            raise SynthDFBenchError("invalid visits b-tree page reference")
        visited.add(page)
        base = (page - 1) * page_size
        end = base + usable
        header = base + (100 if page == 1 else 0)
        kind = data[header]
        if kind not in (0x05, 0x0d):
            raise SynthDFBenchError("title bit-flip requires an ordinary rowid table b-tree")
        cells = int.from_bytes(data[header + 3:header + 5], "big")
        pointers = header + (12 if kind == 0x05 else 8)
        if pointers + 2 * cells > end:
            raise SynthDFBenchError("cell pointer array exceeds its page")
        if kind == 0x05:
            pending.append(int.from_bytes(data[header + 8:header + 12], "big"))
        for index in range(cells):
            cell = base + int.from_bytes(data[pointers + 2 * index:pointers + 2 * index + 2], "big")
            if not pointers + 2 * cells <= cell < end:
                raise SynthDFBenchError("invalid visits cell offset")
            if kind == 0x05:
                if cell + 4 > end:
                    raise SynthDFBenchError("child page pointer exceeds its page")
                pending.append(int.from_bytes(data[cell:cell + 4], "big"))
                continue
            size, cursor = read_varint(data, cell, end)
            _, cursor = read_varint(data, cursor, end)  # Rowid is not modified.
            if size > usable - 35 or cursor + size > end:
                raise SynthDFBenchError("title bit-flip does not support overflow records")
            payload_end = cursor + size
            header_size, serial_cursor = read_varint(data, cursor, payload_end)
            header_end = cursor + header_size
            if not serial_cursor <= header_end <= payload_end:
                raise SynthDFBenchError("invalid record header size")
            serials = []
            while serial_cursor < header_end:
                serial, serial_cursor = read_varint(data, serial_cursor, header_end)
                serials.append(serial)
            if len(serials) != 5 or serials[0] < 13 or serials[0] % 2 == 0:
                raise SynthDFBenchError("unsupported demo record encoding")
            id_size = (serials[0] - 13) // 2
            record_id = data[header_end:header_end + id_size].decode("utf-8")
            encoding = expected.get(record_id)
            if encoding is None or record_id in offsets:
                raise SynthDFBenchError("unexpected or repeated record in visits b-tree")
            body, title_in_body, wanted_serials = encoding
            if serials != wanted_serials or data[header_end:payload_end] != body:
                raise SynthDFBenchError("physical record does not match the queried demo row")
            offsets[record_id] = header_end + title_in_body
    if offsets.keys() != expected.keys():
        raise SynthDFBenchError("could not locate every live visits record")
    return offsets


class SQLiteDemoTitleBitFlipMutator(Mutator):
    name = "sqlite-demo-title-bitflip"
    version = "1.0.0"

    def mutate(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        severity: float, options: BaseModel,
    ) -> MutationResult:
        severity = TypeAdapter(Severity).validate_python(severity)
        self.options_model.model_validate(options.model_dump())
        if source.format != "sqlite" or len(source.files) != 1:
            raise SynthDFBenchError(f"{self.name} requires exactly one standalone SQLite file")
        original = safe_file(source_dir, source.primary)
        layout = inspect_standalone_sqlite(original, plugin_name=self.name)
        rows = read_demo_rows(original)
        if not rows:
            raise SynthDFBenchError("title bit-flip requires at least one demo record")

        # 1. Resolve live cells before writing anything. A raw string search can
        # hit deleted/stale copies, or confuse page 1's title with page 10's.
        data = original.read_bytes()
        offsets = live_title_offsets(original, data, rows, layout.page_size)
        candidates = [(offsets[row[0]], row) for row in rows]
        if len({offset for offset, _ in candidates}) != len(rows):
            raise SynthDFBenchError("demo records do not have distinct title offsets")

        # 2. Seeded shuffle gives repeatable, nested selections as severity grows.
        changed_count = int(
            (Decimal(str(severity)) * len(rows)).to_integral_value(rounding=ROUND_CEILING)
        )
        ctx.rng().shuffle(candidates)
        chosen = sorted(candidates[:changed_count], key=lambda candidate: candidate[0])
        changed_ids = {row[0] for _, row in chosen}
        mutated = bytearray(data)
        changes = []
        for offset, row in chosen:
            # 3. S (0x53) XOR 0x01 becomes R (0x52). Text length, UTF-8 encoding,
            # SQLite headers, row IDs, page pointers and all indexes stay intact.
            mutated[offset] ^= 0x01
            changes.append(MutationChange(
                file=source.primary, operation="bit-flip", offset=offset, length=1,
                details={
                    "table": "visits", "record_id": row[0], "field": "title",
                    "before_hex": "53", "after_hex": "52", "xor_mask_hex": "01",
                    "original_value": row[2], "mutated_value": "R" + row[2][1:],
                },
            ))

        # 4. Exclusively create a separate copy; never edit existing evidence.
        destination = ctx.work_dir.joinpath(*source.primary.split("/"))
        if (
            not destination.resolve().is_relative_to(ctx.work_dir.resolve())
            or destination.resolve() == original.resolve()
        ):
            raise SynthDFBenchError("mutation output must be a separate file inside its work directory")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(mutated)

        # 5. Publication requires both structural integrity and exact row-level
        # agreement with the intended mutation, including every unchanged field.
        inspect_standalone_sqlite(destination, plugin_name=self.name)
        expected = [
            (row[0], row[1], "R" + row[2][1:], row[3], row[4])
            if row[0] in changed_ids else row
            for row in rows
        ]
        if read_demo_rows(destination) != expected:
            raise SynthDFBenchError("title bit-flip output differs from the intended row changes")
        ctx.logger.info("title bit-flip changed=%s total=%s integrity_check=ok", changed_count, len(rows))
        return MutationResult(
            artifacts=source, changes=changes,
            notes=(
                f"Flipped one title payload bit in {changed_count} of {len(rows)} records; "
                "all rows remain queryable. Severity is the fraction of records changed, "
                "rounded upward. This measures field fidelity to the original ground truth, "
                "not recovery from an unreadable database."
            ),
        )
