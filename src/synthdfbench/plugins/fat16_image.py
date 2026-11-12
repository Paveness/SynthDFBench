"""Deterministic, bounded FAT16 disk images without mounting or system writes.

This is an evidence packaging plugin, not a disk acquisition or recovery tool.
The image contains one MBR partition with all bundle files in its root directory.
"""

from __future__ import annotations

import math
import struct
from pathlib import Path

from pydantic import Field

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract
from ..storage import safe_file
from .base import ImageBuilder, PluginContext

SECTOR_SIZE = 512
PARTITION_LBA = 2048
ROOT_ENTRIES = 512
LABEL = b"SYNTHDF    "
FAT_DATE = (2025 - 1980) << 9 | 1 << 5 | 1  # 2025-01-01, midnight


class Fat16ImageOptions(Contract):
    volume_size_mib: int = Field(default=32, strict=True, ge=16, le=256)


def _layout(total_sectors: int) -> tuple[int, int, int]:
    """Return sectors/cluster, sectors/FAT and data cluster count.

    The FAT is conservatively sized from the volume's maximum possible cluster
    count; a slightly oversized FAT is legal and avoids circular rounding.
    Keep the cluster count away from FAT12/FAT32 classification boundaries.
    """
    for sectors_per_cluster in (1, 2, 4, 8, 16, 32, 64):
        fat_sectors = math.ceil((total_sectors // sectors_per_cluster + 2) * 2 / SECTOR_SIZE)
        data_sectors = total_sectors - 1 - 2 * fat_sectors - ROOT_ENTRIES * 32 // SECTOR_SIZE
        clusters = data_sectors // sectors_per_cluster
        if 4101 <= clusters <= 65508:
            return sectors_per_cluster, fat_sectors, clusters
    raise SynthDFBenchError("requested volume cannot be represented safely as FAT16")


def _checksum(short_name: bytes) -> int:
    value = 0
    for byte in short_name:
        value = (((value & 1) << 7) + (value >> 1) + byte) & 0xFF
    return value


def _long_entries(name: str, short_name: bytes) -> list[bytes]:
    units = [ord(character) for character in name]
    if not 1 <= len(units) <= 255 or any(
        0xD800 <= value <= 0xDFFF or value >= 0xFFFE or value < 32 for value in units
    ):
        raise SynthDFBenchError("fat16-image filenames require 1–255 BMP Unicode characters excluding surrogates and U+FFFE/U+FFFF")
    count = math.ceil(len(units) / 13)
    padded = units + ([0] + [0xFFFF] * (count * 13 - len(units) - 1) if len(units) % 13 else [])
    entries = []
    for ordinal in range(count, 0, -1):
        chunk = padded[(ordinal - 1) * 13:ordinal * 13]
        entry = bytearray(32)
        entry[0] = ordinal | (0x40 if ordinal == count else 0)
        entry[11] = 0x0F
        entry[13] = _checksum(short_name)
        struct.pack_into("<5H", entry, 1, *chunk[:5])
        struct.pack_into("<6H", entry, 14, *chunk[5:11])
        struct.pack_into("<2H", entry, 28, *chunk[11:])
        entries.append(bytes(entry))
    return entries


def _short_entry(short_name: bytes, first_cluster: int, size: int, *, attribute: int = 0x20) -> bytes:
    entry = bytearray(32)
    entry[:11] = short_name
    entry[11] = attribute
    # Creation, last-access and write dates are fixed; times are midnight.
    for offset in (16, 18, 24):
        struct.pack_into("<H", entry, offset, FAT_DATE)
    struct.pack_into("<H", entry, 26, first_cluster)
    struct.pack_into("<I", entry, 28, size)
    return bytes(entry)


class Fat16ImageBuilder(ImageBuilder):
    name = "fat16-image"
    version = "1.0.0"
    options_model = Fat16ImageOptions

    def build(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        options: Fat16ImageOptions,
    ) -> ArtifactSet:
        total_sectors = options.volume_size_mib * 1024 * 1024 // SECTOR_SIZE
        spc, fat_sectors, cluster_count = _layout(total_sectors)
        cluster_size = spc * SECTOR_SIZE
        names = sorted(source.files)
        if any("/" in name for name in names):
            raise SynthDFBenchError("fat16-image currently supports root-level artifact files only")
        if len({name.casefold() for name in names}) != len(names):
            raise SynthDFBenchError("fat16-image filenames must be unique ignoring case")

        files = []
        reserved_names = {name.casefold() for name in names}
        alias_number = 0
        root = bytearray(ROOT_ENTRIES * 32)
        root[:32] = _short_entry(LABEL, 0, 0, attribute=0x08)
        root_offset = 32
        next_cluster = 2
        fat = bytearray(fat_sectors * SECTOR_SIZE)
        struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)
        for name in names:
            path = safe_file(source_dir, name)
            size = path.stat().st_size
            if size > 0xFFFFFFFF:
                raise SynthDFBenchError("fat16-image files cannot exceed 4 GiB minus one byte")
            clusters = math.ceil(size / cluster_size)
            if next_cluster + clusters > cluster_count + 2:
                raise SynthDFBenchError("artifact bundle exceeds FAT16 volume capacity; increase volume_size_mib")
            while True:
                alias_number += 1
                short_base = f"F{alias_number:07d}"
                if f"{short_base}.BIN".casefold() not in reserved_names:
                    short_name = f"{short_base}BIN".encode("ascii")
                    break
            long_entries = _long_entries(name, short_name)
            entries = long_entries + [_short_entry(short_name, next_cluster if clusters else 0, size)]
            # Keep one zero entry as the directory end marker.
            if root_offset + len(entries) * 32 >= len(root):
                raise SynthDFBenchError("artifact filenames exceed the FAT16 root directory capacity")
            for entry in entries:
                root[root_offset:root_offset + 32] = entry
                root_offset += 32
            for cluster in range(next_cluster, next_cluster + clusters):
                following = cluster + 1 if cluster < next_cluster + clusters - 1 else 0xFFFF
                struct.pack_into("<H", fat, cluster * 2, following)
            files.append((path, size, next_cluster, clusters))
            next_cluster += clusters

        mbr = bytearray(SECTOR_SIZE)
        # CHS values are saturated; readers use the LBA start/length fields.
        struct.pack_into("<B3sB3sII", mbr, 446, 0, b"\xfe\xff\xff", 0x0E,
                         b"\xfe\xff\xff", PARTITION_LBA, total_sectors)
        mbr[510:512] = b"\x55\xaa"
        boot = bytearray(SECTOR_SIZE)
        boot[:11] = b"\xeb\x3c\x90SYNTHDF "
        struct.pack_into("<HBHBHHBHHHII", boot, 11,
                         SECTOR_SIZE, spc, 1, 2, ROOT_ENTRIES,
                         total_sectors if total_sectors <= 0xFFFF else 0,
                         0xF8, fat_sectors, 63, 255, PARTITION_LBA,
                         total_sectors if total_sectors > 0xFFFF else 0)
        boot[36] = 0x80
        boot[38] = 0x29
        struct.pack_into("<I", boot, 39, 0x53444642)
        boot[43:54] = LABEL
        boot[54:62] = b"FAT16   "
        boot[510:512] = b"\x55\xaa"
        partition_offset = PARTITION_LBA * SECTOR_SIZE
        data_offset = partition_offset + (1 + 2 * fat_sectors) * SECTOR_SIZE + len(root)
        image = ctx.work_dir / "evidence.dd"
        with image.open("xb") as output:
            output.truncate((PARTITION_LBA + total_sectors) * SECTOR_SIZE)
            output.write(mbr)
            output.seek(partition_offset)
            output.write(boot)
            output.write(fat)
            output.write(fat)
            output.write(root)
            for path, size, first_cluster, clusters in files:
                if not clusters:
                    continue
                output.seek(data_offset + (first_cluster - 2) * cluster_size)
                with path.open("rb") as input_stream:
                    # Files are checked again by the pipeline after image creation.
                    # Bound the copy so a changing source cannot overwrite metadata.
                    remaining = size
                    while remaining:
                        chunk = input_stream.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise SynthDFBenchError(f"source changed while building image: {path.name}")
                        output.write(chunk)
                        remaining -= len(chunk)
                    if input_stream.read(1):
                        raise SynthDFBenchError(f"source changed while building image: {path.name}")
        ctx.logger.info("packaged %s artifact files in %s MiB FAT16 partition", len(files), options.volume_size_mib)
        return ArtifactSet(format="raw-fat16", primary=image.name, files=[image.name])
