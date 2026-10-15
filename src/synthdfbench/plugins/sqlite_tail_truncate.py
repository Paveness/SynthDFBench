"""A controlled missing-tail fault for standalone SQLite database files.

SQLite format reference: https://www.sqlite.org/fileformat.html
The first page and all retained bytes remain unchanged. Header counts are
deliberately not repaired: this creates an inconsistent database copy.
"""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from pathlib import Path

from pydantic import BaseModel, TypeAdapter

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, MutationChange, Severity
from ..storage import safe_file
from .base import MutationResult, Mutator, PluginContext


@dataclass(frozen=True)
class SQLiteLayout:
    page_size: int
    page_count: int
    size_bytes: int


def inspect_standalone_sqlite(
    path: Path, *, plugin_name: str = "sqlite-tail-truncate",
) -> SQLiteLayout:
    """Read and check the clean input without opening it for writes."""
    # A main database alone may not contain the current committed state in WAL
    # mode. Reject even unlisted adjacent sidecars instead of silently ignoring them.
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise SynthDFBenchError(
                f"{plugin_name} requires a standalone database; found {sidecar.name}"
            )

    with path.open("rb") as stream:
        header = stream.read(100)
    if len(header) != 100 or header[:16] != b"SQLite format 3\x00":
        raise SynthDFBenchError("input does not have a complete SQLite database header")
    encoded_size = int.from_bytes(header[16:18], "big")
    page_size = 65536 if encoded_size == 1 else encoded_size
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1):
        raise SynthDFBenchError("SQLite header contains an invalid page size")
    if header[18:20] != b"\x01\x01":
        raise SynthDFBenchError(
            f"{plugin_name} supports rollback-mode databases only; WAL mode is unsupported"
        )
    size_bytes = path.stat().st_size
    if size_bytes < page_size or size_bytes % page_size:
        raise SynthDFBenchError("clean SQLite file must contain a whole number of pages")
    page_count = size_bytes // page_size
    declared_pages = int.from_bytes(header[28:32], "big")
    if declared_pages and header[24:28] == header[92:96] and declared_pages != page_count:
        raise SynthDFBenchError("clean SQLite header page count disagrees with its file size")

    # immutable=1 is appropriate only for a closed, static input, as required
    # by this plugin. It prevents journal/recovery activity during this check.
    connection = None
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        findings = connection.execute("PRAGMA integrity_check").fetchall()
        if findings != [("ok",)]:
            raise SynthDFBenchError("clean SQLite database failed integrity_check")
    except sqlite3.DatabaseError as exc:
        raise SynthDFBenchError(f"clean SQLite database failed integrity_check: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()
    return SQLiteLayout(page_size, page_count, size_bytes)


def pages_to_remove(page_count: int, severity: float) -> int:
    """Severity is a fraction of all pages except page 1; round upward."""
    severity = TypeAdapter(Severity).validate_python(severity)
    if page_count < 1:
        raise SynthDFBenchError("a SQLite database must have at least one page")
    eligible_pages = page_count - 1
    if severity > 0 and eligible_pages == 0:
        raise SynthDFBenchError("positive truncation needs at least two SQLite pages")
    # Decimal avoids float artifacts such as ceil(0.07 * 100) becoming 8.
    return int(
        (Decimal(str(severity)) * eligible_pages).to_integral_value(rounding=ROUND_CEILING)
    )


class SQLiteTailTruncationMutator(Mutator):
    name = "sqlite-tail-truncate"
    version = "1.0.0"

    def mutate(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        severity: float, options: BaseModel,
    ) -> MutationResult:
        # Step 1: make the supported input explicit, before writing any output.
        severity = TypeAdapter(Severity).validate_python(severity)
        self.options_model.model_validate(options.model_dump())
        if source.format != "sqlite" or len(source.files) != 1:
            raise SynthDFBenchError(
                "sqlite-tail-truncate requires exactly one standalone SQLite file"
            )
        original = safe_file(source_dir, source.primary)
        layout = inspect_standalone_sqlite(original)

        # Step 2: choose a whole-page tail range; page 1 is always retained.
        removed_pages = pages_to_remove(layout.page_count, severity)
        retained_pages = layout.page_count - removed_pages
        new_size = retained_pages * layout.page_size
        removed_bytes = layout.size_bytes - new_size

        # Step 3: create a new copy exclusively, then truncate only that copy.
        destination = ctx.work_dir.joinpath(*source.primary.split("/"))
        if (
            not destination.resolve().is_relative_to(ctx.work_dir.resolve())
            or destination.resolve() == original.resolve()
        ):
            raise SynthDFBenchError("mutation output must be a separate file inside its work directory")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with original.open("rb") as reader, destination.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            writer.truncate(new_size)

        # Step 4: describe the exact removed range in ORIGINAL file coordinates.
        changes = []
        if removed_pages:
            changes.append(MutationChange(
                file=source.primary,
                operation="truncate",
                offset=new_size,
                length=removed_bytes,
                details={
                    "page_size_bytes": layout.page_size,
                    "original_size_bytes": layout.size_bytes,
                    "new_size_bytes": new_size,
                    "original_page_count": layout.page_count,
                    "remaining_page_count": retained_pages,
                    "eligible_pages": layout.page_count - 1,
                    "removed_pages": removed_pages,
                    "first_removed_page": retained_pages + 1,
                    "last_removed_page": layout.page_count,
                    "actual_fraction_of_eligible_pages": removed_pages / (layout.page_count - 1),
                    "selection": "contiguous pages at end of file",
                    "rounding": "ceil(severity * (original_page_count - 1))",
                    "header_updated": False,
                },
            ))
        ctx.logger.info(
            "sqlite-tail-truncate pages=%s page_size=%s removed_pages=%s removed_bytes=%s",
            layout.page_count, layout.page_size, removed_pages, removed_bytes,
        )
        return MutationResult(
            artifacts=source,
            changes=changes,
            notes=(
                f"Removed {removed_pages} of {layout.page_count - 1} eligible tail pages "
                f"({removed_bytes} bytes); retained page 1 and its original header. "
                "Severity is a page fraction, not a record-loss estimate. "
                "Tail selection is deterministic and does not use the mutation seed."
            ),
        )

