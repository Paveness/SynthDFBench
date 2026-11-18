"""Member 2 generators: Chrome downloads and Android SMS profiles."""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from pydantic import ValidationError

from synthdfbench.config import Settings, load_config
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins import android_sms, chrome_downloads
from synthdfbench.plugins.base import PluginContext
from synthdfbench.plugins.registry import default_registry
from synthdfbench.storage import sha256
from synthdfbench.validation import validate_case

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
PROFILES = (
    (chrome_downloads, chrome_downloads.ChromeDownloadsOptions, "downloads"),
    (android_sms, android_sms.AndroidSMSOptions, "sms"),
)


def generate(module, options_type, root: Path, seed: int = 7, **options):
    ctx = PluginContext("CASE-M2-TEST", seed, root, logging.getLogger("member2-test"))
    plugin = default_registry().resolve("generator", PluginSelection(name=module.GENERATOR))[0]
    return plugin.generate(ctx, options_type(**options))


def export_table(database: Path, table: str, output: Path) -> Path:
    with closing(sqlite3.connect(database)) as con, output.open("w", newline="", encoding="utf-8") as handle:
        cursor = con.execute(f"SELECT * FROM {table}")
        writer = csv.writer(handle)
        writer.writerow(column[0] for column in cursor.description)
        for row in cursor:
            writer.writerow("" if v is None else v.hex() if isinstance(v, bytes) else v for v in row)
    return output


class Member2GeneratorTests(unittest.TestCase):
    def test_registered_and_deterministic_per_seed(self):
        for module, options_type, _ in PROFILES:
            with self.subTest(module.GENERATOR), tempfile.TemporaryDirectory() as temp:
                roots = [Path(temp) / name for name in ("a", "b", "c")]
                for root in roots:
                    root.mkdir()
                first = generate(module, options_type, roots[0], records=120)
                second = generate(module, options_type, roots[1], records=120)
                other = generate(module, options_type, roots[2], seed=8, records=120)
                name = first.artifacts.primary
                self.assertEqual(name, module.FILENAME)
                self.assertEqual(sha256(roots[0] / name), sha256(roots[1] / name))
                self.assertEqual(first.ground_truth, second.ground_truth)
                self.assertNotEqual(sha256(roots[0] / name), sha256(roots[2] / name))
                self.assertEqual(len(first.ground_truth.records), 120)
                self.assertEqual(first.ground_truth.profile, module.PROFILE)

    def test_readback_detects_a_changed_value(self):
        for module, options_type, table in PROFILES:
            with self.subTest(module.GENERATOR), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                result = generate(module, options_type, root, records=30)
                database = root / result.artifacts.primary
                module.verify_database(database, result.ground_truth)
                column = "received_bytes" if table == "downloads" else "body"
                value = "received_bytes + 1" if table == "downloads" else "body || '!'"
                key = "id" if table == "downloads" else "_id"
                with closing(sqlite3.connect(database)) as con, con:
                    con.execute(f"UPDATE {table} SET {column} = {value} WHERE {key} = 3")
                with self.assertRaisesRegex(SynthDFBenchError, "readback disagrees"):
                    module.verify_database(database, result.ground_truth)

    def test_downloads_cover_states_redirects_and_uniquified_names(self):
        with tempfile.TemporaryDirectory() as temp:
            truth = generate(chrome_downloads, chrome_downloads.ChromeDownloadsOptions,
                             Path(temp), records=400).ground_truth
        fields = [record.fields for record in truth.records]
        self.assertEqual({f["state"] for f in fields}, {1, 2, 4})
        self.assertTrue(any(f["url_chain_length"] == 2 for f in fields))
        self.assertTrue(any(" (1)." in f["target_path"] for f in fields))
        for f in fields:
            complete = f["state"] == 1
            self.assertEqual(f["received_bytes"] == f["total_bytes"], complete)
            self.assertEqual(bool(f["hash"]), complete)
            self.assertLessEqual(f["start_time"], f["end_time"])
            if f["state"] == 4:
                self.assertTrue(f["current_path"].endswith(".crdownload"))

    def test_sms_threads_addresses_and_text_edge_cases(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = generate(android_sms, android_sms.AndroidSMSOptions, root, records=400, contacts=5)
            with closing(sqlite3.connect(root / android_sms.FILENAME)) as con:
                threads = con.execute("SELECT COUNT(*) FROM threads").fetchone()[0]
                addresses = dict(con.execute("SELECT _id, address FROM canonical_addresses"))
                locale = con.execute("SELECT locale FROM android_metadata").fetchone()[0]
        fields = [record.fields for record in result.ground_truth.records]
        self.assertEqual(threads, 5 + len(android_sms.SERVICES))
        self.assertEqual(locale, "en_US")
        self.assertTrue(all(addresses[f["thread_id"]] == f["address"] for f in fields))
        self.assertTrue(all((f["date_sent"] is None) == (f["type"] == 2) for f in fields))
        bodies = [f["body"] for f in fields]
        self.assertTrue(any("," in b for b in bodies) and any('"' in b for b in bodies))
        self.assertTrue(any(ord(ch) > 0xFFFF for b in bodies for ch in b))
        self.assertTrue(all("555" in f["address"] for f in fields if f["address"].startswith("+")))

    def test_options_are_bounded(self):
        with self.assertRaises(ValidationError):
            android_sms.AndroidSMSOptions(contacts=101)
        with self.assertRaises(ValidationError):
            chrome_downloads.ChromeDownloadsOptions(records=0)
        with self.assertRaises(ValidationError):
            chrome_downloads.ChromeDownloadsOptions(username="bad\\name")

    def test_example_configs_run_and_raw_exports_score_perfectly(self):
        for toml, options_json, table in (
            ("chrome-downloads.toml", "chrome-downloads-csv-options.json", "downloads"),
            ("android-sms.toml", "android-sms-csv-options.json", "sms"),
        ):
            with self.subTest(toml), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                settings = load_config(EXAMPLES / toml).model_copy(update={"output_dir": root / "cases"})
                case = generate_case(settings)
                manifest = validate_case(case)
                self.assertNotEqual(sha256(case / manifest.clean.primary), sha256(case / manifest.mutated.primary))
                clean = Settings(output_dir=root / "cases", run=RunConfig(
                    seed=settings.run.seed, generator=settings.run.generator))
                control = generate_case(clean)
                exported = export_table(control / validate_case(control).mutated.primary,
                                        table, root / f"{table}.csv")
                options = json.loads((EXAMPLES / options_json).read_text(encoding="utf-8"))
                report = evaluate_case(control, exported, evaluator=PluginSelection(
                    name="generic-csv", options=options))
                metrics = json.loads(report.read_text(encoding="utf-8"))["metrics"]
                self.assertEqual((metrics["false_positives"], metrics["false_negatives"], metrics["f1"]),
                                 (0, 0, 1.0))


if __name__ == "__main__":
    unittest.main()
