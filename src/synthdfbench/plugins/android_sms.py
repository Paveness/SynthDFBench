"""Android SMS provider database (``mmssms.db``) with ground truth.

Member 2 artifact profile. Tables follow the AOSP Telephony provider layout:
``sms``, ``threads``, ``canonical_addresses`` and ``android_metadata``. MMS and
other provider tables are omitted. Values are synthetic; phone numbers use the
fictional NANP 555-0100..0199 range and senders use invented short codes/IDs.

One ground-truth record per ``sms`` row. ``date``/``date_sent`` are implicit-UTC
ISO text; the database stores Unix milliseconds (whole seconds). Bodies include
commas, quotes, apostrophes and emoji on purpose: they exercise CSV export and
text-encoding handling in tools. Score raw exports with the generic CSV
evaluator and ``examples/android-sms-csv-options.json``.
"""

from __future__ import annotations

from contextlib import closing
from datetime import timedelta
from pathlib import Path

from pydantic import Field

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, GroundTruth, Record
from .base import GenerationResult, Generator
from .member2_common import (
    ANCHOR, check_columns, check_integrity, iso, read_only, unix_ms, write_database,
)
from .member3 import _destination

GENERATOR = "sqlite-android-sms"
PROFILE = "android-sms-v1"
FILENAME = "mmssms.db"
PAGE_SIZE = 4096
TYPE_INBOX, TYPE_SENT = 1, 2
CREATOR = "com.google.android.apps.messaging"
SERVICE_CENTER = "+12025550100"

SMS_COLUMNS = (
    "_id", "thread_id", "address", "person", "date", "date_sent", "protocol", "read",
    "status", "type", "reply_path_present", "subject", "body", "service_center",
    "locked", "sub_id", "error_code", "creator", "seen",
)
FIELDS = ("thread_id", "address", "date", "date_sent", "type", "read", "body")

SCHEMA = (
    "CREATE TABLE android_metadata (locale TEXT)",
    """CREATE TABLE sms (_id INTEGER PRIMARY KEY,thread_id INTEGER,address TEXT,
       person INTEGER,date INTEGER,date_sent INTEGER DEFAULT 0,protocol INTEGER,
       read INTEGER DEFAULT 0,status INTEGER DEFAULT -1,type INTEGER,
       reply_path_present INTEGER,subject TEXT,body TEXT,service_center TEXT,
       locked INTEGER DEFAULT 0,sub_id INTEGER DEFAULT -1,error_code INTEGER DEFAULT 0,
       creator TEXT,seen INTEGER DEFAULT 0)""",
    """CREATE TABLE threads (_id INTEGER PRIMARY KEY AUTOINCREMENT,date INTEGER DEFAULT 0,
       message_count INTEGER DEFAULT 0,recipient_ids TEXT,snippet TEXT,
       snippet_cs INTEGER DEFAULT 0,read INTEGER DEFAULT 1,archived INTEGER DEFAULT 0,
       type INTEGER DEFAULT 0,error INTEGER DEFAULT 0,has_attachment INTEGER DEFAULT 0)""",
    "CREATE TABLE canonical_addresses (_id INTEGER PRIMARY KEY AUTOINCREMENT,address TEXT)",
    "CREATE INDEX typeThreadIdIndex ON sms (type, thread_id)",
)

AREA_CODES = (201, 202, 212, 312, 415, 617, 702, 718, 808, 919)
SERVICES = (  # (sender ID, message templates) - invented organisations only
    ("72510", ("Your verification code is {code}. Do not share it with anyone.",
               "{code} is your login code. It expires in 10 minutes.")),
    ("NWBANK", ("NW Bank: a card payment of ${amount} at {shop} was approved.",
                "NW Bank: your one-time PIN is {code}. Never share this PIN.")),
    ("PARCELX", ("ParcelX: your parcel {tracking} is out for delivery today.",
                 "ParcelX: we missed you! Reschedule delivery for {tracking} online.")),
)
CHAT = (
    "hey, are you free later?", "On my way 🚗", "Running 10 mins late, sorry!",
    "Can you send me the notes from today's class?", "Sure, give me a sec",
    "Thanks!! 😊", "Lunch at 12:30? The usual place", "ok see you there",
    "Did you finish the report?", "Almost, just the conclusion left",
    "Call me when you can", "Happy birthday!! 🎉🎂", "lol that's hilarious 😂",
    'He said "it\'s fine", but I\'m not so sure', "Meeting moved to 3pm, room 4B",
    "Bring your laptop, charger, and the USB drive", "Got it 👍",
    "Where did you park?", "Level 2, near the lifts", "Good night 🌙",
    "Can we reschedule to Friday?", "Yes, Friday works", "Pls buy milk & eggs",
    "The wifi password is on the fridge", "I'll transfer you $25 for dinner",
)
SHOPS = ("Tailspin Grocers", "Contoso Cafe", "Fabrikam Books", "Northwind Fuel")


