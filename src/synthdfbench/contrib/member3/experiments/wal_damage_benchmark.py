"""Audit WAL mutation bytes and independently predict valid-prefix semantics."""

import argparse
import copy
import json
from pathlib import Path

from synthdfbench.contrib.member3.mutations.base import sha256_bytes, validate_severity
from synthdfbench.contrib.member3.mutations.wal import parse_wal, read_wal_pair
from synthdfbench.contrib.member3.mutations.wal_damage import scan_wal
from synthdfbench.contrib.member3.mutations.wal_partial_frame import mutate as partial_frame
from synthdfbench.contrib.member3.mutations.wal_payload_overwrite import mutate as payload
from synthdfbench.contrib.member3.mutations.wal_tail_truncation import mutate as tail
from synthdfbench.contrib.member3.test_scripts.verify_ground_truth import compare
from synthdfbench.contrib.member3.verification.wal_damage_ground_truth import verify_pair


def truth_at_commit(manifest: dict, baseline: dict, retained: int) -> dict:
    result = copy.deepcopy(baseline)
    records = {record["record_id"]: record for record in result["records"]}
    for transaction in manifest["transaction_log"][:retained]:
        if "operations" not in transaction:
            record_id = transaction["record_id"]
            if records[record_id]["title"] != transaction["old_title"]:
                raise ValueError("Title transaction log does not match baseline.")
            records[record_id]["title"] = transaction["new_title"]
        else:
            for operation in transaction["operations"]:
                kind = operation["operation"]
                if kind == "update_title":
                    record_id = operation["record_id"]
                    if records[record_id]["title"] != operation["before_title"]:
                        raise ValueError("Mixed title operation does not match prior state.")
                    records[record_id]["title"] = operation["after_title"]
                elif kind == "delete_url_and_visits":
                    record = operation["record"]
                    if records.pop(record["record_id"]) != record:
                        raise ValueError("Deleted record does not match prior state.")
                elif kind == "insert_url_and_visit":
                    record = copy.deepcopy(operation["record"])
                    if record["record_id"] in records:
                        raise ValueError("Inserted record already exists.")
                    records[record["record_id"]] = record
                else:
                    raise ValueError("Unsupported fixture transaction operation.")
    result["records"] = [records[key] for key in sorted(records)]
    result["record_count"] = len(records)
    return result


def expected_comparison(final_truth: dict, visible_truth: dict) -> dict:
    visible = {row["record_id"]: row for row in visible_truth["records"]}
    intact, modified, missing, extra = compare(final_truth, visible)
    return {"intact": len(intact), "modified": modified, "missing": missing, "extra": extra, "notes": []}


def audit_bytes(original_database: bytes, original_wal: bytes, case: Path, mutation: dict) -> bool:
    database = (case / "corrupted.db").read_bytes()
    changed = (case / "corrupted.db-wal").read_bytes()
    if (database != original_database or sha256_bytes(database) != mutation["database_sha256"]
            or sha256_bytes(original_wal) != mutation["original_wal_sha256"]
            or sha256_bytes(changed) != mutation["mutated_wal_sha256"]
            or len(changed) != mutation["mutated_wal_size"]):
        return False
    expected = bytearray(original_wal)
    previous_end = 0
    for change in mutation["changes"]:
        start, end = change["byte_offset"], change["byte_end_exclusive"]
        if not previous_end <= start <= end <= len(original_wal):
            return False
        previous_end = end
        if change["operation"] == "truncate":
            if end != len(original_wal) or start != len(changed):
                return False
            if sha256_bytes(original_wal[start:end]) != change["removed_sha256"]:
                return False
            del expected[start:]
        else:
            if sha256_bytes(original_wal[start:end]) != change["before_sha256"]:
                return False
            if change["operation"] == "overwrite_payload":
                after = b"\x00" * 64
            elif change["operation"] == "recompute_checksum":
                after = bytes.fromhex(change["after_hex"])
            else:
                return False
            if len(after) != end - start or sha256_bytes(after) != change["after_sha256"]:
                return False
            if sum(a != b for a, b in zip(original_wal[start:end], after)) != change["bytes_changed"]:
                return False
            expected[start:end] = after
    return changed == bytes(expected)


