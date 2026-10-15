"""Run from the project folder: python -m unittest test_scripts.test_member4 -v."""
from pathlib import Path
from contextlib import closing
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import unittest

from case_repository import CaseRepository, CaseIntegrityError
from hashing import file_sha256
from image_builder import DEFAULT_IMAGE_PATH, build_image
from image_builder.fat16 import geometry
from manifest import canonical_json, load_json
from reproducibility import reproduce_case


def independent_fat_extract(image: Path) -> dict[str, bytes]:
    """Read BPB, FAT chains and VFAT names without using builder helpers."""
    raw = image.read_bytes()
    if raw[510:512] != b"\x55\xaa":
        raise AssertionError("Missing boot signature")
    bps = struct.unpack_from("<H", raw, 11)[0]
    spc = raw[13]
    reserved = struct.unpack_from("<H", raw, 14)[0]
    fats = raw[16]
    root_entries = struct.unpack_from("<H", raw, 17)[0]
    fat_size = struct.unpack_from("<H", raw, 22)[0]
    fat_start = reserved * bps
    fat_end = fat_start + fat_size * bps
    assert raw[fat_start:fat_end] == raw[fat_end:fat_end+fat_size*bps]
    root_start = (reserved + fats * fat_size) * bps
    data_start = root_start + root_entries * 32
    cluster_bytes = bps * spc
    result = {}

    def chain(first):
        content = bytearray()
        seen = set()
        while first >= 2 and first < 0xFFF8:
            if first in seen:
                raise AssertionError("FAT cluster cycle")
            seen.add(first)
            offset = data_start + (first - 2) * cluster_bytes
            content += raw[offset:offset+cluster_bytes]
            first = struct.unpack_from("<H", raw, fat_start + first * 2)[0]
        return content

    def directory(data, prefix):
        names = {}
        for offset in range(0, len(data), 32):
            entry = data[offset:offset+32]
            if not entry or entry[0] == 0:
                return
            if entry[0] == 0xE5:
                names = {}
                continue
            if entry[11] == 0x0F:
                if entry[0] & 0x40:
                    names = {}
                number = entry[0] & 0x1F
                fragment = entry[1:11] + entry[14:26] + entry[28:32]
                names[number] = fragment
                continue
            short = entry[:8].decode("ascii").rstrip()
            extension = entry[8:11].decode("ascii").rstrip()
            name = short + ("." + extension if extension else "")
            if names:
                joined = b"".join(names[key] for key in sorted(names))
                units = struct.unpack("<" + "H" * (len(joined)//2), joined)
                name = "".join(chr(unit) for unit in units if unit not in (0, 0xFFFF))
            names = {}
            if entry[11] & 8 or name in (".", ".."):
                continue
            path = prefix + "/" + name
            first = struct.unpack_from("<H", entry, 26)[0]
            if entry[11] & 0x10:
                directory(chain(first), path)
            else:
                size = struct.unpack_from("<I", entry, 28)[0]
                result[path] = bytes(chain(first)[:size])
    directory(raw[root_start:data_start], "")
    return result


class Member4Tests(unittest.TestCase):
    def setUp(self):
        # Explicit workspace location also works on restricted Windows runners.
        test_root = Path(__file__).resolve().parents[1] / "work" / "member4_tests"
        test_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="run-", dir=test_root)
        self.root = Path(self.temp.name)
        self.clean = self.root / "clean.db"
        with closing(sqlite3.connect(self.clean)) as connection:
            with connection:
                connection.execute("CREATE TABLE evidence(id INTEGER PRIMARY KEY, value TEXT)")
                connection.execute("INSERT INTO evidence VALUES(1, 'independent fixture')")
        self.corrupted = self.root / "corrupted.db"
        self.corrupted.write_bytes(self.clean.read_bytes()[:-512])
        self.gt = self.root / "ground_truth.json"
        self.gt.write_bytes(canonical_json(
            {"schema_version": "1.0", "artifact_type": "sqlite", "profile": "chrome-history",
             "db_filename": "History", "seed": 12345, "record_count": 1,
             "records": [{"record_id": 1, "value": "independent fixture"}]}))
        self.mutation = self.root / "mutation.json"
        self.log = {"operator": "fixture-truncation", "severity": 0.0625, "seed": 42,
                    "original_sha256": file_sha256(self.clean),
                    "mutated_sha256": file_sha256(self.corrupted),
                    "description": "Test fixture only, not a Member 3 mutation implementation"}
        self.mutation.write_bytes(canonical_json(self.log))
        self.repo = CaseRepository(self.root / "cases")

    def tearDown(self):
        self.temp.cleanup()

    def build(self, **kwargs):
        return self.repo.create_case(self.clean, self.corrupted, self.gt, self.mutation,
                                     generator_version="fixture-1", mutation_version="fixture-1",
                                     **kwargs)

    def test_exact_embedding_and_reference_separation(self):
        path = self.build()
        files = independent_fat_extract(path / "evidence.raw")
        self.assertEqual(files, {DEFAULT_IMAGE_PATH: self.corrupted.read_bytes()})
        self.assertEqual((path / "artifacts/clean.db").read_bytes(), self.clean.read_bytes())
        self.assertEqual((path / "ground_truth.json").read_bytes(), self.gt.read_bytes())
        self.assertEqual((path / "mutation.json").read_bytes(), self.mutation.read_bytes())
        manifest = self.repo.verify(path.name)
        self.assertEqual(manifest["recipe"]["seed"], 12345)
        self.assertEqual(manifest["recipe"]["mutation_seed"], 42)
        self.assertEqual(len(manifest["files"]), 5)

    def test_rebuild_is_byte_identical(self):
        original = self.build()
        rebuilt = reproduce_case(self.repo, original.name,
                                 CaseRepository(self.root / "rebuilt"))
        original_files = {p.relative_to(original) for p in original.rglob("*") if p.is_file()}
        rebuilt_files = {p.relative_to(rebuilt) for p in rebuilt.rglob("*") if p.is_file()}
        self.assertEqual(original_files, rebuilt_files)
        for relative in original_files:
            self.assertEqual(file_sha256(original / relative), file_sha256(rebuilt / relative))

    def test_same_inputs_reuse_case_and_ignore_host_mtime(self):
        first = self.build()
        os.utime(self.corrupted, (978307200, 978307200))
        second = self.build()
        self.assertEqual(first, second)
        other = CaseRepository(self.root / "second")
        reproduced = other.create_case(self.clean, self.corrupted, self.gt, self.mutation,
                                       generator_version="fixture-1", mutation_version="fixture-1")
        self.assertEqual(file_sha256(first / "evidence.raw"), file_sha256(reproduced / "evidence.raw"))
        self.assertEqual(len(self.repo.list_cases()), 1)
        self.assertFalse(list(self.repo.root.glob(".building-*")))

    def test_changed_version_or_mutation_seed_changes_identity(self):
        first = self.build()
        other = self.repo.create_case(self.clean, self.corrupted, self.gt, self.mutation,
                                      generator_version="fixture-2", mutation_version="fixture-1")
        self.assertNotEqual(first.name, other.name)
        self.log["seed"] = 43
        self.mutation.write_bytes(canonical_json(self.log))
        third = self.build()
        self.assertNotEqual(first.name, third.name)

    def test_sidecar_bytes_and_exact_case_preserved(self):
        sidecar = self.root / "truncated.wal"
        sidecar.write_bytes(bytes(range(256)) * 3)
        shm = self.root / "shared-memory"
        shm.write_bytes(b"opaque shared memory fixture")
        path = self.build(corrupted_sidecars={"History-wal": sidecar, "History-shm": shm},
                          clean_sidecars={"History-wal": sidecar})
        files = independent_fat_extract(path / "evidence.raw")
        self.assertEqual(files[DEFAULT_IMAGE_PATH + "-wal"], sidecar.read_bytes())
        self.assertEqual(files[DEFAULT_IMAGE_PATH + "-shm"], shm.read_bytes())
        self.assertEqual(len(files), 3)
        self.assertTrue((path / "artifacts/clean_sidecars/History-wal").exists())
        self.repo.verify(path.name)

    def test_zero_byte_truncated_artifact(self):
        self.corrupted.write_bytes(b"")
        self.log["severity"] = 1.0
        self.log["mutated_sha256"] = file_sha256(self.corrupted)
        self.mutation.write_bytes(canonical_json(self.log))
        path = self.build()
        self.assertEqual(independent_fat_extract(path / "evidence.raw")[DEFAULT_IMAGE_PATH], b"")

    def test_detect_tampering_and_refuse_overwrite(self):
        path = self.build()
        with (path / "evidence.raw").open("r+b") as stream:
            stream.seek(-1, 2)
            stream.write(b"\x01")
        with self.assertRaises(CaseIntegrityError):
            self.repo.verify(path.name)
        with self.assertRaises(CaseIntegrityError):
            self.build()

    def test_detect_missing_extra_manifest_and_checksum_changes(self):
        for change in ("missing", "extra", "manifest", "checksum"):
            with self.subTest(change=change):
                repo = CaseRepository(self.root / change)
                path = repo.create_case(self.clean, self.corrupted, self.gt, self.mutation,
                                        generator_version="fixture-1", mutation_version="fixture-1")
                if change == "missing":
                    (path / "ground_truth.json").unlink()
                elif change == "extra":
                    (path / "answers.txt").write_text("unexpected")
                elif change == "manifest":
                    value = load_json(path / "manifest.json")
                    value["recipe"]["seed"] = 999
                    (path / "manifest.json").write_bytes(canonical_json(value))
                else:
                    (path / "checksums.sha256").write_bytes(b"")
                with self.assertRaises(CaseIntegrityError):
                    repo.verify(path.name)

    def test_reject_bad_metadata_and_paths(self):
        for options in ({"seed": 999}, {"mutation_seed": 999},
                        {"image_path": "/../../History"},
                        {"image_path": "/folder/Other.db"},
                        {"size_mib": 1}, {"timestamp": "2026-01-01T00:00:01Z"},
                        {"corrupted_sidecars": {"../History-wal": self.clean}},
                        {"corrupted_sidecars": {"History": self.clean}}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.build(**options)
        for identifier in ("../case", "CASE-SQLITE-123", "C:\\case"):
            with self.assertRaises(ValueError):
                self.repo.case_path(identifier)
        self.assertFalse(list(self.repo.root.glob("CASE-*")))

    def test_wrong_mutation_hash_rejected(self):
        self.log["mutated_sha256"] = "0" * 64
        self.mutation.write_bytes(canonical_json(self.log))
        with self.assertRaises(ValueError):
            self.build()

    def test_duplicate_json_keys_rejected(self):
        self.mutation.write_bytes(b'{"operator":"x","operator":"y","severity":0,"seed":42}')
        with self.assertRaises(ValueError):
            self.build()

    def test_capacity_failure_publishes_no_case(self):
        self.corrupted.write_bytes(bytes(9 * 1024 * 1024))
        self.log["mutated_sha256"] = file_sha256(self.corrupted)
        self.mutation.write_bytes(canonical_json(self.log))
        with self.assertRaises(ValueError):
            self.build(size_mib=8)
        self.assertEqual(self.repo.list_cases(), [])
        self.assertFalse(list(self.repo.root.glob(".building-*")))

    def test_valid_fat16_geometry_across_sizes(self):
        for size in (8, 16, 32, 64, 128):
            geo = geometry(size)
            self.assertGreaterEqual(geo["cluster_count"], 4085)
            self.assertLess(geo["cluster_count"], 65525)
            self.assertGreaterEqual(geo["fat_sectors"] * 512,
                                    (geo["cluster_count"] + 2) * 2)

    def test_directory_growth_and_long_name_boundaries(self):
        paths = {}
        for length in (13, 26, 255):
            paths["/nested/" + "x" * length] = self.corrupted
        for index in range(30):
            paths[f"/nested/another long filename {index}.db"] = self.clean
        output = self.root / "directory-growth.raw"
        build_image(output, paths, size_mib=8)
        extracted = independent_fat_extract(output)
        self.assertEqual(set(extracted), set(paths))
        for name, source in paths.items():
            self.assertEqual(extracted[name], source.read_bytes())

    def test_external_7zip_fat_parser_when_available(self):
        executable = shutil.which("7z") or (
            "C:/Program Files/7-Zip/7z.exe" if Path("C:/Program Files/7-Zip/7z.exe").exists() else None)
        if executable is None:
            self.skipTest("7-Zip not installed; external interoperability check unavailable")
        wal = self.root / "input.wal"
        wal.write_bytes(b"opaque WAL bytes")
        path = self.build(corrupted_sidecars={"History-wal": wal})
        extracted = self.root / "external-extract"
        completed = subprocess.run(
            [executable, "x", "-tFAT", str(path / "evidence.raw"), f"-o{extracted}", "-y"],
            capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        history = extracted / DEFAULT_IMAGE_PATH.lstrip("/")
        self.assertEqual(history.read_bytes(), self.corrupted.read_bytes())
        self.assertEqual(history.with_name("History-wal").read_bytes(), wal.read_bytes())


if __name__ == "__main__":
    unittest.main()
