"""Run a WAL severity sweep and check loss against the fixture transaction log."""

import argparse
import json
from pathlib import Path

from synthdfbench.contrib.member3.mutations.base import sha256_bytes, validate_severity
from synthdfbench.contrib.member3.mutations.wal import read_wal_pair
from synthdfbench.contrib.member3.mutations.wal_tail_truncation import mutate
from synthdfbench.contrib.member3.verification.wal_ground_truth import verify_pair


DEFAULT_SEVERITIES = ("0", "0.05", "0.1", "0.25", "0.5", "1")


def run_benchmark(fixture_dir: str | Path, output_dir: str | Path,
                  severities=DEFAULT_SEVERITIES, seed: int = 12345) -> dict:
    levels = [validate_severity(value) for value in severities]
    if not levels or len(set(levels)) != len(levels):
        raise ValueError("Provide a nonempty set of distinct severities.")
    if type(seed) is not int:
        raise ValueError("Seed must be an integer.")
    fixture = Path(fixture_dir).resolve(strict=True)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing benchmark folder.")
    database = fixture / "history.db"
    ground_truth = fixture / "ground_truth.json"
    pair = read_wal_pair(database)
    truth_bytes = ground_truth.read_bytes()
    manifest_bytes = (fixture / "fixture.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    transactions = manifest["transaction_log"]
    if (manifest["fixture"] != "uncheckpointed_browser_history_title_updates"
            or manifest["database_sha256"] != sha256_bytes(pair.database)
            or manifest["wal_sha256"] != sha256_bytes(pair.wal.data)
            or manifest["ground_truth_sha256"] != sha256_bytes(truth_bytes)
            or manifest["transactions"] != len(transactions)
            or len(transactions) != len(pair.wal.commit_frames)
            or [item["commit_frame"] for item in transactions] != list(pair.wal.commit_frames)
            or len({item["record_id"] for item in transactions}) != len(transactions)):
        raise ValueError("Fixture manifest does not match its database/WAL/truth or transaction population.")
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for index, level in enumerate(levels):
        case_name = f"case_{index:03d}"
        case = output / case_name
        mutation = mutate(database, case, level, seed)
        verification = verify_pair(case / "corrupted.db", ground_truth)
        with (case / "verification.json").open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(verification, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
        removed = mutation["transactions_removed"]
        expected = {item["record_id"]: item for item in transactions[-removed:]} if removed else {}
        actual = {item["record_id"]: item for item in verification["modified"]}
        matches = (set(actual) == set(expected) and not verification["missing"]
                   and not verification["extra"] and not verification["notes"]
                   and verification["intact"] == manifest["record_count"] - len(expected))
        if matches:
            matches = all(
                set(actual[record_id]["diffs"]) == {"title"}
                and actual[record_id]["diffs"]["title"] == {
                    "expected": item["new_title"], "found": item["old_title"]
                } for record_id, item in expected.items()
            )
        rows.append({
            "case": case_name, "severity": float(level),
            "effective_severity": mutation["effective_severity"],
            "transactions_removed": removed, "frames_removed": mutation["frames_removed"],
            "wal_bytes_removed": mutation["wal_bytes_removed"],
            "intact": verification["intact"], "modified": len(actual),
            "missing": len(verification["missing"]), "extra": len(verification["extra"]),
            "integrity_notes": len(verification["notes"]),
            "expected_modified_record_ids": sorted(expected),
            "actual_modified_record_ids": sorted(actual),
            "expected_semantics_confirmed": matches,
            "database_sha256": mutation["database_sha256"],
            "wal_sha256": mutation["mutated_wal_sha256"],
        })
    if (database.read_bytes() != pair.database
            or Path(str(database) + "-wal").read_bytes() != pair.wal.data
            or ground_truth.read_bytes() != truth_bytes
            or (fixture / "fixture.json").read_bytes() != manifest_bytes):
        raise ValueError("Fixture changed during the benchmark.")
    report = {
        "schema_version": "1.0", "benchmark": "WAL committed-transaction tail loss",
        "fixture_seed": manifest["seed"], "mutation_seed": seed,
        "fixture_database_sha256": manifest["database_sha256"],
        "fixture_wal_sha256": manifest["wal_sha256"],
        "ground_truth_sha256": manifest["ground_truth_sha256"],
        "record_count": manifest["record_count"], "fixture_transactions": len(transactions),
        "fixture_preserved": True,
        "all_expectations_met": all(row["expected_semantics_confirmed"] for row in rows),
        "verification_scope": "ordinary SQLite queries; forensic recovery not assessed",
        "cases": rows,
    }
    with (output / "summary.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    table = ["# WAL tail-truncation results", "",
             "Compared with the unchanged final WAL-fixture ground truth. Verification uses disposable copies.", "",
             "| Case | Severity | Transactions removed | Intact | Modified | Missing | Extra | Integrity notes | Expected loss confirmed |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for row in rows:
        table.append(f"| {row['case']} | {row['severity']:g} | {row['transactions_removed']} | "
                     f"{row['intact']} | {row['modified']} | {row['missing']} | {row['extra']} | "
                     f"{row['integrity_notes']} | {'yes' if row['expected_semantics_confirmed'] else 'NO'} |")
    table.extend(["", "Modified titles revert to their baseline values. This is a SQLite visibility result; forensic recovery has not been assessed.", ""])
    with (output / "SUMMARY.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(table))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-dir", required=True)
    parser.add_argument("--output-dir", required=True, help="New benchmark folder")
    parser.add_argument("--severities", nargs="+", default=list(DEFAULT_SEVERITIES))
    parser.add_argument("--seed", type=int, default=12345)
    args = parser.parse_args()
    try:
        report = run_benchmark(args.fixture_dir, args.output_dir, args.severities, args.seed)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    for row in report["cases"]:
        print(f"{row['case']}: severity {row['severity']:g}, {row['transactions_removed']} transactions removed; "
              f"{row['intact']} intact, {row['modified']} modified; expected={row['expected_semantics_confirmed']}")
    raise SystemExit(0 if report["all_expectations_met"] else 1)


if __name__ == "__main__":
    main()