def run_benchmark(fixture_dir: str | Path, output_dir: str | Path,
                  severities=("0", "0.1", "0.5", "1"), seeds=(12345, 999)) -> dict:
    levels = [validate_severity(value) for value in severities]
    seeds = tuple(seeds)
    if not levels or len(set(levels)) != len(levels) or not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Provide distinct nonempty severities and seeds.")
    if any(type(seed) is not int for seed in seeds):
        raise ValueError("Seeds must be integers.")
    fixture = Path(fixture_dir).resolve(strict=True)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing benchmark folder.")
    database = fixture / "history.db"
    truth_path = fixture / "ground_truth.json"
    pair = read_wal_pair(database)
    manifest = json.loads((fixture / "fixture.json").read_bytes())
    final_bytes = truth_path.read_bytes()
    baseline_bytes = (fixture / "baseline_ground_truth.json").read_bytes()
    final_truth, baseline_truth = json.loads(final_bytes), json.loads(baseline_bytes)
    if (manifest["database_sha256"] != sha256_bytes(pair.database)
            or manifest["wal_sha256"] != sha256_bytes(pair.wal.data)
            or manifest["ground_truth_sha256"] != sha256_bytes(final_bytes)
            or manifest["source_ground_truth_sha256"] != sha256_bytes(baseline_bytes)
            or [item["commit_frame"] for item in manifest["transaction_log"]] != list(pair.wal.commit_frames)
            or truth_at_commit(manifest, baseline_truth, len(pair.wal.commit_frames)) != final_truth):
        raise ValueError("Fixture hashes, transaction boundaries or final ground truth do not match its operation log.")
    plan = []
    for level in levels:
        plan.extend([("tail", level, seeds[0], "preserve"), ("partial_frame", level, seeds[0], "preserve")])
        for policy in ("preserve", "recompute"):
            for seed in seeds[:1] if level == 0 else seeds:
                plan.append(("payload", level, seed, policy))
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    for index, (operator, level, seed, policy) in enumerate(plan):
        case_name = f"case_{index:03d}"
        case = output / case_name
        if operator == "tail":
            mutation = tail(database, case, level, seed)
        elif operator == "partial_frame":
            mutation = partial_frame(database, case, level, seed)
        else:
            mutation = payload(database, case, level, seed, policy)
        verification = verify_pair(case / "corrupted.db", truth_path)
        with (case / "verification.json").open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(verification, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
        audited = audit_bytes(pair.database, pair.wal.data, case, mutation)
        scan = scan_wal((case / "corrupted.db-wal").read_bytes(), pair.wal.page_size)
        prefix_matches = None
        if operator != "payload" or policy == "preserve" or level == 0:
            expected = expected_comparison(final_truth, truth_at_commit(manifest, baseline_truth,
                                                                       len(scan.artifact.commit_frames)))
            prefix_matches = all(verification[key] == expected[key] for key in expected)
        format_valid = scan.stop_reason is None
        if operator == "payload" and policy == "recompute":
            parse_wal((case / "corrupted.db-wal").read_bytes(), pair.wal.page_size)
        passed = audited and prefix_matches is not False and (format_valid if policy == "recompute" else True)
        rows.append({
            "case": case_name, "operator": operator, "checksum_policy": policy,
            "severity": float(level), "effective_severity": mutation["effective_severity"], "seed": seed,
            "intact": verification["intact"], "modified": len(verification["modified"]),
            "missing": len(verification["missing"]), "extra": len(verification["extra"]),
            "integrity_notes": len(verification["notes"]),
            "reader_committed_transactions": len(scan.artifact.commit_frames), "wal_stop_reason": scan.stop_reason,
            "byte_audit_confirmed": audited, "expected_prefix_semantics_confirmed": prefix_matches,
            "checks_passed": passed, "database_sha256": mutation["database_sha256"],
            "wal_sha256": mutation["mutated_wal_sha256"],
            "payload_frames_overwritten": mutation.get("frames_overwritten", 0),
            "payload_bytes_overwritten": mutation.get("payload_bytes_overwritten", 0),
            "checksum_bytes_overwritten": mutation.get("checksum_bytes_overwritten", 0),
            "wal_bytes_removed": mutation.get("wal_bytes_removed", mutation.get("bytes_removed", 0)),
        })
    if (database.read_bytes() != pair.database or Path(str(database) + "-wal").read_bytes() != pair.wal.data
            or truth_path.read_bytes() != final_bytes or (fixture / "baseline_ground_truth.json").read_bytes() != baseline_bytes):
        raise ValueError("Fixture or ground truth changed during benchmark.")
    result = {
        "schema_version": "1.0", "benchmark": "Member 3 WAL damage matrix", "fixture": manifest["fixture"],
        "fixture_seed": manifest["seed"], "fixture_transactions": len(pair.wal.commit_frames),
        "fixture_database_sha256": manifest["database_sha256"], "fixture_wal_sha256": manifest["wal_sha256"],
        "ground_truth_sha256": manifest["ground_truth_sha256"], "fixture_preserved": True,
        "all_checks_passed": all(row["checks_passed"] for row in rows),
        "recomputed_payload_semantics": "measured; no valid-prefix loss prediction is asserted",
        "forensic_recovery_assessed": False, "cases": rows,
    }
    with (output / "summary.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    lines = ["# Member 3 WAL damage matrix", "", f"Fixture: {manifest['fixture']}", "",
             "Prefix expectations come from replaying the fixture operation log. Recomputed-payload outcomes are measurements.", "",
             "| Case | Operator | Policy | Severity | Seed | Intact | Modified | Missing | Extra | Integrity notes | Checks |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for row in rows:
        lines.append(f"| {row['case']} | {row['operator']} | {row['checksum_policy']} | {row['severity']:g} | "
                     f"{row['seed']} | {row['intact']} | {row['modified']} | {row['missing']} | "
                     f"{row['extra']} | {row['integrity_notes']} | {'pass' if row['checks_passed'] else 'FAIL'} |")
    lines.extend(["", "Checks verify logged bytes and predicted valid-prefix semantics where applicable. They do not assert forensic recovery rates.", ""])
    with (output / "SUMMARY.md").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--severities", nargs="+", default=["0", "0.1", "0.5", "1"])
    parser.add_argument("--seeds", nargs="+", type=int, default=[12345, 999])
    args = parser.parse_args()
    try:
        result = run_benchmark(args.fixture_dir, args.output_dir, args.severities, args.seeds)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(f"Cases: {len(result['cases'])}; all byte audits and applicable prefix checks passed: {result['all_checks_passed']}")
    raise SystemExit(0 if result["all_checks_passed"] else 1)


if __name__ == "__main__":
    main()
