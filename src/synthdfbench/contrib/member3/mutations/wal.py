"""Strict SQLite WAL parsing and acquired database/WAL pair validation.

Only a single fully valid WAL generation with a committed tail is supported.
Stale reset tails, partial frames and uncommitted tails are deliberately rejected.
"""

import struct
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WALFrame:
    number: int
    page_number: int
    commit_page_count: int
    byte_offset: int
    byte_end_exclusive: int


@dataclass(frozen=True)
class WALArtifact:
    data: bytes
    page_size: int
    checksum_byteorder: str
    frames: tuple[WALFrame, ...]

    @property
    def commit_frames(self) -> tuple[int, ...]:
        return tuple(frame.number for frame in self.frames if frame.commit_page_count)


@dataclass(frozen=True)
class WALPair:
    database: bytes
    wal: WALArtifact


def checksum(data: bytes, byteorder: str, state: tuple[int, int] = (0, 0)) -> tuple[int, int]:
    """SQLite's cumulative checksum, with unsigned 32-bit arithmetic."""
    if byteorder not in ("little", "big") or len(data) % 8:
        raise ValueError("WAL checksums require a byte order and a multiple of 8 bytes.")
    first, second = state
    for x, y in struct.iter_unpack("<II" if byteorder == "little" else ">II", data):
        first = (first + x + second) & 0xFFFFFFFF
        second = (second + y + first) & 0xFFFFFFFF
    return first, second


def parse_wal(data: bytes, expected_page_size: int | None = None) -> WALArtifact:
    if len(data) < 32:
        raise ValueError("WAL is shorter than its 32-byte header.")
    magic, version, page_size = struct.unpack(">III", data[:12])
    if magic not in (0x377F0682, 0x377F0683):
        raise ValueError("Invalid SQLite WAL magic number.")
    if version != 3007000:
        raise ValueError("Unsupported SQLite WAL format version.")
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1):
        raise ValueError("Invalid WAL page size.")
    if expected_page_size is not None and page_size != expected_page_size:
        raise ValueError("Main database and WAL page sizes differ.")
    frame_size = 24 + page_size
    if (len(data) - 32) % frame_size:
        raise ValueError("WAL ends in a partial frame.")
    byteorder = "little" if magic == 0x377F0682 else "big"
    state = checksum(data[:24], byteorder)
    if state != struct.unpack(">II", data[24:32]):
        raise ValueError("WAL header checksum is invalid.")
    salt = data[16:24]
    frames = []
    for number, offset in enumerate(range(32, len(data), frame_size), 1):
        header = data[offset:offset + 24]
        page_number, commit_pages = struct.unpack(">II", header[:8])
        if not 1 <= page_number <= 0xFFFFFFFE or commit_pages > 0xFFFFFFFE:
            raise ValueError(f"WAL frame {number} has an invalid page number/count.")
        if header[8:16] != salt:
            raise ValueError(f"WAL frame {number} has mismatched salts (possibly a stale tail).")
        state = checksum(header[:8], byteorder, state)
        state = checksum(data[offset + 24:offset + frame_size], byteorder, state)
        if state != struct.unpack(">II", header[16:24]):
            raise ValueError(f"WAL frame {number} checksum is invalid.")
        frames.append(WALFrame(number, page_number, commit_pages, offset, offset + frame_size))
    if frames and not frames[-1].commit_page_count:
        raise ValueError("WAL ends in an uncommitted transaction; this operator requires a committed tail.")
    return WALArtifact(data, page_size, byteorder, tuple(frames))


def read_wal_pair(database_path: str | Path) -> WALPair:
    """Read an offline pair without letting SQLite touch the evidence files.

    Absence of SHM is a precondition, not proof that no other process is using
    the pair. Callers must supply a quiescent, acquired snapshot.
    """
    path = Path(database_path)
    for suffix in ("-shm", "-journal"):
        if Path(str(path) + suffix).exists():
            raise ValueError("Expected an offline database/WAL snapshot without SHM or journal files.")
    database = path.read_bytes()
    if len(database) < 100 or database[:16] != b"SQLite format 3\x00":
        raise ValueError("Invalid main database header.")
    if database[18:20] != b"\x02\x02":
        raise ValueError("Main database must have WAL-mode read/write headers.")
    encoded_size = int.from_bytes(database[16:18], "big")
    page_size = 65536 if encoded_size == 1 else encoded_size
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1) or len(database) % page_size:
        raise ValueError("Main database has an invalid page size or is not page aligned.")
    wal = parse_wal(Path(str(path) + "-wal").read_bytes(), page_size)
    return WALPair(database, wal)


def canonicalize_wal(artifact: WALArtifact, salt: bytes, byteorder: str = "little") -> bytes:
    """Make a deterministic synthetic fixture; never canonicalize acquired evidence.

    The page data and commit markers are unchanged. The header sequence is set
    to zero, salts replaced, and every checksum recomputed in the chosen order.
    """
    if len(salt) != 8 or byteorder not in ("little", "big"):
        raise ValueError("Expected an 8-byte salt and little/big checksum byte order.")
    data = bytearray(artifact.data)
    data[:4] = struct.pack(">I", 0x377F0682 if byteorder == "little" else 0x377F0683)
    data[12:16] = b"\x00" * 4
    data[16:24] = salt
    state = checksum(data[:24], byteorder)
    data[24:32] = struct.pack(">II", *state)
    for frame in artifact.frames:
        offset, end = frame.byte_offset, frame.byte_end_exclusive
        data[offset + 8:offset + 16] = salt
        state = checksum(data[offset:offset + 8], byteorder, state)
        state = checksum(data[offset + 24:end], byteorder, state)
        data[offset + 16:offset + 24] = struct.pack(">II", *state)
    result = bytes(data)
    parse_wal(result, artifact.page_size)
    return result
