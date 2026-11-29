"""Small deterministic FAT16 volume writer, not a general filesystem driver.

Produces a raw partition image with its boot sector at byte zero. There is no
MBR, OS installation, mounting, host timestamp copying, or random free space.
Long file names retain the application filename, including SQLite sidecars.
"""
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
import math
import re
import struct

BUILDER_VERSION = "fat16-python-1.0"
DEFAULT_IMAGE_PATH = (
    "/Users/Examiner/AppData/Local/Google/Chrome/User Data/Default/History"
)
SECTOR = 512
ROOT_ENTRIES = 512
LABEL = b"SYNTHDF    "


def normalise_image_path(value: str) -> str:
    """Accept absolute POSIX paths with portable BMP filename components."""
    if not isinstance(value, str) or not value.startswith("/") or "\\" in value:
        raise ValueError("Image paths must be absolute POSIX paths")
    parts = value[1:].split("/")
    if not 1 <= len(parts) <= 32:
        raise ValueError("Image path must have between 1 and 32 components")
    for part in parts:
        if (not part or part in (".", "..") or part.endswith((" ", "."))
                or len(part) > 255
                or any(ord(c) < 32 or ord(c) > 0xFFFF
                       or 0xD800 <= ord(c) <= 0xDFFF or c in '"*:<>?|'
                       for c in part)):
            raise ValueError(f"Unsupported FAT filename component: {part!r}")
    return "/" + "/".join(parts)


def geometry(size_mib: int) -> dict:
    if type(size_mib) is not int or not 8 <= size_mib <= 128:
        raise ValueError("Image size must be an integer between 8 and 128 MiB")
    sectors = size_mib * 1024 * 1024 // SECTOR
    root_sectors = ROOT_ENTRIES * 32 // SECTOR
    for spc in (1, 2, 4, 8, 16, 32, 64, 128):
        # Size for the maximum possible cluster count, then compute the actual
        # count. A few unused FAT entries are legal and avoid rounding cycles.
        upper = (sectors - 1 - root_sectors) // spc
        fat_sectors = math.ceil((upper + 2) * 2 / SECTOR)
        count = (sectors - 1 - 2 * fat_sectors - root_sectors) // spc
        if 4085 <= count <= 65518:
            return {"size_mib": size_mib, "sector_size": SECTOR,
                    "sectors_per_cluster": spc, "total_sectors": sectors,
                    "fat_sectors": fat_sectors, "cluster_count": count,
                    "root_sector": 1 + 2 * fat_sectors,
                    "data_sector": 1 + 2 * fat_sectors + root_sectors}
    raise ValueError("Image size cannot be represented by this FAT16 backend")


