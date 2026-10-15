"""Semantic ground truth: WHAT evidence existed (independent of any byte-level damage)."""
import json

SCHEMA_VERSION = "1.0"


def build_ground_truth(profile, records, seed, n_requested) -> dict:
    return {"schema_version": SCHEMA_VERSION,
            "artifact_type": "sqlite", "profile": profile.name,
            "db_filename": profile.db_filename, "seed": seed,
            "record_count": len(records),
            "records": [profile.to_ground_truth(r) for r in records]}


def write_ground_truth(gt: dict, path: str) -> None:
    with open(path, "w") as f:
        json.dump(gt, f, indent=2, sort_keys=True)   # sort_keys => stable bytes/hash


def validate_clean(conn, profile, records) -> list[str]:
    errs = []
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok": errs.append("integrity_check failed")
    errs += profile.validate(conn, records)
    return errs
