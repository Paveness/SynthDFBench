"""Chrome 'History' database profile (urls + visits tables)."""
from datetime import datetime, timedelta, timezone
from faker import Faker
from .base import Profile

CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)

def to_chrome_time(dt: datetime) -> int:
    """Microseconds since 1601-01-01 UTC (Chrome/WebKit time)."""
    return int((dt - CHROME_EPOCH) / timedelta(microseconds=1))


def from_chrome_time(us: int) -> datetime:
    return CHROME_EPOCH + timedelta(microseconds=us)


class ChromeHistory(Profile):
    name = "chrome-history"
    db_filename = "History"

    def schema(self):
        return [
            """CREATE TABLE urls(id INTEGER PRIMARY KEY AUTOINCREMENT, url LONGVARCHAR,
               title LONGVARCHAR, visit_count INTEGER DEFAULT 0 NOT NULL,
               typed_count INTEGER DEFAULT 0 NOT NULL, last_visit_time INTEGER NOT NULL,
               hidden INTEGER DEFAULT 0 NOT NULL)""",
            """CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER NOT NULL,
               visit_time INTEGER NOT NULL, from_visit INTEGER, transition INTEGER DEFAULT 0 NOT NULL,
               segment_id INTEGER, visit_duration INTEGER DEFAULT 0 NOT NULL)""",
            "CREATE INDEX urls_url_index ON urls (url)",
            "CREATE INDEX visits_url_index ON visits (url)",
            "CREATE INDEX visits_time_index ON visits (visit_time)",
        ]

    def generate_records(self, rng, n, start_time):
        # Derive a private Faker seed from the run's RNG: one --seed still controls everything.
        fake = Faker("en_US")
        fake.seed_instance(rng.getrandbits(64))
        # Real histories revisit the same sites, so build a domain pool and draw from it.
        pool = sorted({fake.domain_name() for _ in range(max(5, n // 20))})
        recs, seen, visit_id = [], set(), 1
        span = timedelta(days=90)
        for uid in range(1, n + 1):
            while True:
                domain = rng.choice(pool)
                url = f"https://{domain}/{fake.uri_path()}/{rng.randint(1, 99999)}"
                if url not in seen:
                    seen.add(url); break
            nvis = rng.randint(1, 8)
            times = sorted(start_time + timedelta(seconds=rng.randint(0, int(span.total_seconds())))
                           for _ in range(nvis))
            visits = []
            for i, t in enumerate(times):
                visits.append({"id": visit_id, "visit_time": to_chrome_time(t),
                               "from_visit": visits[-1]["id"] if i and rng.random() < .3 else 0,
                               "transition": rng.choice([0, 1, 2, 5, 805306368]),
                               "visit_duration": rng.randint(0, 600) * 1_000_000})
                visit_id += 1
            recs.append({"id": uid, "url": url,
                         "title": f"{fake.sentence(nb_words=rng.randint(2, 6)).rstrip('.')} - {domain}",
                         "typed_count": sum(v["transition"] == 1 for v in visits),
                         "last_visit_time": visits[-1]["visit_time"], "visits": visits})
        return recs

    def insert(self, conn, recs):
        for r in recs:
            conn.execute("INSERT INTO urls VALUES(?,?,?,?,?,?,0)",
                         (r["id"], r["url"], r["title"], len(r["visits"]),
                          r["typed_count"], r["last_visit_time"]))
            for v in r["visits"]:
                conn.execute("INSERT INTO visits VALUES(?,?,?,?,?,NULL,?)",
                             (v["id"], r["id"], v["visit_time"], v["from_visit"],
                              v["transition"], v["visit_duration"]))

    def to_ground_truth(self, r):
        return {"record_id": r["id"], "url": r["url"], "title": r["title"],
                "visit_count": len(r["visits"]),
                "timestamp": from_chrome_time(r["last_visit_time"]).strftime("%Y-%m-%dT%H:%M:%S"),
                "visit_ids": [v["id"] for v in r["visits"]]}

    def validate(self, conn, recs):
        errs = []
        n_urls = conn.execute("SELECT COUNT(*) FROM urls").fetchone()[0]
        n_vis = conn.execute("SELECT COUNT(*) FROM visits").fetchone()[0]
        if n_urls != len(recs): errs.append(f"urls rows {n_urls} != {len(recs)}")
        if n_vis != sum(len(r["visits"]) for r in recs): errs.append("visits row count mismatch")
        orphans = conn.execute("SELECT COUNT(*) FROM visits WHERE url NOT IN (SELECT id FROM urls)").fetchone()[0]
        if orphans: errs.append(f"{orphans} orphan visits")
        bad = conn.execute("""SELECT COUNT(*) FROM urls u WHERE visit_count !=
                              (SELECT COUNT(*) FROM visits v WHERE v.url=u.id)""").fetchone()[0]
        if bad: errs.append(f"{bad} urls with wrong visit_count")
        return errs
