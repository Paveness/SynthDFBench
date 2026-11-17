"""Derive and validate the expected state from fixture facts and physical WAL bytes."""
from __future__ import annotations
import random
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from .errors import SynthDFBenchError
from .models import GroundTruth, Manifest, MutationLog
from .storage import read_model, safe_file, sha256
from .wal_models import TASK_ID, WalExpectedResults, WalFixtureMetadata, WalPairHashes, WalURLRecord
from .contrib.member3.mutations.wal import read_wal_pair

NAME = "expected_results.json"

def _replay(metadata: WalFixtureMetadata, retained: int) -> list[WalURLRecord]:
    from .contrib.member3.experiments.wal_damage_benchmark import truth_at_commit
    baseline = {"records": [row.model_dump() for row in metadata.baseline_records], "record_count": len(metadata.baseline_records)}
    ledger = {"transaction_log": [item.model_dump() for item in metadata.transactions]}
    return [WalURLRecord.model_validate(row) for row in truth_at_commit(ledger, baseline, retained)["records"]]

def _hashes(root: Path, stage: str) -> WalPairHashes:
    return WalPairHashes(database_sha256=sha256(root / "artifacts" / stage / "history.sqlite"),
                         wal_sha256=sha256(root / "artifacts" / stage / "history.sqlite-wal"))

def _pair(root: Path, stage: str):
    directory = root / "artifacts" / stage
    if {item.name for item in directory.iterdir()} != {"history.sqlite", "history.sqlite-wal"}:
        raise SynthDFBenchError(f"{stage} must contain exactly the database and adjacent WAL")
    return read_wal_pair(safe_file(directory, "history.sqlite"))

def _check_readback(database: bytes, wal: bytes, expected: list[WalURLRecord]) -> None:
    # SQLite may create SHM files or checkpoint; it only sees disposable copies.
    with tempfile.TemporaryDirectory(prefix="synthdfbench-wal-check-") as tmp:
        db = Path(tmp) / "history.sqlite"
        db.write_bytes(database)
        Path(str(db) + "-wal").write_bytes(wal)
        with closing(sqlite3.connect(db)) as con:
            if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SynthDFBenchError("disposable WAL pair failed SQLite integrity check")
            rows = con.execute("SELECT id,url,title,visit_count,last_visit_time FROM urls ORDER BY id").fetchall()
        epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
        actual = []
        for ident, url, title, count, value in rows:
            if type(value) is not int:
                raise SynthDFBenchError("fixture timestamp is not an integer")
            timestamp = epoch + timedelta(microseconds=value)
            if timestamp.microsecond:
                raise SynthDFBenchError("fixture timestamp exceeds the declared second precision")
            actual.append(WalURLRecord(record_id=ident, url=url, title=title, visit_count=count,
                                       timestamp=timestamp.strftime("%Y-%m-%dT%H:%M:%S")))
        if actual != sorted(expected, key=lambda row: row.record_id):
            raise SynthDFBenchError("disposable SQLite readback disagrees with WAL fixture replay")

def _physical(root: Path, metadata: WalFixtureMetadata):
    clean, changed = _pair(root, "clean"), _pair(root, "mutated")
    if clean.database != changed.database or not clean.wal.data.startswith(changed.wal.data):
        raise SynthDFBenchError("WAL mutation must preserve the database and an exact WAL prefix")
    commits = clean.wal.commit_frames
    retained = len(changed.wal.commit_frames)
    if (len(commits) != len(metadata.transactions)
            or tuple(t.commit_frame for t in metadata.transactions) != commits
            or changed.wal.commit_frames != commits[:retained]):
        raise SynthDFBenchError("WAL transaction ledger does not match physical commit frames")
    cutoff = 32 + ((commits[retained - 1] if retained else 0) * (24 + clean.wal.page_size))
    if len(changed.wal.data) != cutoff:
        raise SynthDFBenchError("WAL is not truncated at a committed boundary")
    return clean, changed, retained

