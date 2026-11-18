"""Chrome-style download history (``History`` downloads tables) with ground truth.

Member 2 artifact profile. The database follows the shape of Chrome's History
``downloads``, ``downloads_url_chains`` and ``downloads_slices`` tables. It is a
standalone downloads-only History file: ``urls``/``visits`` are produced by the
separate Chrome history generators. Column semantics follow Chromium's history
download code (state, danger and interrupt-reason codes); values are synthetic.

One ground-truth record per ``downloads`` row. Timestamps are implicit-UTC ISO
text; the database stores Chrome microseconds since 1601. Use the generic CSV
evaluator with ``examples/chrome-downloads-csv-options.json`` for raw exports.
"""

from __future__ import annotations

import uuid
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from pydantic import Field

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, GroundTruth, Record
from .base import GenerationResult, Generator
from .member2_common import (
    ANCHOR, check_columns, check_integrity, chrome_us, iso, read_only, write_database,
)
from .member3 import _destination

GENERATOR = "sqlite-chrome-downloads"
PROFILE = "chrome-downloads-v1"
FILENAME = "History"
PAGE_SIZE = 4096

# Chromium history DB values (history::DownloadState / DownloadInterruptReason / DownloadDangerType).
STATE_COMPLETE, STATE_CANCELLED, STATE_INTERRUPTED = 1, 2, 4
REASON_NONE, REASON_USER_CANCELED = 0, 40
NETWORK_REASONS = (20, 21, 22)  # failed, timeout, disconnected
DANGER_NOT_DANGEROUS, DANGER_USER_VALIDATED = 0, 6

DOWNLOAD_COLUMNS = (
    "id", "guid", "current_path", "target_path", "start_time", "received_bytes",
    "total_bytes", "state", "danger_type", "interrupt_reason", "hash", "end_time",
    "opened", "last_access_time", "transient", "referrer", "site_url",
    "embedder_download_data", "tab_url", "tab_referrer_url", "http_method",
    "by_ext_id", "by_ext_name", "by_web_app_id", "etag", "last_modified",
    "mime_type", "original_mime_type",
)
FIELDS = (
    "guid", "url", "original_url", "url_chain_length", "target_path", "current_path",
    "start_time", "end_time", "last_access_time", "received_bytes", "total_bytes",
    "state", "danger_type", "interrupt_reason", "opened", "referrer", "tab_url",
    "mime_type", "hash",
)

SCHEMA = (
    """CREATE TABLE downloads (id INTEGER PRIMARY KEY,guid VARCHAR NOT NULL,
       current_path LONGVARCHAR NOT NULL,target_path LONGVARCHAR NOT NULL,
       start_time INTEGER NOT NULL,received_bytes INTEGER NOT NULL,
       total_bytes INTEGER NOT NULL,state INTEGER NOT NULL,danger_type INTEGER NOT NULL,
       interrupt_reason INTEGER NOT NULL,hash BLOB NOT NULL,end_time INTEGER NOT NULL,
       opened INTEGER NOT NULL,last_access_time INTEGER NOT NULL,transient INTEGER NOT NULL,
       referrer VARCHAR NOT NULL,site_url VARCHAR NOT NULL,
       embedder_download_data VARCHAR NOT NULL,tab_url VARCHAR NOT NULL,
       tab_referrer_url VARCHAR NOT NULL,http_method VARCHAR NOT NULL,
       by_ext_id VARCHAR NOT NULL,by_ext_name VARCHAR NOT NULL,
       by_web_app_id VARCHAR NOT NULL,etag VARCHAR NOT NULL,
       last_modified VARCHAR NOT NULL,mime_type VARCHAR(255) NOT NULL,
       original_mime_type VARCHAR(255) NOT NULL)""",
    """CREATE TABLE downloads_url_chains (id INTEGER NOT NULL,chain_index INTEGER NOT NULL,
       url LONGVARCHAR NOT NULL, PRIMARY KEY (id, chain_index) )""",
    """CREATE TABLE downloads_slices (download_id INTEGER NOT NULL,offset INTEGER NOT NULL,
       received_bytes INTEGER NOT NULL,finished INTEGER NOT NULL DEFAULT 0,
       PRIMARY KEY (download_id, offset) )""",
)

# (extension, MIME type, minimum bytes, maximum bytes, executable?)
FILE_TYPES = (
    ("pdf", "application/pdf", 40_000, 8_000_000, False),
    ("zip", "application/zip", 200_000, 250_000_000, False),
    ("exe", "application/x-msdownload", 1_000_000, 180_000_000, True),
    ("msi", "application/x-msi", 2_000_000, 120_000_000, True),
    ("jpg", "image/jpeg", 60_000, 9_000_000, False),
    ("png", "image/png", 20_000, 4_000_000, False),
    ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", 15_000, 3_000_000, False),
    ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", 10_000, 5_000_000, False),
    ("mp4", "video/mp4", 2_000_000, 900_000_000, False),
    ("csv", "text/csv", 1_000, 2_000_000, False),
)
STEMS = (
    "invoice", "statement", "report", "setup", "installer", "photo", "scan",
    "budget", "driver", "presentation", "backup", "notes", "receipt", "contract",
    "timetable", "screenshot", "dataset", "manual", "update", "slides",
)
# RFC 2606 / RFC 6761 reserved names: realistic structure, never a real site.
SITES = (
    "files.northwind.example", "cdn.contoso.example", "downloads.fabrikam.example",
    "portal.school.example", "mail.webmail.example", "drive.cloudbox.example",
    "shop.tailspin.example", "support.adatum.example", "media.photohub.example",
    "releases.opensoft.example",
)
CDN_HOSTS = ("dl1.edge-cdn.example", "dl2.edge-cdn.example", "objects.blobstore.example")


