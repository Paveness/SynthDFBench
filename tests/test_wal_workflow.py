"""Independent checks for the bounded WAL committed-prefix workflow.

CSV files made here are synthetic test observations. They are not Autopsy runs.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from synthdfbench.config import Settings
from synthdfbench.doctor import runtime_status
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import EvaluationReport, Metrics, PluginIdentity, PluginSelection, RunConfig
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reports import collect_experiment_report
from synthdfbench.storage import checksum_text, inventory, sha256, write_json
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run
from synthdfbench.validation import validate_case
from synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history import from_chrome_time, to_chrome_time
from synthdfbench.contrib.member3.mutations.wal import parse_wal
from synthdfbench.wal_expectations import validate_expected_results


def _test_temp_root() -> Path:
    """Use an explicit short temp path when needed by Windows SQLite URI tests."""
    configured = os.environ.get("SYNTHDFBENCH_TEST_TMP")
    candidate = Path(configured) if configured else Path(tempfile.gettempdir())
    if any(character in str(candidate) for character in "#?%") or len(str(candidate)) > 80:
        candidate = Path.cwd()
    if not candidate.is_dir():
        raise RuntimeError(f"test temporary root does not exist: {candidate}")
    return candidate


def wal_run() -> RunConfig:
    return RunConfig(
        seed=12345,
        generator=PluginSelection(name="sqlite-chrome-wal", options={"records": 20, "transactions": 10}),
        mutator=PluginSelection(name="sqlite-wal-tail-truncate"),
        image_builder=PluginSelection(name="zip-bundle"),
    )


def csv_rows(path: Path, rows: list[dict]) -> None:
    fields = ["id", "url", "title", "visit_count", "last_visit_time"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            writer.writerow({
                "id": row["record_id"], "url": row["url"], "title": row["title"],
                "visit_count": row["visit_count"],
                "last_visit_time": to_chrome_time(stamp.astimezone(timezone.utc)),
            })


class WalWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="sdfb-wal-", dir=_test_temp_root())
        cls.root = Path(cls.temp.name).resolve()
        cls.registry = default_registry()
        cls.experiment = generate_experiment(
            wal_run(), cls.root / "experiments", severities=[0.5],
            experiment_id="EXP-WAL-INDEPENDENT", registry=cls.registry,
        )
        cls.manifest = validate_experiment(cls.experiment)
        cls.control, cls.partial = [cls.experiment / item.case_path for item in cls.manifest.cases]
        cls.expected_cache = {
            cls.control: validate_expected_results(cls.control),
            cls.partial: validate_expected_results(cls.partial),
        }

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def expected(self, case: Path):
        # This helper verifies the saved contract; it never reads an exported CSV.
        return self.expected_cache.get(case) or validate_expected_results(case)

    def test_expected_rows_replay_known_ledger_and_match_disposable_sqlite_pair(self):
        for case, expected_retained in ((self.control, 10), (self.partial, 5)):
            with self.subTest(case=case.name):
                manifest = validate_case(case)
                expected = self.expected(case)
                data = expected.model_dump(mode="json")
                self.assertEqual(data["task_id"], "SQLITE-WAL-URLS-001")
                self.assertEqual(data["derivation_id"], "wal-committed-prefix-v1")
                self.assertEqual(data["total_commits"], 10)
                self.assertEqual(data["retained_commits"], expected_retained)
                self.assertEqual(data["case_id"], manifest.case_id)
                self.assertEqual(data["original_truth_sha256"], sha256(case / "ground_truth.json"))

                clean_wal = case / next(path for path in manifest.clean.files if path.endswith("-wal"))
                changed_wal = case / next(path for path in manifest.mutated.files if path.endswith("-wal"))
                clean_db = case / next(path for path in manifest.clean.files if path.endswith("history.sqlite"))
                changed_db = case / next(path for path in manifest.mutated.files if path.endswith("history.sqlite"))
                clean_bytes, changed_bytes = clean_wal.read_bytes(), changed_wal.read_bytes()
                self.assertEqual(changed_bytes, clean_bytes[:len(changed_bytes)])
                self.assertEqual(len(parse_wal(changed_bytes, 4096).commit_frames), expected_retained)
                self.assertEqual(sha256(clean_db), sha256(changed_db))

                # Independently replay the declared updates over the pre-damage semantic facts.
                baseline = {row["record_id"]: row for row in data["baseline_records"]}
                replayed = {key: dict(value) for key, value in baseline.items()}
                for transaction in data["transactions"][:expected_retained]:
                    record_id = transaction["record_id"]
                    self.assertEqual(replayed[record_id]["title"], transaction["old_title"])
                    replayed[record_id]["title"] = transaction["new_title"]
                expected_rows = [replayed[key] for key in sorted(replayed)]
                self.assertEqual(data["expected_records"], expected_rows)
                self.assertEqual(len(expected_rows), 20)

                # SQLite readback is only a cross-check. Work on copied files so the
                # preserved case DB/WAL pair is never opened by SQLite.
                with tempfile.TemporaryDirectory(prefix="wal-sqlite-readback-") as scratch:
                    scratch = Path(scratch)
                    db = scratch / "history.sqlite"
                    shutil.copyfile(changed_db, db)
                    shutil.copyfile(changed_wal, Path(str(db) + "-wal"))
                    with closing(sqlite3.connect(db)) as connection:
                        actual = connection.execute(
                            "SELECT id,url,title,visit_count,last_visit_time FROM urls ORDER BY id"
                        ).fetchall()
                    self.assertEqual(len(actual), 20)
                    self.assertEqual(
                        [(row[0], row[1], row[2], row[3]) for row in actual],
                        [(row["record_id"], row["url"], row["title"], row["visit_count"])
                         for row in expected_rows],
                    )
                    self.assertEqual(
                        [from_chrome_time(row[4]).strftime("%Y-%m-%dT%H:%M:%S") for row in actual],
                        [row["timestamp"] for row in expected_rows],
                    )

                self.assertNotIn("expected_results.json", manifest.clean.files)
                self.assertNotIn("expected_results.json", manifest.mutated.files)
                with zipfile.ZipFile(case / manifest.evidence.primary) as archive:
                    self.assertEqual(archive.namelist(), ["history.sqlite", "history.sqlite-wal"])
                    self.assertNotIn("expected_results.json", archive.namelist())

        # Full severity retains the valid WAL header and reverts every known title update.
        from synthdfbench.pipeline import generate_case
        full_config = wal_run().model_copy(update={"severity": 1.0})
        full_case = generate_case(Settings(output_dir=self.root / "full", run=full_config),
                                  case_id="CASE-WAL-FULL", registry=self.registry)
        full_manifest = validate_case(full_case)
        full_expected = self.expected(full_case)
        full_wal = full_case / next(path for path in full_manifest.mutated.files if path.endswith("-wal"))
        self.assertEqual(full_wal.stat().st_size, 32)
        self.assertEqual(full_expected.retained_commits, 0)
        self.assertEqual(full_expected.expected_records, full_expected.baseline_records)

    def test_evaluator_uses_case_specific_committed_state_and_rejects_stale_truth(self):
        control_expected = self.expected(self.control).model_dump(mode="json")["expected_records"]
        control_csv = self.root / "synthetic-control.csv"
        csv_rows(control_csv, control_expected)
        control_report = evaluate_case(
            self.control, control_csv,
            evaluator=PluginSelection(name="sqlite-wal-urls-csv"), registry=self.registry,
        )
        control_metrics = json.loads(control_report.read_text(encoding="utf-8"))["metrics"]
        self.assertEqual((control_metrics["true_positives"], control_metrics["false_positives"],
                          control_metrics["false_negatives"]), (20, 0, 0))

        expected = self.expected(self.partial).model_dump(mode="json")["expected_records"]
        correct_csv = self.root / "synthetic-committed-prefix.csv"
        csv_rows(correct_csv, expected)
        correct_report = evaluate_case(
            self.partial, correct_csv,
            evaluator=PluginSelection(name="sqlite-wal-urls-csv"), registry=self.registry,
        )
        report = json.loads(correct_report.read_text(encoding="utf-8"))
        self.assertEqual(report["metrics"]["true_positives"], 20)
        self.assertEqual(report["metrics"]["false_positives"], 0)
        self.assertEqual(report["metrics"]["false_negatives"], 0)
        self.assertEqual(report["expected_results"]["task_id"], "SQLITE-WAL-URLS-001")
        self.assertEqual(report["expected_results"]["sha256"], sha256(self.partial / "expected_results.json"))

        # A full-truth export has ten post-update titles; five belong to removed commits.
        original = json.loads((self.partial / "ground_truth.json").read_text(encoding="utf-8"))
        originals = {row["record_id"]: row["fields"] for row in original["records"]}
        stale_rows = [dict(row, title=originals[str(row["record_id"])]["title"]) for row in expected]
        stale_csv = self.root / "synthetic-stale-full-truth.csv"
        csv_rows(stale_csv, stale_rows)
        stale_report = evaluate_case(
            self.partial, stale_csv,
            evaluator=PluginSelection(name="sqlite-wal-urls-csv"), registry=self.registry,
        )
        stale_metrics = json.loads(stale_report.read_text(encoding="utf-8"))["metrics"]
        self.assertEqual((stale_metrics["true_positives"], stale_metrics["false_positives"],
                          stale_metrics["false_negatives"]), (15, 5, 5))

        # Query only a disposable copy of the main database. It supplies the
        # negative-control observation, while the expected rows remain ledger-derived.
        manifest = validate_case(self.partial)
        database_path = self.partial / next(
            name for name in manifest.mutated.files if name.endswith("history.sqlite")
        )
        with tempfile.TemporaryDirectory(prefix="wal-db-only-query-", dir=self.root) as scratch:
            db = Path(scratch) / "history.sqlite"
            shutil.copyfile(database_path, db)
            with closing(sqlite3.connect(db)) as connection:
                db_rows = connection.execute(
                    "SELECT id,url,title,visit_count,last_visit_time FROM urls ORDER BY id"
                ).fetchall()
        db_only_rows = [
            {"record_id": ident, "url": url, "title": title, "visit_count": count,
             "timestamp": from_chrome_time(last_visit_time).strftime("%Y-%m-%dT%H:%M:%S")}
            for ident, url, title, count, last_visit_time in db_rows
        ]
        db_only_csv = self.root / "synthetic-db-only.csv"
        csv_rows(db_only_csv, db_only_rows)
        db_only_report = evaluate_case(
            self.partial, db_only_csv,
            evaluator=PluginSelection(name="sqlite-wal-urls-csv"), registry=self.registry,
        )
        db_only_metrics = json.loads(db_only_report.read_text(encoding="utf-8"))["metrics"]
        self.assertEqual((db_only_metrics["true_positives"], db_only_metrics["false_positives"],
                          db_only_metrics["false_negatives"]), (15, 5, 5))

        with self.assertRaises((SynthDFBenchError, ValueError)):
            evaluate_case(self.partial, correct_csv, registry=self.registry)

    def test_positive_rounding_zero_fails_without_publishing_case(self):
        output = self.root / "rounded-zero-cases"
        with self.assertRaises((SynthDFBenchError, ValueError)):
            from synthdfbench.pipeline import generate_case
            from synthdfbench.config import Settings
            generate_case(
                Settings(output_dir=output, run=RunConfig(
                    seed=12345, severity=0.01,
                    generator=wal_run().generator, mutator=wal_run().mutator,
                    image_builder=wal_run().image_builder,
                )), case_id="CASE-WAL-ROUNDED-ZERO", registry=self.registry,
            )
        self.assertFalse((output / "CASE-WAL-ROUNDED-ZERO").exists())

    def test_cli_generates_and_validates_wal_under_uri_sensitive_paths(self):
        # Both generators can exercise SQLite paths using transaction truncation.
        for recipe, mutator in (
            ("sqlite-wal", "sqlite-wal-tail-truncate"),
            ("chrome-wal", "member3-wal-tail-truncation"),
        ):
            with self.subTest(recipe=recipe):
                self._assert_cli_wal_path(recipe, mutator)

    def test_cli_wal_payload_overwrite_under_uri_sensitive_paths(self):
        status = runtime_status()
        if not (status["sqlite_dbstat"] and status["sqlite_deserialize"]):
            self.skipTest("WAL payload overwrite requires working SQLite DBSTAT and deserialize")
        self._assert_cli_wal_path("chrome-wal", "member3-wal-payload-overwrite")

    def _assert_cli_wal_path(self, recipe: str, mutator: str) -> None:
        examples = Path(__file__).resolve().parents[1] / "examples"
        before = set(self.root.iterdir())
        with tempfile.TemporaryDirectory(prefix="uri #%25 ", dir=self.root) as folder:
            special = Path(folder)
            scratch = special / "scratch"
            scratch.mkdir()
            output = special / "output"
            env = dict(os.environ, TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch))
            experiment_id = "EXP-WAL-PATH"
            result = subprocess.run(
                [sys.executable, "-m", "synthdfbench", "experiment",
                 "--config", str(examples / f"{recipe}.toml"), "--mutator", mutator,
                 "--output-dir", str(output), "--experiment-id", experiment_id, "--severities", "0.5"],
                cwd=special, env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            experiment = output / experiment_id
            self.assertEqual(Path(result.stdout.strip()), experiment)
            validation = subprocess.run(
                [sys.executable, "-m", "synthdfbench", "validate-experiment", str(experiment)],
                cwd=special, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(validation.returncode, 0, validation.stderr)
            manifest = validate_experiment(experiment)
            self.assertEqual(manifest.plugins.mutator.name, mutator)
            self.assertEqual([item.role for item in manifest.cases], ["control", "corrupted"])
            for item in manifest.cases:
                case = experiment / item.case_path
                case_manifest = validate_case(case)
                clean_wal = case_manifest.clean.primary + "-wal"
                mutated_wal = case_manifest.mutated.primary + "-wal"
                self.assertIn(clean_wal, case_manifest.clean.files)
                self.assertIn(mutated_wal, case_manifest.mutated.files)
                wal_unchanged = sha256(case / clean_wal) == sha256(case / mutated_wal)
                self.assertEqual(wal_unchanged, item.role == "control", item.case_id)
            self.assertEqual(list(scratch.iterdir()), [])
            self.assertEqual(set(special.iterdir()), {scratch, output})
            self.assertEqual(set(self.root.iterdir()), before | {special})

    def test_rehashed_wrong_expectation_task_ledger_count_case_or_digest_is_rejected(self):
        tamperers = (
            ("wrong task", lambda data: data.update(task_id="OTHER-TASK")),
            ("wrong ledger", lambda data: data.update(transactions=[])),
            ("wrong commit count", lambda data: data.update(total_commits=9)),
            ("wrong case", lambda data: data.update(case_id="CASE-OTHER")),
            ("wrong pair digest", lambda data: data["clean_pair"].update(database_sha256="0" * 64)),
        )
        for label, tamper in tamperers:
            with self.subTest(tamper=label):
                case = self.experiment / self.manifest.cases[1].case_path
                expected_path = case / "expected_results.json"
                original = expected_path.read_bytes()
                manifest_path = case / "manifest.json"
                manifest_original = manifest_path.read_bytes()
                checksum_path = case / "checksums.sha256"
                checksum_original = checksum_path.read_bytes()
                try:
                    document = json.loads(original)
                    tamper(document)
                    write_json(expected_path, document, overwrite=True)
                    manifest_doc = json.loads(manifest_path.read_text(encoding="utf-8"))
                    for item in manifest_doc["files"]:
                        if item["path"] == "expected_results.json":
                            item["sha256"] = sha256(expected_path)
                            item["size_bytes"] = expected_path.stat().st_size
                    write_json(manifest_path, manifest_doc, overwrite=True)
                    (case / "checksums.sha256").write_text(
                        checksum_text(inventory(case, [item["path"] for item in manifest_doc["files"]]),
                                      sha256(manifest_path)), encoding="utf-8", newline="\n",
                    )
                    with self.assertRaises((SynthDFBenchError, ValueError)):
                        validate_case(case)
                finally:
                    expected_path.write_bytes(original)
                    manifest_path.write_bytes(manifest_original)
                    checksum_path.write_bytes(checksum_original)
                    # The restored original inventory and checksum bytes are unchanged.

    def test_record_run_validation_and_report_bind_each_case_expectation(self):
        observation = RunObservation(
            tool=ToolDetails(name="Synthetic test fixture", version="0.1", settings={}),
            status="success",
        )
        run_root = self.root / "recorded-runs"
        csv_by_case = {}
        run_dirs = []
        for case, run_id in ((self.control, "RUN-WAL-CONTROL"), (self.partial, "RUN-WAL-PARTIAL")):
            rows = self.expected(case).expected_records
            export = self.root / f"{run_id}.csv"
            csv_rows(export, [row.model_dump(mode="json") for row in rows])
            csv_by_case[case] = export
            run_dir = record_tool_run(
                case, observation, results_path=export, evaluate=True,
                evaluator=PluginSelection(name="sqlite-wal-urls-csv"),
                output_dir=run_root, run_id=run_id, registry=self.registry,
            )
            recorded = validate_tool_run(run_dir, case_dir=case, experiment_dir=self.experiment)
            self.assertEqual(recorded.metrics.true_positives, 20)
            self.assertEqual(recorded.metrics.false_positives, 0)
            self.assertEqual(recorded.metrics.false_negatives, 0)
            run_dirs.append(run_dir)

        from synthdfbench.reports import collect_experiment_report
        report = collect_experiment_report(self.experiment, runs_dir=run_root)
        rows = {row.case_id: row for row in report.rows}
        control_id = self.manifest.cases[0].case_id
        partial_id = self.manifest.cases[1].case_id
        self.assertEqual(rows[control_id].comparison, "matched_control")
        self.assertEqual(rows[partial_id].comparison, "matched_control")
        control_ref = rows[control_id].evaluation.expected_results
        partial_ref = rows[partial_id].evaluation.expected_results
        self.assertEqual(control_ref.task_id, "SQLITE-WAL-URLS-001")
        self.assertEqual(partial_ref.task_id, "SQLITE-WAL-URLS-001")
        self.assertNotEqual(control_ref.sha256, partial_ref.sha256)

        # Importing a score for the same case/export with a stale expectation digest
        # must fail before a run directory is published.
        scored_report_path = run_dirs[1] / "evaluation.json"
        stale_reference = json.loads(scored_report_path.read_text(encoding="utf-8"))
        stale_reference["expected_results"]["sha256"] = "0" * 64
        stale_reference_path = self.root / "stale-expectation-report.json"
        stale_reference_path.write_text(json.dumps(stale_reference), encoding="utf-8")
        rejected_runs = self.root / "rejected-stale-runs"
        with self.assertRaises(SynthDFBenchError):
            record_tool_run(
                self.partial, observation, results_path=csv_by_case[self.partial],
                evaluation_path=stale_reference_path, output_dir=rejected_runs,
                run_id="RUN-WAL-STALE-REF", registry=self.registry,
            )
        self.assertFalse((rejected_runs / "RUN-WAL-STALE-REF").exists())

        actual_report = rows[partial_id].evaluation
        forged = actual_report.model_copy(update={
            "metrics": Metrics.from_counts(1, 0, 0),
            "diagnostics": {**actual_report.diagnostics, "wal_task": {
                **actual_report.diagnostics["wal_task"], "outcome": "fail"}},
        })
        forged_path = self.root / "forged-wal-score.json"
        write_json(forged_path, forged)
        forged_runs = self.root / "rejected-forged-runs"
        with self.assertRaises(SynthDFBenchError):
            record_tool_run(
                self.partial, observation, results_path=csv_by_case[self.partial],
                evaluation_path=forged_path, output_dir=forged_runs,
                run_id="RUN-WAL-FORGED-IMPORT", registry=self.registry,
            )
        self.assertFalse((forged_runs / "RUN-WAL-FORGED-IMPORT").exists())

        # A legacy score against original full truth is not an evaluation of the
        # committed-prefix task, even when case, export and original-truth hashes match.
        original = json.loads((self.partial / "ground_truth.json").read_text(encoding="utf-8"))
        originals = {item["record_id"]: item["fields"] for item in original["records"]}
        partial_expected = self.expected(self.partial).expected_records
        full_csv = self.root / "legacy-full-truth.csv"
        csv_rows(full_csv, [
            {**row.model_dump(mode="json"), "title": originals[str(row.record_id)]["title"]}
            for row in partial_expected
        ])
        legacy = EvaluationReport(
            schema_version="1.0", case_id=self.manifest.cases[1].case_id,
            created_at=datetime.now(timezone.utc),
            evaluator=PluginIdentity(name="demo-csv", version="1.0.0"), parameters={},
            results_name=full_csv.name, results_sha256=sha256(full_csv),
            ground_truth_sha256=sha256(self.partial / "ground_truth.json"),
            matching_policy="legacy demo-csv against original full truth",
            metrics=Metrics.from_counts(20, 0, 0),
        )
        legacy_path = self.root / "legacy-original-truth-evaluation.json"
        write_json(legacy_path, legacy)
        legacy_runs = self.root / "rejected-legacy-runs"
        with self.assertRaises(SynthDFBenchError):
            record_tool_run(
                self.partial, observation, results_path=full_csv,
                evaluation_path=legacy_path, output_dir=legacy_runs,
                run_id="RUN-WAL-LEGACY", registry=self.registry,
            )
        self.assertFalse((legacy_runs / "RUN-WAL-LEGACY").exists())

        # Even a self-consistent run.json and captured-file hash cannot make a
        # forged metric valid when validate-run recomputes the WAL task result.
        archived_report_path = run_dirs[1] / "evaluation.json"
        write_json(archived_report_path, forged, overwrite=True)
        run_path = run_dirs[1] / "run.json"
        run_data = json.loads(run_path.read_text(encoding="utf-8"))
        run_data["evaluation"]["sha256"] = sha256(archived_report_path)
        run_data["evaluation"]["size_bytes"] = archived_report_path.stat().st_size
        run_data["metrics"] = forged.metrics.model_dump(mode="json")
        write_json(run_path, run_data, overwrite=True)
        (run_dirs[1] / "run.sha256").write_text(
            f"{sha256(run_path)}  run.json\n", encoding="utf-8", newline="\n",
        )
        with self.assertRaises(SynthDFBenchError):
            validate_tool_run(run_dirs[1], case_dir=self.partial, experiment_dir=self.experiment)

    def test_legacy_demo_workflow_does_not_import_optional_faker(self):
        # Run in a child interpreter so blocking Faker cannot affect these tests.
        # This protects the pre-existing demo workflow when the optional Member 3
        # dependency is not installed.
        script = r'''
import builtins, csv, sys
from pathlib import Path
original_import = builtins.__import__
def block_faker(name, *args, **kwargs):
    if name == "faker" or name.startswith("faker."):
        raise ModuleNotFoundError("Faker intentionally blocked for compatibility test")
    return original_import(name, *args, **kwargs)
builtins.__import__ = block_faker

from synthdfbench.evaluation import evaluate_case
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import GroundTruth, PluginSelection, RunConfig
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reports import collect_experiment_report
from synthdfbench.storage import read_model
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run

root = Path(sys.argv[1])
registry = default_registry()
experiment = generate_experiment(
    RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 4}),
              mutator=PluginSelection(name="sqlite-demo-title-bitflip")),
    root / "experiments", severities=[0.25], experiment_id="EXP-NO-FAKER",
    registry=registry)
runs = root / "runs"
for index, entry in enumerate(validate_experiment(experiment).cases):
    case = experiment / entry.case_path
    truth = read_model(case / "ground_truth.json", GroundTruth)
    columns = ["record_id", *truth.records[0].fields]
    export = root / f"export-{index}.csv"
    with export.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for record in truth.records:
            writer.writerow({"record_id": record.record_id, **record.fields})
    evaluation = evaluate_case(case, export, registry=registry)
    observation = RunObservation(tool=ToolDetails(name="Synthetic compatibility fixture"), status="success")
    run = record_tool_run(case, observation, results_path=export, evaluation_path=evaluation,
                          output_dir=runs, run_id=f"RUN-NO-FAKER-{index:03d}", registry=registry)
    validate_tool_run(run, case_dir=case, experiment_dir=experiment)
report = collect_experiment_report(experiment, runs_dir=runs)
assert len(report.rows) == 2
assert all(row.evaluation is not None for row in report.rows)
assert "faker" not in sys.modules
print("legacy workflow completed without Faker")
'''
        root = Path(tempfile.mkdtemp(prefix="sdfb-no-faker-", dir=_test_temp_root()))
        try:
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str((Path.cwd() / "src").resolve())
            completed = subprocess.run(
                [sys.executable, "-c", script, str(root)], cwd=Path.cwd(), env=environment,
                capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("legacy workflow completed without Faker", completed.stdout)
        finally:
            shutil.rmtree(root)


if __name__ == "__main__":
    unittest.main()