def build_expected(root: Path, case_id: str, metadata: WalFixtureMetadata, truth: GroundTruth, seed: int) -> WalExpectedResults:
    metadata = WalFixtureMetadata.model_validate(metadata.model_dump())
    clean, changed, retained = _physical(root, metadata)
    full = _replay(metadata, len(metadata.transactions))
    from .plugins.sqlite_wal import PROFILE, records_for_truth
    if truth.profile != PROFILE or truth.artifact_type != "sqlite" or truth.records != records_for_truth(full):
        raise SynthDFBenchError("full WAL replay disagrees with original ground truth")
    expected = _replay(metadata, retained)
    result = WalExpectedResults(case_id=case_id, original_truth_sha256=sha256(root / "ground_truth.json"),
        clean_pair=_hashes(root, "clean"), mutated_pair=_hashes(root, "mutated"),
        total_commits=len(metadata.transactions), retained_commits=retained,
        baseline_records=metadata.baseline_records, transactions=metadata.transactions, expected_records=expected)
    _verify_replay(clean, result, seed)
    return result

def _verify_replay(clean, expected: WalExpectedResults, seed: int) -> None:
    metadata = WalFixtureMetadata(baseline_records=expected.baseline_records, transactions=expected.transactions)
    baseline = {row.record_id: row for row in metadata.baseline_records}
    selected = random.Random(seed).sample(sorted(baseline), expected.total_commits)
    for number, (transaction, ident) in enumerate(zip(metadata.transactions, selected), 1):
        old = baseline[ident].title
        new = f"W{number:03d}:" + old[5:]
        if (transaction.record_id != ident or transaction.old_title != old or transaction.new_title != new
                or len(old) < 5 or new == old or len(new.encode("utf-8")) != len(old.encode("utf-8"))):
            raise SynthDFBenchError("WAL ledger disagrees with the seeded fixture operations")
    if _replay(metadata, expected.retained_commits) != expected.expected_records:
        raise SynthDFBenchError("expected records disagree with the committed transaction prefix")
    # Readback checks the independently replayed baseline, selected prefix and
    # full state, without letting SQLite access preserved evidence directly.
    for retained in sorted({0, expected.retained_commits, expected.total_commits}):
        frames = clean.wal.commit_frames[retained - 1] if retained else 0
        cutoff = 32 + frames * (24 + clean.wal.page_size)
        _check_readback(clean.database, clean.wal.data[:cutoff], _replay(metadata, retained))