class ChromeDownloadsOptions(Contract):
    records: int = Field(default=200, strict=True, ge=1, le=50_000)
    username: str = Field(default="user01", pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,31}$")


def generate_downloads(rng, count: int, username: str) -> list[dict]:
    """Draw every download before any database is created."""
    downloads_dir = f"C:\\Users\\{username}\\Downloads\\"
    used_names: dict[str, int] = {}
    moment = ANCHOR
    result = []
    for download_id in range(1, count + 1):
        moment += timedelta(seconds=rng.randint(60, 36 * 3600))
        ext, mime, low, high, executable = rng.choice(FILE_TYPES)
        stem = f"{rng.choice(STEMS)}_{rng.randint(1, 9999)}" if rng.random() < 0.7 else rng.choice(STEMS)
        name = f"{stem}.{ext}"
        if name in used_names:  # Chrome uniquifies a repeated name as "stem (n).ext"
            used_names[name] += 1
            name = f"{stem} ({used_names[f'{stem}.{ext}']}).{ext}"
        else:
            used_names[name] = 0
        site = rng.choice(SITES)
        page = f"https://{site}/{rng.choice(('files', 'docs', 'get', 'share', 'library'))}/{rng.randint(100, 99999)}"
        direct = f"https://{site}/download/{stem}.{ext}"
        if rng.random() < 0.35:  # redirect through a CDN
            chain = [f"https://{site}/dl?id={rng.randint(10_000, 999_999)}",
                     f"https://{rng.choice(CDN_HOSTS)}/{uuid.UUID(int=rng.getrandbits(128)).hex}/{stem}.{ext}"]
        else:
            chain = [direct]
        total = rng.randint(low, high)
        roll = rng.random()
        target = downloads_dir + name
        seconds = max(1, total // rng.randint(500_000, 12_000_000))
        if roll < 0.82:
            state, reason, received = STATE_COMPLETE, REASON_NONE, total
            current = target
            end = moment + timedelta(seconds=seconds)
            digest = rng.getrandbits(256).to_bytes(32, "big").hex()
        elif roll < 0.91:
            state, reason = STATE_CANCELLED, REASON_USER_CANCELED
            received = rng.randint(0, total - 1)
            current = ""  # Chrome removes the partial file on cancel
            end = moment + timedelta(seconds=max(1, seconds * received // total))
            digest = ""
        else:
            state, reason = STATE_INTERRUPTED, rng.choice(NETWORK_REASONS)
            received = rng.randint(0, total - 1)
            current = target + ".crdownload"  # partial file kept for resumption
            end = moment + timedelta(seconds=max(1, seconds * received // total))
            digest = ""
        danger = DANGER_USER_VALIDATED if executable and state == STATE_COMPLETE else DANGER_NOT_DANGEROUS
        opened = 1 if state == STATE_COMPLETE and rng.random() < 0.55 else 0
        accessed = end + timedelta(seconds=rng.randint(5, 7200)) if opened else None
        result.append({
            "id": download_id,
            "guid": str(uuid.UUID(int=rng.getrandbits(128), version=4)).upper(),
            "chain": chain, "target_path": target, "current_path": current,
            "start": moment, "end": end, "accessed": accessed,
            "received": received, "total": total, "state": state, "danger": danger,
            "reason": reason, "opened": opened, "hash": digest,
            "referrer": page, "tab_url": page, "mime": mime,
            "etag": f'"{rng.getrandbits(48):012x}"' if rng.random() < 0.6 else "",
        })
        moment = end
    return result


def expected_records(downloads: list[dict]) -> list[Record]:
    return [
        Record(record_id=str(d["id"]), fields={
            "guid": d["guid"], "url": d["chain"][-1], "original_url": d["chain"][0],
            "url_chain_length": len(d["chain"]), "target_path": d["target_path"],
            "current_path": d["current_path"], "start_time": iso(d["start"]),
            "end_time": iso(d["end"]), "last_access_time": iso(d["accessed"]),
            "received_bytes": d["received"], "total_bytes": d["total"],
            "state": d["state"], "danger_type": d["danger"],
            "interrupt_reason": d["reason"], "opened": d["opened"],
            "referrer": d["referrer"], "tab_url": d["tab_url"],
            "mime_type": d["mime"], "hash": d["hash"],
        })
        for d in downloads
    ]


def _database_rows(downloads: list[dict]):
    rows, chains = [], []
    for d in downloads:
        rows.append((
            d["id"], d["guid"], d["current_path"], d["target_path"], chrome_us(d["start"]),
            d["received"], d["total"], d["state"], d["danger"], d["reason"],
            bytes.fromhex(d["hash"]), chrome_us(d["end"]), d["opened"],
            chrome_us(d["accessed"]) if d["accessed"] else 0, 0, d["referrer"], "", "",
            d["tab_url"], "", "", "", "", "", d["etag"], "", d["mime"], d["mime"],
        ))
        chains.extend((d["id"], index, url) for index, url in enumerate(d["chain"]))
    placeholders = ",".join("?" * len(DOWNLOAD_COLUMNS))
    return [
        (f"INSERT INTO downloads VALUES({placeholders})", rows),
        ("INSERT INTO downloads_url_chains VALUES(?,?,?)", chains),
    ]


def validate_truth(truth: GroundTruth) -> None:
    if truth.profile != PROFILE or truth.artifact_type != "sqlite" or not truth.records:
        raise SynthDFBenchError(f"{GENERATOR} requires nonempty {PROFILE} SQLite truth")
    for record in truth.records:
        if set(record.fields) != set(FIELDS):
            raise SynthDFBenchError(f"download {record.record_id!r} has unexpected fields")


def verify_database(path: Path, truth: GroundTruth) -> None:
    """Independently re-read the file and compare every scored value with truth."""
    validate_truth(truth)
    try:
        with closing(read_only(path)) as con:
            check_integrity(con, "Chrome downloads")
            check_columns(con, "downloads", DOWNLOAD_COLUMNS, "Chrome downloads")
            epoch = "datetime(({col} / 1000000) - 11644473600, 'unixepoch')"
            rows = con.execute(
                "SELECT d.id, d.guid, d.target_path, d.current_path, "
                f"strftime('%Y-%m-%dT%H:%M:%S', {epoch.format(col='d.start_time')}), "
                f"strftime('%Y-%m-%dT%H:%M:%S', {epoch.format(col='d.end_time')}), "
                "CASE d.last_access_time WHEN 0 THEN NULL ELSE "
                f"strftime('%Y-%m-%dT%H:%M:%S', {epoch.format(col='d.last_access_time')}) END, "
                "d.received_bytes, d.total_bytes, d.state, d.danger_type, d.interrupt_reason, "
                "d.opened, d.referrer, d.tab_url, d.mime_type, lower(hex(d.hash)), "
                "(SELECT url FROM downloads_url_chains c WHERE c.id=d.id ORDER BY chain_index LIMIT 1), "
                "(SELECT url FROM downloads_url_chains c WHERE c.id=d.id ORDER BY chain_index DESC LIMIT 1), "
                "(SELECT COUNT(*) FROM downloads_url_chains c WHERE c.id=d.id) "
                "FROM downloads d ORDER BY d.id"
            ).fetchall()
    except Exception as exc:  # sqlite3.Error or a missing file
        if isinstance(exc, SynthDFBenchError):
            raise
        raise SynthDFBenchError(f"cannot read clean Chrome downloads database: {exc}") from exc
    actual = [
        (str(r[0]), {"guid": r[1], "target_path": r[2], "current_path": r[3], "start_time": r[4],
                     "end_time": r[5], "last_access_time": r[6], "received_bytes": r[7],
                     "total_bytes": r[8], "state": r[9], "danger_type": r[10],
                     "interrupt_reason": r[11], "opened": r[12], "referrer": r[13],
                     "tab_url": r[14], "mime_type": r[15], "hash": r[16],
                     "original_url": r[17], "url": r[18], "url_chain_length": r[19]})
        for r in rows
    ]
    expected = [(record.record_id, dict(record.fields)) for record in truth.records]
    if actual != expected:
        raise SynthDFBenchError("Chrome downloads readback disagrees with pre-insertion truth")


class SQLiteChromeDownloadsGenerator(Generator):
    name = GENERATOR
    version = "1.0.0"
    options_model = ChromeDownloadsOptions

    def generate(self, ctx, options):
        options = self.options_model.model_validate(options.model_dump())
        path = _destination(ctx, FILENAME)
        downloads = generate_downloads(ctx.rng(), options.records, options.username)
        truth = GroundTruth(
            case_id=ctx.case_id, artifact_type="sqlite", profile=PROFILE,
            records=expected_records(downloads),
            notes=("Member 2 Chrome downloads profile: one record per downloads row, created "
                   "before insertion and mutation. url is the final redirect-chain entry and "
                   "original_url the first. Times are implicit UTC (stored as Chrome "
                   "microseconds since 1601, whole seconds). hash is lowercase hex, empty "
                   "when Chrome stores no hash. Downloads-only History file; synthetic "
                   "reserved .example domains. Fixed anchor 2026-01-01T00:00:00+00:00."),
        )
        validate_truth(truth)
        write_database(path, page_size=PAGE_SIZE, ddl=SCHEMA, rows=_database_rows(downloads))
        verify_database(path, truth)
        ctx.logger.info("generated and verified %d Chrome downloads", len(truth.records))
        return GenerationResult(ArtifactSet(format="sqlite", primary=FILENAME, files=[FILENAME]), truth)