class AndroidSMSOptions(Contract):
    records: int = Field(default=200, strict=True, ge=1, le=50_000)
    contacts: int = Field(default=12, strict=True, ge=1, le=100)
    service_senders: bool = True


def _contacts(rng, count: int, service_senders: bool) -> list[dict]:
    numbers = rng.sample(
        [f"+1{area}55501{n:02d}" for area in AREA_CODES for n in range(100)], count
    )
    people = [{"address": number, "service": None} for number in numbers]
    if service_senders:
        people += [{"address": sender, "service": templates} for sender, templates in SERVICES]
    return people


def generate_messages(rng, count: int, contacts: int, service_senders: bool) -> tuple[list[dict], list[dict]]:
    """Draw every conversation and message before any database is created."""
    people = _contacts(rng, contacts, service_senders)
    weights = [rng.randint(1, 10) if p["service"] is None else 2 for p in people]
    moment = ANCHOR
    messages = []
    for message_id in range(1, count + 1):
        moment += timedelta(seconds=rng.randint(20, 14 * 3600))
        person = rng.choices(range(len(people)), weights)[0]
        templates = people[person]["service"]
        if templates is not None:
            kind = TYPE_INBOX
            body = rng.choice(templates).format(
                code=f"{rng.randint(0, 999_999):06d}", amount=f"{rng.randint(3, 400)}.{rng.randint(0, 99):02d}",
                shop=rng.choice(SHOPS), tracking=f"PX{rng.randint(10**9, 10**10 - 1)}",
            )
        else:
            kind = rng.choice((TYPE_INBOX, TYPE_SENT))
            body = rng.choice(CHAT)
        sent = moment - timedelta(seconds=rng.randint(1, 30)) if kind == TYPE_INBOX else None
        messages.append({"id": message_id, "person": person, "type": kind, "date": moment,
                         "date_sent": sent, "body": body, "locked": int(rng.random() < 0.03)})
    # Most recent incoming messages may still be unread.
    unread_tail = rng.randint(0, min(5, count))
    for message in messages[count - unread_tail:]:
        message["read"] = 0 if message["type"] == TYPE_INBOX else 1
    for message in messages[:count - unread_tail]:
        message["read"] = 1
    # Threads/canonical addresses are numbered by first appearance, as the provider does.
    threads: dict[int, dict] = {}
    for message in messages:
        thread = threads.setdefault(message["person"], {
            "id": len(threads) + 1, "address": people[message["person"]]["address"], "messages": []})
        thread["messages"].append(message)
        message["thread_id"] = thread["id"]
        message["address"] = thread["address"]
    return messages, sorted(threads.values(), key=lambda t: t["id"])


def expected_records(messages: list[dict]) -> list[Record]:
    return [
        Record(record_id=str(m["id"]), fields={
            "thread_id": m["thread_id"], "address": m["address"], "date": iso(m["date"]),
            "date_sent": iso(m["date_sent"]), "type": m["type"], "read": m["read"],
            "body": m["body"],
        })
        for m in messages
    ]


def _database_rows(messages: list[dict], threads: list[dict]):
    sms = []
    for m in messages:
        inbox = m["type"] == TYPE_INBOX
        sms.append((
            m["id"], m["thread_id"], m["address"], None, unix_ms(m["date"]),
            unix_ms(m["date_sent"]) if m["date_sent"] else 0, 0 if inbox else None,
            m["read"], -1, m["type"], 0 if inbox else None, None, m["body"],
            SERVICE_CENTER if inbox else None, m["locked"], 1, 0,
            None if inbox else CREATOR, m["read"],
        ))
    thread_rows, address_rows = [], []
    for thread in threads:
        last = thread["messages"][-1]
        thread_rows.append((
            thread["id"], unix_ms(last["date"]), len(thread["messages"]), str(thread["id"]),
            last["body"], 0, int(all(m["read"] for m in thread["messages"])), 0, 0, 0, 0,
        ))
        address_rows.append((thread["id"], thread["address"]))
    return [
        ("INSERT INTO android_metadata VALUES(?)", [("en_US",)]),
        (f"INSERT INTO sms VALUES({','.join('?' * len(SMS_COLUMNS))})", sms),
        (f"INSERT INTO threads VALUES({','.join('?' * 11)})", thread_rows),
        ("INSERT INTO canonical_addresses VALUES(?,?)", address_rows),
    ]


