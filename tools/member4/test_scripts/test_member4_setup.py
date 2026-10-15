"""Fresh-checkout and repeated-run tests for the Member 4 setup automation."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def clean_checkout():
    temporary_root = PROJECT_ROOT / "work" / "member4_setup_tests"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="checkout with spaces-", dir=temporary_root) as name:
        root = Path(name)
        for folder in ("case_repository", "hashing", "image_builder", "manifest",
                       "reproducibility", "fixtures", "examples", "test_scripts"):
            shutil.copytree(PROJECT_ROOT / folder, root / folder,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for file in ("bootstrap_member4.py", "setup_member4.cmd", "member4.py"):
            shutil.copyfile(PROJECT_ROOT / file, root / file)
        yield root


def run_setup(root, *arguments):
    environment = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH"):
        environment.pop(name, None)
    environment["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, str(root / "bootstrap_member4.py"), *arguments],
        cwd=root.parent, env=environment, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120)


class Member4SetupTests(unittest.TestCase):
    def test_fresh_checkout_and_repeat_without_existing_datasets(self):
        with clean_checkout() as root:
            self.assertFalse((root / "work").exists())
            self.assertFalse((root / ".venv-member4").exists())
            first = run_setup(root, "--skip-tests")
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            latest = root / "work/member4_setup/latest.json"
            original = json.loads(latest.read_text(encoding="utf-8"))
            self.assertEqual(original["status"], "success")
            self.assertEqual(original["environment"]["status"], "created")
            self.assertEqual(original["steps"], {
                "environment": "passed", "tests": "skipped", "demo": "passed"})
            self.assertEqual(original["demo"]["source"], "bundled-smoke-fixture")
            self.assertEqual(original["demo"]["record_count"], 2)
            self.assertTrue(original["demo"]["byte_identical"])
            environment_config = root / ".venv-member4/pyvenv.cfg"
            first_mtime = environment_config.stat().st_mtime_ns
            second = run_setup(root, "--skip-tests")
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            repeated = json.loads(latest.read_text(encoding="utf-8"))
            self.assertEqual(repeated["environment"]["status"], "reused")
            self.assertEqual(environment_config.stat().st_mtime_ns, first_mtime)
            self.assertEqual(original["demo"]["case_id"], repeated["demo"]["case_id"])
            self.assertEqual(original["demo"]["image_sha256"], repeated["demo"]["image_sha256"])
            self.assertNotEqual(original["run_id"], repeated["run_id"])
            self.assertNotEqual(original["demo"]["reproduced_path"],
                                repeated["demo"]["reproduced_path"])
            self.assertTrue(Path(original["demo"]["reproduced_path"]).is_dir())
            self.assertTrue(Path(repeated["demo"]["reproduced_path"]).is_dir())
            self.assertEqual(len(list((root / "cases").glob("CASE-*"))), 1)

    def test_broken_copied_environment_preserved_and_rebuilt(self):
        with clean_checkout() as root:
            environment = root / ".venv-member4"
            environment.mkdir()
            (environment / "pyvenv.cfg").write_text("home = Z:/missing/python\n", encoding="utf-8")
            marker = b"Keep this copied environment's files"
            (environment / "preserve-me.txt").write_bytes(marker)
            completed = run_setup(root, "--setup-only")
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            report = json.loads((root / "work/member4_setup/latest.json").read_text(encoding="utf-8"))
            self.assertEqual(report["environment"]["status"], "rebuilt")
            backup = Path(report["environment"]["backup"])
            self.assertEqual(backup.parent, root)
            self.assertEqual((backup / "preserve-me.txt").read_bytes(), marker)
            self.assertEqual(report["steps"]["demo"], "skipped")
            self.assertFalse((root / "cases").exists())

    def test_missing_supplied_inputs_report_failure(self):
        with clean_checkout() as root:
            completed = run_setup(root, "--skip-tests", "--input-dir", "missing inputs")
            self.assertNotEqual(completed.returncode, 0)
            report = json.loads((root / "work/member4_setup/latest.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["steps"]["demo"], "failed")
            self.assertIn("Command failed", report["error"])
            log = Path(report["project"]) / "work/member4_setup" / report["run_id"] / "demo.log"
            self.assertIn("both clean.db and ground_truth.json", log.read_text(encoding="utf-8"))
            self.assertFalse((root / "cases").exists())


if __name__ == "__main__":
    unittest.main()
