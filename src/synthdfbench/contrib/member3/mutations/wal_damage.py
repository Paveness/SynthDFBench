"""Inspect damaged WAL prefixes and discover historical table-leaf frame targets."""

import json
import struct
from dataclasses import dataclass
from pathlib import Path

from .base import SQLiteArtifact
from .partial_page_overwrite import OVERWRITE_LENGTH, discover_eligible_pages
from .wal import WALArtifact, WALFrame, WALPair, checksum, parse_wal


@dataclass(frozen=True)
class WALScan:
    artifact: WALArtifact
    stop_reason: str | None
    first_invalid_frame: int | None
    trailing_bytes: int

    @property
    def reader_frame_count(self) -> int:
        commits = self.artifact.commit_frames
        return commits[-1] if commits else 0

    @property
    def reader_prefix_size(self) -> int:
        return 32 + self.reader_frame_count * (24 + self.artifact.page_size)

    def report(self) -> dict:
        return {
            "physical_complete_frames": (len(self.artifact.data) - 32) // (24 + self.artifact.page_size),
            "valid_frames": len(self.artifact.frames),
            "valid_committed_transactions": len(self.artifact.commit_frames),
            "reader_frame_count": self.reader_frame_count,
            "reader_prefix_size": self.reader_prefix_size,
            "first_invalid_frame": self.first_invalid_frame,
            "stop_reason": self.stop_reason,
            "trailing_bytes": self.trailing_bytes,
        }


@dataclass(frozen=True)
class EligibleFrame:
    number: int
    table: str
    page_number: int
    cell_offsets: tuple[int, ...]


def scan_wal(data: bytes, expected_page_size: int | None = None) -> WALScan:
    """Stop at the first invalid frame, separately identify the last valid commit.

    A bad header remains fatal. Scanning a damaged suffix does not relax strict
    clean-input validation performed by parse_wal/read_wal_pair.
    """
    header = parse_wal(data[:32], expected_page_size)
    page_size, byteorder = header.page_size, header.checksum_byteorder
    frame_size = 24 + page_size
    state = checksum(data[:24], byteorder)
    salt = data[16:24]
    frames = []
    stop = None
    invalid = None
    for number, offset in enumerate(range(32, len(data), frame_size), 1):
        if len(data) - offset < frame_size:
            stop, invalid = "partial_frame", number
            break
        frame = data[offset:offset + 24]
        page, commit = struct.unpack(">II", frame[:8])
        if not 1 <= page <= 0xFFFFFFFE or commit > 0xFFFFFFFE:
            stop = "invalid_page_number_or_count"
        elif frame[8:16] != salt:
            stop = "salt_mismatch"
        else:
            next_state = checksum(frame[:8], byteorder, state)
            next_state = checksum(data[offset + 24:offset + frame_size], byteorder, next_state)
            if next_state != struct.unpack(">II", frame[16:24]):
                stop = "checksum_mismatch"
            else:
                state = next_state
        if stop:
            invalid = number
            break
        frames.append(WALFrame(number, page, commit, offset, offset + frame_size))
    if stop is None and frames and not frames[-1].commit_page_count:
        stop = "uncommitted_tail"
    artifact = WALArtifact(data, page_size, byteorder, tuple(frames))
    return WALScan(artifact, stop, invalid, (len(data) - 32) % frame_size)


def read_damaged_pair(path: str | Path) -> tuple[bytes, WALScan]:
    path = Path(path)
    if any(Path(str(path) + suffix).exists() for suffix in ("-shm", "-journal")):
        raise ValueError("Expected an offline pair without SHM or journal files.")
    database = path.read_bytes()
    if len(database) < 100 or database[:16] != b"SQLite format 3\x00" or database[18:20] != b"\x02\x02":
        raise ValueError("Expected a WAL-mode main database header.")
    encoded = int.from_bytes(database[16:18], "big")
    page_size = 65536 if encoded == 1 else encoded
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1) or len(database) % page_size:
        raise ValueError("Main database is not validly page aligned.")
    return database, scan_wal(Path(str(path) + "-wal").read_bytes(), page_size)


def committed_snapshots(pair: WALPair):
    """Replay a valid generation, yielding bytes at each committed transaction.

    Temporary snapshots use rollback read/write header flags so SQLite can
    inspect them in memory. These normalized bytes are never written as cases.
    """
    data = bytearray(pair.database)
    size = pair.wal.page_size
    bound = len(data) // size + len(pair.wal.frames)
    first = 1
    for frame in pair.wal.frames:
        if frame.page_number > bound or frame.commit_page_count > bound:
            raise ValueError("WAL page count exceeds the replayable acquired page population.")
        end = frame.page_number * size
        if len(data) < end:
            data.extend(b"\x00" * (end - len(data)))
        data[end - size:end] = pair.wal.data[frame.byte_offset + 24:frame.byte_end_exclusive]
        if frame.commit_page_count:
            del data[frame.commit_page_count * size:]
            snapshot = bytearray(data)
            snapshot[18:20] = b"\x01\x01"
            yield first, frame.number, SQLiteArtifact(bytes(snapshot), size, frame.commit_page_count)
            first = frame.number + 1


def discover_frame_targets(pair: WALPair) -> list[EligibleFrame]:
    targets = []
    size = pair.wal.page_size
    usable = size - pair.database[20]
    for first, last, snapshot in committed_snapshots(pair):
        owners = {page.number: page.table for page in discover_eligible_pages(snapshot)}
        for frame in pair.wal.frames[first - 1:last]:
            if frame.page_number not in owners:
                continue
            page = pair.wal.data[frame.byte_offset + 24:frame.byte_end_exclusive]
            if page[0] != 0x0D:
                continue
            count = int.from_bytes(page[3:5], "big")
            pointer_end = 8 + 2 * count
            content = int.from_bytes(page[5:7], "big") or 65536
            if not pointer_end <= content <= usable:
                raise ValueError("Invalid table-leaf frame cell content area.")
            offsets = [int.from_bytes(page[i:i + 2], "big") for i in range(8, pointer_end, 2)]
            if any(not content <= offset < usable for offset in offsets):
                raise ValueError("Invalid table-leaf frame cell pointer.")
            starts = tuple(sorted(offset for offset in offsets
                                  if offset + OVERWRITE_LENGTH <= usable
                                  and any(page[offset:offset + OVERWRITE_LENGTH])))
            if starts:
                targets.append(EligibleFrame(frame.number, owners[frame.page_number], frame.page_number, starts))
    return targets


def recompute_frame_checksums(data: bytearray, artifact: WALArtifact, first_frame: int) -> list[tuple[int, int, bytes, bytes]]:
    """Preserve header/salts/metadata; update only cumulative checksum fields."""
    changes = []
    state = checksum(data[:24], artifact.checksum_byteorder)
    for frame in artifact.frames:
        offset, end = frame.byte_offset, frame.byte_end_exclusive
        state = checksum(data[offset:offset + 8], artifact.checksum_byteorder, state)
        state = checksum(data[offset + 24:end], artifact.checksum_byteorder, state)
        if frame.number >= first_frame:
            before = bytes(data[offset + 16:offset + 24])
            after = struct.pack(">II", *state)
            data[offset + 16:offset + 24] = after
            if before != after:
                changes.append((frame.number, offset + 16, before, after))
    return changes


def write_case(output: Path, database: bytes, wal: bytes, report: dict) -> None:
    output.mkdir(parents=True, exist_ok=False)
    for name, data in (("corrupted.db", database), ("corrupted.db-wal", wal)):
        with (output / name).open("xb") as stream:
            stream.write(data)
    with (output / "mutation.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
