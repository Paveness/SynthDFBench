"""Inspect the on-disk structures independently of the builder implementation."""

import logging
import struct
from pathlib import Path

import pytest
from pydantic import ValidationError

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import ArtifactSet
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.fat16_image import Fat16ImageBuilder, Fat16ImageOptions


def read_image(path):
    """Small test-only FAT16 reader: BPB, VFAT entries and cluster chains."""
    with path.open("rb") as stream:
        mbr = stream.read(512)
        assert mbr[510:] == b"\x55\xaa"
        assert mbr[450] == 0x0E
        start, length = struct.unpack_from("<II", mbr, 454)
        assert start == 2048
        assert path.stat().st_size == (start + length) * 512
        stream.seek(start * 512)
        boot = stream.read(512)
        assert boot[510:] == b"\x55\xaa"
        assert boot[54:62] == b"FAT16   "
        bps, spc, reserved, fats, entries, total16, media, fat_sectors = struct.unpack_from("<HBHBHHBH", boot, 11)
        assert bps == 512 and fats == 2 and media == 0xF8
        assert struct.unpack_from("<I", boot, 28)[0] == start
        assert (total16 or struct.unpack_from("<I", boot, 32)[0]) == length
        root_sectors = (entries * 32 + bps - 1) // bps
        count = (length - reserved - fats * fat_sectors - root_sectors) // spc
        assert 4085 <= count < 65525  # Determine FAT type by cluster count.
        stream.seek((start + reserved) * bps)
        fat = stream.read(fat_sectors * bps)
        assert stream.read(len(fat)) == fat
        assert struct.unpack_from("<HH", fat) == (0xFFF8, 0xFFFF)
        assert len(fat) >= (count + 2) * 2
        root = stream.read(root_sectors * bps)
        data_start = (start + reserved + fats * fat_sectors + root_sectors) * bps
        result = {}
        pending = {}
        checksums = set()
        allocated = set()
        for offset in range(0, len(root), 32):
            entry = root[offset:offset + 32]
            if entry[0] == 0:
                break
            if entry[11] == 0x0F:
                order = entry[0] & 0x1F
                pending[order] = entry[1:11] + entry[14:26] + entry[28:32]
                checksums.add(entry[13])
                assert entry[12] == 0 and entry[26:28] == b"\0\0"
                continue
            if entry[11] == 0x08:
                continue
            assert entry[11] == 0x20
            checksum = 0
            for value in entry[:11]:
                checksum = (((checksum & 1) << 7) | (checksum >> 1)) + value
                checksum &= 0xFF
            assert checksums == {checksum}
            raw_name = b"".join(pending[number] for number in sorted(pending))
            name = raw_name.decode("utf-16le").split("\0")[0].rstrip("\uffff")
            pending = {}
            checksums = set()
            first = struct.unpack_from("<H", entry, 26)[0]
            size = struct.unpack_from("<I", entry, 28)[0]
            content = bytearray()
            cluster = first
            while cluster:
                assert 2 <= cluster < count + 2
                assert cluster not in allocated
                allocated.add(cluster)
                stream.seek(data_start + (cluster - 2) * spc * bps)
                content += stream.read(spc * bps)
                following = struct.unpack_from("<H", fat, cluster * 2)[0]
                if following >= 0xFFF8:
                    break
                cluster = following
            assert (size == 0 and first == 0) or len(content) - spc * bps < size <= len(content)
            result[name] = bytes(content[:size])
        return result


def build(tmp_path, payloads, *, size=16, output_name="output"):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    for name, data in payloads.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    output = tmp_path / output_name
    output.mkdir()
    bundle = ArtifactSet(format="sqlite", primary=next(iter(payloads)), files=list(payloads))
    result = Fat16ImageBuilder().build(
        PluginContext("CASE-FAT16", 42, output, logging.getLogger(__name__)),
        bundle, source, Fat16ImageOptions(volume_size_mib=size),
    )
    assert result.format == "raw-fat16"
    return output / result.primary


def test_exact_names_sidecars_empty_files_and_multicluster_payloads(tmp_path):
    payloads = {
        "History": b"SQLite format 3\0" + bytes(range(256)) * 101,
        "History-wal": bytes(range(256)) * 23,
        "History-shm": b"shared memory",
        "history.sqlite": b"different extension",
        "空白 database.sqlite": b"unicode filename",
        "thirteenchars": b"name exactly 13 chars",
        "empty.bin": b"",
        "F0000001.BIN": b"must not collide with another file's short alias",
    }
    image = build(tmp_path, payloads)
    assert read_image(image) == payloads
    assert {name: (tmp_path / "source" / name).read_bytes() for name in payloads} == payloads


def test_same_bundle_is_byte_identical_independent_of_order_and_context(tmp_path):
    one = build(tmp_path, {"b.sqlite": b"b" * 2000, "a-wal": b"a"}, output_name="one")
    two = build(tmp_path, {"a-wal": b"a", "b.sqlite": b"b" * 2000}, output_name="two")
    assert one.read_bytes() == two.read_bytes()


@pytest.mark.parametrize("size", [16, 32, 63, 64, 128, 256])
def test_volume_sizes_remain_fat16(tmp_path, size):
    assert read_image(build(tmp_path, {"History": b"record"}, size=size)) == {"History": b"record"}


@pytest.mark.parametrize("names, error", [
    ({"folder/history.sqlite": b"x"}, "root-level"),
    ({"History": b"x", "history": b"x"}, "ignoring case"),
    ({"emoji-😀.sqlite": b"x"}, "BMP Unicode"),
])
def test_unsupported_paths_and_ambiguous_names_are_explicit(tmp_path, names, error):
    with pytest.raises(SynthDFBenchError, match=error):
        build(tmp_path, names)
    assert not (tmp_path / "output" / "evidence.dd").exists()


def test_full_volume_fails_before_output_creation(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with (source / "large.sqlite").open("wb") as stream:
        stream.truncate(17 * 1024 * 1024)
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(SynthDFBenchError, match="capacity"):
        Fat16ImageBuilder().build(
            PluginContext("CASE-FAT16", 42, output, logging.getLogger(__name__)),
            ArtifactSet(format="sqlite", primary="large.sqlite", files=["large.sqlite"]),
            source, Fat16ImageOptions(volume_size_mib=16),
        )
    assert not (output / "evidence.dd").exists()


def test_root_directory_capacity_is_checked(tmp_path):
    # Each roughly 90-character VFAT name needs seven long entries plus its
    # short entry. Seventy files exceed 512 slots without long Windows paths.
    with pytest.raises(SynthDFBenchError, match="root directory capacity"):
        build(tmp_path, {f"{'a' * 80}-{index}.sqlite": b"x" for index in range(70)})
    assert not (tmp_path / "output" / "evidence.dd").exists()


@pytest.mark.parametrize("value", [15, 257, True, 32.0])
def test_options_are_bounded_strict_integers(value):
    with pytest.raises(ValidationError):
        Fat16ImageOptions(volume_size_mib=value)