def validate_truth(truth: GroundTruth) -> None:
    if truth.profile != PROFILE or truth.artifact_type != "sqlite" or not truth.records:
        raise SynthDFBenchError(f"{GENERATOR} requires nonempty {PROFILE} SQLite truth")
    for record in truth.records:
        if set(record.fields) != set(FIELDS):
            raise SynthDFBenchError(f"message {record.record_id!r} has unexpected fields")
        if record.fields["type"] not in (TYPE_INBOX, TYPE_SENT):
            raise SynthDFBenchError(f"message {record.record_id!r} has an unsupported type")


def verify_database(path: Path, truth: GroundTruth) -> None:
    """Independently re-read the file and compare every scored value with truth."""
    validate_truth(truth)
    to_iso = "strftime('%Y-%m-%dT%H:%M:%S', {col} / 1000, 'unixepoch')"
    try:
        with closing(read_only(path)) as con:
            check_integrity(con, "Android SMS")
            check_columns(con, "sms", SMS_COLUMNS, "Android SMS")
            rows = con.execute(
                f"SELECT _id, thread_id, address, {to_iso.format(col='date')}, "
                f"CASE date_sent WHEN 0 THEN NULL ELSE {to_iso.format(col='date_sent')} END, "
                "type, read, body FROM sms ORDER BY _id"
            ).fetchall()
            orphans = con.execute(
                "SELECT COUNT(*) FROM sms WHERE thread_id NOT IN (SELECT _id FROM threads)"
            ).fetchone()[0]
            counts = con.execute(
                "SELECT COUNT(*) FROM threads t WHERE message_count != "
                "(SELECT COUNT(*) FROM sms s WHERE s.thread_id = t._id)"
            ).fetchone()[0]
    except Exception as exc:
        if isinstance(exc, SynthDFBenchError):
            raise
        raise SynthDFBenchError(f"cannot read clean Android SMS database: {exc}") from exc
    if orphans or counts:
        raise SynthDFBenchError("Android SMS threads disagree with their messages")
    actual = [(str(r[0]), dict(zip(FIELDS, r[1:]))) for r in rows]
    expected = [(record.record_id, dict(record.fields)) for record in truth.records]
    if actual != expected:
        raise SynthDFBenchError("Android SMS readback disagrees with pre-insertion truth")


class SQLiteAndroidSMSGenerator(Generator):
    name = GENERATOR
    version = "1.0.0"
    options_model = AndroidSMSOptions

    def generate(self, ctx, options):
        options = self.options_model.model_validate(options.model_dump())
        path = _destination(ctx, FILENAME)
        messages, threads = generate_messages(
            ctx.rng(), options.records, options.contacts, options.service_senders)
        truth = GroundTruth(
            case_id=ctx.case_id, artifact_type="sqlite", profile=PROFILE,
            records=expected_records(messages),
            notes=("Member 2 Android SMS profile: one record per sms row, created before "
                   "insertion and mutation. type 1=inbox, 2=sent. date/date_sent are implicit "
                   "UTC (stored as Unix milliseconds, whole seconds); date_sent is null for "
                   "sent messages (stored 0). Fictional 555-01xx numbers and invented sender "
                   "IDs. Fixed anchor 2026-01-01T00:00:00+00:00."),
        )
        validate_truth(truth)
        write_database(path, page_size=PAGE_SIZE, ddl=SCHEMA, rows=_database_rows(messages, threads))
        verify_database(path, truth)
        ctx.logger.info("generated and verified %d SMS messages in %d threads", len(messages), len(threads))
        return GenerationResult(ArtifactSet(format="sqlite", primary=FILENAME, files=[FILENAME]), truth)