def _fat_date_time(timestamp: str) -> tuple[int, int]:
    try:
        date = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, TypeError) as error:
        raise ValueError("Filesystem timestamp must be YYYY-MM-DDTHH:MM:SSZ") from error
    if not 1980 <= date.year <= 2107 or date.second % 2:
        raise ValueError("FAT dates need years 1980..2107 and an even second")
    return ((date.year - 1980) << 9 | date.month << 5 | date.day,
            date.hour << 11 | date.minute << 5 | date.second // 2)


@dataclass
class _Node:
    name: str
    parent: "_Node | None" = None
    source: Path | None = None
    children: dict = field(default_factory=dict)
    alias: bytes = b""
    clusters: list[int] = field(default_factory=list)
    size: int = 0

    @property
    def directory(self):
        return self.source is None

    @property
    def first_cluster(self):
        return self.clusters[0] if self.clusters else 0


def _aliases(children: list[_Node]) -> None:
    used = set()
    for child in children:
        upper = child.name.upper()
        match = re.fullmatch(r"([A-Z0-9_~-]{1,8})(?:\.([A-Z0-9_~-]{1,3}))?", upper)
        candidate = None
        if match:
            candidate = (match[1].ljust(8) + (match[2] or "").ljust(3)).encode("ascii")
        if candidate is None or candidate in used:
            base, _, extension = upper.rpartition(".")
            if not base:
                base, extension = upper, ""
            base = re.sub(r"[^A-Z0-9_]", "_", base) or "FILE"
            extension = re.sub(r"[^A-Z0-9_]", "_", extension)[:3]
            number = 1
            while True:
                tail = "~" + str(number)
                candidate = (base[:8-len(tail)] + tail).ljust(8).encode("ascii")
                candidate += extension.ljust(3).encode("ascii")
                if candidate not in used:
                    break
                number += 1
        child.alias = candidate
        used.add(candidate)


def _lfn_entries(name: str, alias: bytes) -> bytes:
    checksum = 0
    for byte in alias:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 255
    units = list(struct.unpack("<" + "H" * len(name), name.encode("utf-16le")))
    count = math.ceil(len(units) / 13)
    if len(units) % 13:
        units.append(0)
    units += [0xFFFF] * (count * 13 - len(units))
    result = bytearray()
    positions = (1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30)
    for number in range(count, 0, -1):
        entry = bytearray(32)
        entry[0] = number | (0x40 if number == count else 0)
        entry[11] = 0x0F
        entry[13] = checksum
        for offset, unit in zip(positions, units[(number-1)*13:number*13]):
            struct.pack_into("<H", entry, offset, unit)
        result += entry
    return bytes(result)


def _short_entry(alias, attr, cluster, size, date, time):
    entry = bytearray(32)
    entry[:11] = alias
    entry[11] = attr
    struct.pack_into("<HHH", entry, 14, time, date, date)
    struct.pack_into("<HHHI", entry, 22, time, date, cluster, size)
    return bytes(entry)


def _children(node):
    return sorted(node.children.values(), key=lambda n: (n.name.casefold(), n.name))


def build_image(output: str | Path, files: dict[str, Path], *,
                size_mib: int = 16, volume_id: int = 0,
                timestamp: str = "2026-01-01T00:00:00Z") -> dict:
    """Copy exactly the provided files; never open a database through SQLite."""
    if not files:
        raise ValueError("An evidence image needs at least one file")
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"Image output already exists: {output}")
    geo = geometry(size_mib)
    date, time = _fat_date_time(timestamp)
    if type(volume_id) is not int or not 0 <= volume_id <= 0xFFFFFFFF:
        raise ValueError("Volume ID must be an unsigned 32-bit integer")
    root = _Node("")
    nodes = [root]
    image_files = {}
    for raw_path, source in sorted(files.items()):
        image_path = normalise_image_path(raw_path)
        source = Path(source)
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"Image source must be a regular file: {source}")
        node = root
        parts = PurePosixPath(image_path).parts[1:]
        for index, part in enumerate(parts):
            final = index == len(parts) - 1
            key = part.casefold()
            existing = node.children.get(key)
            if existing:
                if final or not existing.directory or existing.name != part:
                    raise ValueError(f"Conflicting FAT image path: {image_path}")
                node = existing
                continue
            child = _Node(part, parent=node, source=source if final else None)
            if final:
                child.size = source.stat().st_size
                if child.size > 0xFFFFFFFF:
                    raise ValueError("FAT16 file size limit exceeded")
                image_files[image_path] = child
            node.children[key] = child
            nodes.append(child)
            node = child
    cluster_bytes = SECTOR * geo["sectors_per_cluster"]
    for node in nodes:
        if node.directory:
            _aliases(_children(node))
    next_cluster = 2
    for node in nodes:
        if node.directory:
            slots = sum(math.ceil(len(n.name) / 13) + 1 for n in _children(node))
            if node is root:
                if slots + 2 > ROOT_ENTRIES:
                    raise ValueError("FAT16 root directory is full")
                continue
            required = math.ceil(((slots + 3) * 32) / cluster_bytes)
        else:
            required = math.ceil(node.size / cluster_bytes)
        node.clusters = list(range(next_cluster, next_cluster + required))
        next_cluster += required
    if next_cluster - 2 > geo["cluster_count"]:
        raise ValueError("Artifacts exceed image capacity; increase size_mib")
    fat = bytearray(geo["fat_sectors"] * SECTOR)
    struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)
    for node in nodes:
        for index, cluster in enumerate(node.clusters):
            following = node.clusters[index+1] if index+1 < len(node.clusters) else 0xFFFF
            struct.pack_into("<H", fat, cluster * 2, following)
    boot = bytearray(SECTOR)
    boot[:3] = b"\xEB\x3C\x90"
    boot[3:11] = b"SYNTHDF "
    struct.pack_into("<HBHBHHBHHHII", boot, 11, SECTOR,
                     geo["sectors_per_cluster"], 1, 2, ROOT_ENTRIES,
                     geo["total_sectors"] if geo["total_sectors"] < 65536 else 0,
                     0xF8, geo["fat_sectors"], 32, 64, 0,
                     geo["total_sectors"] if geo["total_sectors"] >= 65536 else 0)
    boot[36], boot[38] = 0x80, 0x29
    struct.pack_into("<I", boot, 39, volume_id)
    boot[43:54], boot[54:62] = LABEL, b"FAT16   "
    boot[62:66] = b"\xFA\xF4\xEB\xFD"  # No executable operating system.
    boot[510:512] = b"\x55\xAA"

    def directory_bytes(node):
        data = bytearray()
        if node is root:
            data += _short_entry(LABEL, 0x08, 0, 0, 0, 0)
        else:
            data += _short_entry(b".          ", 0x10, node.first_cluster, 0, date, time)
            data += _short_entry(b"..         ", 0x10,
                                 node.parent.first_cluster, 0, date, time)
        for child in _children(node):
            data += _lfn_entries(child.name, child.alias)
            data += _short_entry(child.alias, 0x10 if child.directory else 0x20,
                                 child.first_cluster, 0 if child.directory else child.size,
                                 date, time)
        return bytes(data) + bytes(32)

    # Explicit zero filling gives identical slack/free space on every host.
    with output.open("xb") as stream:
        zero = bytes(1024 * 1024)
        for _ in range(size_mib):
            stream.write(zero)
        stream.seek(0)
        stream.write(boot)
        stream.seek(SECTOR)
        stream.write(fat)
        stream.write(fat)
        stream.seek(geo["root_sector"] * SECTOR)
        stream.write(directory_bytes(root))
        for node in nodes[1:]:
            data = directory_bytes(node) if node.directory else None
            offset = (geo["data_sector"] * SECTOR
                      + (node.first_cluster - 2) * cluster_bytes)
            if not node.clusters:  # A zero-byte truncated artifact is valid.
                continue
            stream.seek(offset)
            if data is not None:
                stream.write(data)
            else:
                with node.source.open("rb") as source_stream:
                    remaining = node.size
                    while remaining:
                        block = source_stream.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError(f"Source changed while building: {node.source}")
                        stream.write(block)
                        remaining -= len(block)
                    if source_stream.read(1):
                        raise ValueError(f"Source grew while building: {node.source}")
    return {**geo, "filesystem": "FAT16", "format": "raw-partition",
            "partition_offset_sectors": 0, "volume_id": volume_id,
            "filesystem_timestamp_utc": timestamp, "volume_label": LABEL.decode().rstrip(),
            "files": [{"image_path": path, "size_bytes": node.size,
                       "first_cluster": node.first_cluster,
                       "cluster_count": len(node.clusters)}
                      for path, node in sorted(image_files.items())]}
