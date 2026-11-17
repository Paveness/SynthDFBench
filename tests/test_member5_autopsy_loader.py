"""Native-source attribution must be unambiguous and retain WAL companions."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from synthdfbench.storage import sha256

spec = importlib.util.spec_from_file_location("member5_autopsy_loader", Path(__file__).resolve().parents[1] / "scripts/load_member5_autopsy.py")
loader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loader)


class AutopsyLoaderTests(unittest.TestCase):
    def test_official_concatenated_json_output_parses_all_object_ids(self):
        values = loader.json_stream('{"@dataSourceObjectId":"1"}\n {"@dataSourceObjectId":"42"}')
        self.assertEqual([item["@dataSourceObjectId"] for item in values], ["1", "42"])

    def test_same_bytes_at_different_paths_do_not_ambiguously_attribute_cases(self):
        with tempfile.TemporaryDirectory() as directory:
            a, b = Path(directory) / "CASE-A.dd", Path(directory) / "CASE-B.dd"
            a.write_bytes(b"same image bytes")
            b.write_bytes(b"same image bytes")
            inventory = [{"obj_id": 1, "image_path": str(a)}, {"obj_id": 2, "image_path": str(b)}]
            self.assertEqual(loader.find_source(inventory, [a])["obj_id"], 1)
            inventory.append({"obj_id": 3, "image_path": str(a)})
            with self.assertRaisesRegex(ValueError, "duplicate data sources"):
                loader.find_source(inventory, [a])

    def test_native_wal_inventory_must_include_the_exact_companion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case = root / "case"
            (case / "artifacts/mutated").mkdir(parents=True)
            (case / "artifacts/mutated/history.sqlite").write_bytes(b"main")
            (case / "artifacts/mutated/history.sqlite-wal").write_bytes(b"wal")
            image = root / "image.dd"
            image.write_bytes(b"raw FAT16 image placeholder")
            alias = root / "CASE-WAL.dd"
            alias.write_bytes(image.read_bytes())
            entry = {"image_sha256": sha256(image), "case_directory": str(case)}
            manifest = SimpleNamespace(mutated=SimpleNamespace(files=["artifacts/mutated/history.sqlite", "artifacts/mutated/history.sqlite-wal"]))
            native = {"image_path": str(alias), "files": [{"name": "history.sqlite", "size": 4}]}
            with self.assertRaisesRegex(ValueError, "SQLite artifact bundle"):
                loader.verify_mapping(native, entry, alias, manifest)
            native["files"].append({"name": "history.sqlite-wal", "size": 3})
            loader.verify_mapping(native, entry, alias, manifest)
            alias.write_bytes(b"changed image")
            with self.assertRaisesRegex(ValueError, "differs"):
                loader.verify_mapping(native, entry, alias, manifest)


if __name__ == "__main__":
    unittest.main()