def validate_expected_results(root: Path, manifest: Manifest | None = None) -> WalExpectedResults:
    root = Path(root)
    manifest = manifest or read_model(safe_file(root, "manifest.json"), Manifest)
    expected = read_model(safe_file(root, NAME), WalExpectedResults)
    from .plugins.sqlite_wal import ChromeWALOptions, GENERATOR, MUTATOR
    if (manifest.plugins.generator.name != GENERATOR or manifest.plugins.generator.version != "1.0.0"
            or manifest.plugins.mutator.name != MUTATOR or manifest.plugins.mutator.version != "1.0.0"):
        raise SynthDFBenchError("WAL expectation derivation requires the supported fixture and mutator versions")
    options = ChromeWALOptions.model_validate(manifest.config.generator.options)
    if (expected.total_commits != options.transactions or len(expected.baseline_records) != options.records
            or manifest.config.mutator.options != {}):
        raise SynthDFBenchError("WAL expectations disagree with configured fixture counts or mutation options")
    if manifest.schema_version != "1.1" or expected.case_id != manifest.case_id:
        raise SynthDFBenchError("WAL expectations disagree with manifest version or case")
    if expected.original_truth_sha256 != sha256(safe_file(root, "ground_truth.json")):
        raise SynthDFBenchError("WAL expectations disagree with original truth hash")
    if expected.clean_pair != _hashes(root, "clean") or expected.mutated_pair != _hashes(root, "mutated"):
        raise SynthDFBenchError("WAL expectations disagree with pair hashes")
    metadata = WalFixtureMetadata(baseline_records=expected.baseline_records, transactions=expected.transactions)
    clean, changed, retained = _physical(root, metadata)
    if retained != expected.retained_commits or len(clean.wal.commit_frames) != expected.total_commits:
        raise SynthDFBenchError("WAL expected commit counts disagree with the bytes")
    removed = int((Decimal(str(manifest.config.severity)) * expected.total_commits).to_integral_value(rounding=ROUND_FLOOR))
    if expected.total_commits - retained != removed or (manifest.config.severity > 0 and removed == 0):
        raise SynthDFBenchError("WAL physical truncation disagrees with severity")
    mutation = read_model(safe_file(root, "mutation.json"), MutationLog)
    changes = mutation.changes
    if retained == expected.total_commits:
        if changes: raise SynthDFBenchError("unchanged WAL has a mutation byte range")
    elif (len(changes) != 1 or changes[0].file != "history.sqlite-wal" or changes[0].operation != "truncate"
          or changes[0].offset != len(changed.wal.data) or changes[0].length != len(clean.wal.data) - len(changed.wal.data)):
        raise SynthDFBenchError("WAL mutation byte range disagrees with the actual tail")
    from .plugins.sqlite_wal import PROFILE, records_for_truth
    truth = read_model(safe_file(root, "ground_truth.json"), GroundTruth)
    if truth.profile != PROFILE or truth.artifact_type != "sqlite" or truth.records != records_for_truth(_replay(metadata, expected.total_commits)):
        raise SynthDFBenchError("original truth disagrees with full WAL replay")
    _verify_replay(clean, expected, manifest.stage_seeds["generator"])
    return expected

def validate_evaluation_target(report, root: Path, manifest: Manifest) -> None:
    ref = report.expected_results
    if manifest.plugins.generator.name != "sqlite-chrome-wal":
        if ref is not None or report.evaluator.name == "sqlite-wal-urls-csv":
            raise SynthDFBenchError("WAL evaluation requires its WAL case and expectation")
        return
    from .plugins.sqlite_wal import EVALUATOR, MATCHING_POLICY
    from .tool_runs import PROCESSING_POLICY_SUFFIX
    if (report.schema_version != "1.1" or ref is None or ref.task_id != TASK_ID
            or ref.sha256 != sha256(safe_file(root, NAME)) or report.evaluator.name != EVALUATOR
            or report.evaluator.version != "1.0.0" or report.parameters != {}
            or report.matching_policy not in {MATCHING_POLICY, MATCHING_POLICY + PROCESSING_POLICY_SUFFIX}):
        raise SynthDFBenchError("evaluation is not bound to this WAL task and expected results")
    expected = read_model(safe_file(root, NAME), WalExpectedResults)
    diagnostics = report.diagnostics or {}
    if (report.metrics.true_positives + report.metrics.false_negatives != len(expected.expected_records)
            or type(diagnostics.get("truth_records")) is not int
            or diagnostics["truth_records"] != len(expected.expected_records)
            or type(diagnostics.get("result_rows")) is not int
            or diagnostics["result_rows"] != report.metrics.true_positives + report.metrics.false_positives):
        raise SynthDFBenchError("WAL evaluation counts disagree with the expected task or exported rows")
    task = diagnostics.get("wal_task")
    passed = (report.metrics.true_positives == len(expected.expected_records)
              and not report.metrics.false_positives and not report.metrics.false_negatives)
    if task != {"task_id": TASK_ID, "expected_rows": len(expected.expected_records),
                "outcome": "pass" if passed else "fail",
                "retained_commits": expected.retained_commits, "total_commits": expected.total_commits,
                "expected_sha256": ref.sha256}:
        raise SynthDFBenchError("WAL evaluation diagnostics disagree with the declared task")
