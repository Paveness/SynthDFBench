"""Catalog Member 3 cases with verified file hashes and ground-truth associations."""

import argparse
import json
from pathlib import Path

from synthdfbench.contrib.member3.mutations.base import sha256_bytes


def build_catalog(project_root: str | Path, output_path: str | Path) -> dict:
    root = Path(project_root).resolve(strict=True)
    output = Path(output_path).resolve()
    if output.exists():
        raise FileExistsError("Catalog output already exists.")
    truth_by_hash = {}
    sources_by_hash = {}
    for truth in sorted((root / "work").rglob("ground_truth.json")):
        truth_hash = sha256_bytes(truth.read_bytes())
        truth_by_hash.setdefault(truth_hash, truth)
        clean = truth.with_name("clean.db")
        if clean.exists():
            sources_by_hash.setdefault(sha256_bytes(clean.read_bytes()), truth)
    benchmarks = {}
    for path in sorted((root / "work/member3").rglob("summary.json")):
        summary = json.loads(path.read_bytes())
        for row in summary.get("cases", []):
            benchmarks[(path.parent / row["case"]).relative_to(root).as_posix()] = {
                "summary_path": path.relative_to(root).as_posix(),
                "byte_audit_confirmed": row.get("byte_audit_confirmed"),
                "expected_prefix_semantics_confirmed": row.get("expected_prefix_semantics_confirmed"),
                "expected_semantics_confirmed": row.get("expected_semantics_confirmed"),
                "checks_passed": row.get("checks_passed", row.get("expected_semantics_confirmed")),
            }
    cases = []
    for path in sorted((root / "work/member3").rglob("mutation.json")):
        folder = path.parent
        mutation = json.loads(path.read_bytes())
        verification_path = folder / "verification.json"
        verification = json.loads(verification_path.read_bytes())
        truth_hash = verification.get("ground_truth_sha256")
        if truth_hash is None:
            truth = sources_by_hash[mutation["original_sha256"]]
            truth_hash = sha256_bytes(truth.read_bytes())
        else:
            truth = truth_by_hash[truth_hash]
        database = folder / "corrupted.db"
        actual_database_hash = sha256_bytes(database.read_bytes())
        expected_database_hash = mutation.get("database_sha256", mutation.get("mutated_sha256"))
        if actual_database_hash != expected_database_hash:
            raise ValueError(f"Database hash mismatch in {folder.name}")
        files = [database, path, verification_path]
        wal = folder / "corrupted.db-wal"
        if wal.exists():
            if sha256_bytes(wal.read_bytes()) != mutation["mutated_wal_sha256"]:
                raise ValueError(f"WAL hash mismatch in {folder.name}")
            files.append(wal)
        if any((folder / ("corrupted.db" + suffix)).exists() for suffix in ("-shm", "-journal")):
            raise ValueError("Case contains transient or live sidecars.")
        case_path = folder.relative_to(root).as_posix()
        cases.append({
            "case_id": f"member3_{len(cases) + 1:03d}", "path": case_path,
            "mutation": mutation["mutation"], "operator_version": mutation["operator_version"],
            "severity": mutation["severity"], "effective_severity": mutation["effective_severity"],
            "seed": mutation["seed"], "seed_used": mutation["seed_used"],
            "checksum_policy": mutation.get("checksum_policy"),
            "control": mutation["effective_severity"] == 0,
            "artifact_files": [{"path": item.relative_to(root).as_posix(), "size": item.stat().st_size,
                                "sha256": sha256_bytes(item.read_bytes())} for item in sorted(files)],
            "ground_truth_path": truth.relative_to(root).as_posix(), "ground_truth_sha256": truth_hash,
            "ground_truth_record_count": json.loads(truth.read_bytes())["record_count"],
            "ordinary_sqlite_results": {
                "intact": verification["intact"], "modified": len(verification["modified"]),
                "missing": len(verification["missing"]), "extra": len(verification["extra"]),
                "integrity_or_reading_notes": len(verification["notes"]),
            },
            "benchmark_checks": benchmarks.get(case_path),
            "forensic_recovery_assessed": False,
        })
    result = {
        "schema_version": "1.0", "catalog": "SynthDFBench Member 3 mutation cases",
        "case_count": len(cases), "operators": sorted({case["mutation"] for case in cases}),
        "all_artifact_hashes_verified": True, "all_ground_truth_associations_resolved": True,
        "scope": "Mutation implementation and SQLite visibility; forensic recovery is assigned to Members 4 and 5.",
        "cases": cases,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--output", required=True, help="New catalog JSON path")
    args = parser.parse_args()
    try:
        result = build_catalog(args.project_root, args.output)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(f"Cataloged {result['case_count']} cases and {len(result['operators'])} operators; hashes verified.")


if __name__ == "__main__":
    main()
