"""Offline baseline smoke check used by bootstrap_member4.py."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import sys

from case_repository import CaseRepository
from hashing import file_sha256
from manifest import canonical_json, load_json
from reproducibility import reproduce_case

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def validate_baseline(database: Path, truth: dict) -> None:
    """Confirm the browser-history baseline matches its semantic answer key."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1",
                                 uri=True)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Baseline database failed SQLite integrity_check")
        epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
        actual = {}
        for identifier, url, title, count, timestamp in connection.execute(
                "SELECT id, url, title, visit_count, last_visit_time FROM urls"):
            actual[identifier] = {
                "record_id": identifier, "url": url, "title": title, "visit_count": count,
                "timestamp": (epoch + timedelta(microseconds=timestamp)).strftime("%Y-%m-%dT%H:%M:%S"),
                "visit_ids": [row[0] for row in connection.execute(
                    "SELECT id FROM visits WHERE url=? ORDER BY id", (identifier,))]}
        if len(actual) != truth["record_count"]:
            raise ValueError("Baseline row count disagrees with semantic ground truth")
        for record in truth["records"]:
            got = actual.get(record["record_id"])
            if got is None or any(got.get(key) != value for key, value in record.items()):
                raise ValueError(f"Baseline semantic mismatch at record {record['record_id']}")


def run_demo(run_dir: Path, repo_root: Path, input_dir: Path | None = None) -> dict:
    inputs = run_dir / "demo_inputs"
    inputs.mkdir(exist_ok=False)
    if input_dir is None:
        fixture = PROJECT_ROOT / "fixtures" / "member4_baseline"
        sql = fixture / "schema.sql"
        database = inputs / "clean.db"
        with closing(sqlite3.connect(database)) as connection:
            connection.executescript(sql.read_text(encoding="utf-8"))
            connection.commit()
        truth_path = inputs / "ground_truth.json"
        shutil.copyfile(fixture / "ground_truth.json", truth_path)
        version = "member4-smoke-fixture-1.0"
        config = {"fixture_sql_sha256": file_sha256(sql), "sqlite_version": sqlite3.sqlite_version}
        source = "bundled-smoke-fixture"
    else:
        database = input_dir / "clean.db"
        truth_path = input_dir / "ground_truth.json"
        if not database.is_file() or not truth_path.is_file():
            raise ValueError("The input directory needs both clean.db and ground_truth.json")
        version = "unversioned-existing-sqlite-generator"
        config = {}
        source = "supplied-clean-baseline"
    truth = load_json(truth_path)
    if truth.get("profile") != "chrome-history":
        raise ValueError("The setup demo supports the chrome-history baseline profile")
    validate_baseline(database, truth)
    config.update(profile=truth["profile"], records=truth["record_count"], seed=truth["seed"])
    digest = file_sha256(database)
    mutation = inputs / "mutation.json"
    mutation.write_bytes(canonical_json({
        "schema_version": "1.0", "operator": "none", "severity": 0.0,
        "seed": truth["seed"], "original_sha256": digest, "mutated_sha256": digest,
        "changes": [], "description": "Uncorrupted baseline for Member 4 automated setup"}))
    repository = CaseRepository(repo_root)
    case = repository.create_case(
        database, database, truth_path, mutation, generator_version=version,
        mutation_version="baseline-none-1.0", generator_config=config)
    manifest = repository.verify(case.name)
    # A unique run directory guarantees that this is an actual rebuild on every
    # setup run, while the immutable original case can be reused.
    rebuilt = reproduce_case(repository, case.name, CaseRepository(run_dir / "reproduced_cases"))
    result = {"source": source, "record_count": truth["record_count"], "case_id": case.name,
              "case_path": str(case), "reproduced_path": str(rebuilt),
              "byte_identical": True, "scope": "image-from-archived-artifacts",
              "image_sha256": next(r["sha256"] for r in manifest["files"]
                                   if r["path"] == "evidence.raw")}
    (run_dir / "demo_summary.json").write_bytes(canonical_json(result))
    print(json.dumps(result, indent=2))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--input-dir", type=Path)
    args = parser.parse_args()
    try:
        run_demo(args.run_dir.resolve(), args.repo.resolve(),
                 args.input_dir.resolve() if args.input_dir else None)
        return 0
    except (OSError, ValueError, KeyError, sqlite3.Error) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
