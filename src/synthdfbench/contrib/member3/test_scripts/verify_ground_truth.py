"""Compare ground_truth.json against a (possibly modified/corrupted) Chrome-history SQLite file.

Usage:
    python verify_ground_truth.py <db_path> <ground_truth.json> [--show N] [--json report.json]
"""
import argparse, json, sqlite3, sys
from pathlib import Path
from synthdfbench.contrib.member3.generators.sqlite.profiles.browser_history import from_chrome_time

FIELDS = ["url", "title", "visit_count", "timestamp", "visit_ids"]


def read_db(db_path):
    """Return ({id: record}, notes). Never raises on a damaged DB; reports what it could read."""
    notes, urls, visits = [], {}, {}
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            res = conn.execute("PRAGMA integrity_check").fetchall()
            if res != [("ok",)]:
                notes.append(f"integrity_check: {len(res)} issue(s), first: {res[0][0]}")
        except sqlite3.DatabaseError as e:
            notes.append(f"integrity_check failed: {e}")
        # Read row by row-ish so one bad page doesn't hide everything we can still read
        try:
            for r in conn.execute("SELECT url, visit_time FROM visits ORDER BY id"):
                pass  # warm-up to detect errors early
            for vid, uid in conn.execute("SELECT id, url FROM visits"):
                visits.setdefault(uid, []).append(vid)
        except sqlite3.DatabaseError as e:
            notes.append(f"visits table unreadable (partially): {e}")
        try:
            for id_, url, title, vc, lvt in conn.execute(
                    "SELECT id, url, title, visit_count, last_visit_time FROM urls"):
                urls[id_] = {"url": url, "title": title, "visit_count": vc,
                             "timestamp": from_chrome_time(lvt).strftime("%Y-%m-%dT%H:%M:%S")
                             if isinstance(lvt, int) else lvt,
                             "visit_ids": sorted(visits.get(id_, []))}
        except sqlite3.DatabaseError as e:
            notes.append(f"urls table unreadable (partially): {e}")
        conn.close()
    except sqlite3.DatabaseError as e:
        notes.append(f"cannot open database: {e}")
    return urls, notes


def compare(gt, urls):
    intact, modified, missing = [], [], []
    for rec in gt["records"]:
        got = urls.get(rec["record_id"])
        if got is None:
            missing.append(rec["record_id"]); continue
        diffs = {f: {"expected": rec[f], "found": got[f]}
                 for f in FIELDS if rec[f] != got[f]}
        (modified if diffs else intact).append(
            {"record_id": rec["record_id"], "diffs": diffs} if diffs else rec["record_id"])
    gt_ids = {r["record_id"] for r in gt["records"]}
    extra = sorted(set(urls) - gt_ids)
    return intact, modified, missing, extra


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("db"); ap.add_argument("ground_truth")
    ap.add_argument("--show", type=int, default=5, help="examples to print per category")
    ap.add_argument("--json", help="write full report to this file")
    a = ap.parse_args()

    gt = json.load(open(a.ground_truth))
    urls, notes = read_db(a.db)
    intact, modified, missing, extra = compare(gt, urls)
    total = gt["record_count"]

    print(f"DB: {a.db}\nGround truth: {a.ground_truth} ({total} records)\n")
    for n in notes: print("NOTE:", n)
    print(f"\nIntact (exact match) : {len(intact):>6}  ({len(intact)/total:.2%})")
    print(f"Modified (altered)   : {len(modified):>6}")
    print(f"Missing from DB      : {len(missing):>6}")
    print(f"Extra (not in truth) : {len(extra):>6}")

    if modified:
        print(f"\nModified examples (first {a.show}):")
        for m in modified[:a.show]:
            print(f"  record {m['record_id']}:")
            for f, d in m["diffs"].items(): print(f"    {f}: expected={d['expected']!r} found={d['found']!r}")
    if missing: print(f"\nMissing IDs (first {a.show*4}): {missing[:a.show*4]}")
    if extra:   print(f"Extra IDs   (first {a.show*4}): {extra[:a.show*4]}")

    if a.json:
        json.dump({"intact": len(intact), "modified": modified, "missing": missing,
                   "extra": extra, "notes": notes}, open(a.json, "w"), indent=2)
        print(f"\nFull report written to {a.json}")
    sys.exit(0 if not (modified or missing or extra or notes) else 1)


if __name__ == "__main__":
    main()