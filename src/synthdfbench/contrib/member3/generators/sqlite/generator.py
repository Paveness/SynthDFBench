"""Deterministic SQLite artifact generator. Output: clean.db + ground_truth.json."""
import os, random, sqlite3, hashlib
from datetime import datetime, timezone
from .profiles.browser_history import ChromeHistory
from synthdfbench.contrib.member3.ground_truth.semantic import build_ground_truth, write_ground_truth, validate_clean

PROFILES = {"chrome-history": ChromeHistory}
# Fixed default anchor: NEVER use datetime.now() or output stops being reproducible.
DEFAULT_START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def generate(profile: str, records: int, seed: int, out_dir: str, start_time=DEFAULT_START) -> dict:
    prof = PROFILES[profile]()
    rng = random.Random(seed)                     # one isolated RNG per run
    os.makedirs(out_dir, exist_ok=True)
    db_path = os.path.join(out_dir, "clean.db")
    if os.path.exists(db_path): os.remove(db_path)

    recs = prof.generate_records(rng, records, start_time)
    conn = sqlite3.connect(db_path)
    conn.execute(f"PRAGMA page_size={prof.page_size}")
    conn.execute("PRAGMA journal_mode=DELETE")    # no WAL here; Member 3 can create WAL scenarios
    with conn:
        for ddl in prof.schema(): conn.execute(ddl)
        prof.insert(conn, recs)
    errs = validate_clean(conn, prof, recs)
    conn.close()
    if errs: raise RuntimeError(f"Clean artifact failed validation: {errs}")

    gt = build_ground_truth(prof, recs, seed, records)
    gt_path = os.path.join(out_dir, "ground_truth.json")
    write_ground_truth(gt, gt_path)
    sha = hashlib.sha256(open(db_path, "rb").read()).hexdigest()
    return {"db": db_path, "ground_truth": gt_path, "sha256": sha}
