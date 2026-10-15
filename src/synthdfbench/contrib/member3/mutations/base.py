"""Shared validation and hashing for SQLite mutation operators."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path


@dataclass(frozen=True)
class SQLiteArtifact:
    data: bytes
    page_size: int
    page_count: int


def sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def validate_severity(value: str | float | Decimal) -> Decimal:
    """Use decimal arithmetic so page-count rounding is predictable."""
    try:
        severity = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Severity must be a number between 0 and 1.") from exc
    if not severity.is_finite() or not Decimal(0) <= severity <= Decimal(1):
        raise ValueError("Severity must be a finite number between 0 and 1.")
    return severity


def read_standalone_database(path: Path) -> SQLiteArtifact:
    """Read a closed, page-aligned SQLite database in DELETE journal mode.

    This checks file-format preconditions, not full database integrity.
    Run Member 2's clean-artifact verification before calling an operator.
    """
    for suffix in ("-wal", "-shm", "-journal"):
        if Path(str(path) + suffix).exists():
            raise ValueError(
                f"Found {path.name + suffix}. This operator requires a closed "
                "standalone database without journal/WAL sidecars."
            )

    data = path.read_bytes()
    if len(data) < 100 or data[:16] != b"SQLite format 3\x00":
        raise ValueError("Input does not have a valid SQLite database header.")
    if data[18:20] != b"\x01\x01":
        raise ValueError("This first operator requires DELETE journal mode, not WAL mode.")

    encoded_size = int.from_bytes(data[16:18], "big")
    page_size = 65536 if encoded_size == 1 else encoded_size
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1):
        raise ValueError("Input has an invalid SQLite page size.")
    if len(data) % page_size:
        raise ValueError("Input is already truncated: its size is not a whole number of pages.")

    return SQLiteArtifact(data, page_size, len(data) // page_size)
