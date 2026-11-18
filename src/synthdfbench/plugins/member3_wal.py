"""Registered bridges for synthetic offline SQLite database/WAL pairs.

Contributed fixture and mutation algorithms are kept unchanged. Only disposable
copies are opened by SQLite; published WAL files are never checkpointed here.
"""
from __future__ import annotations

import importlib.metadata
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import Field, TypeAdapter, model_validator

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, GroundTruth, MutationChange, Record, Severity
from ..storage import bundle_hashes, safe_file, sha256
from .base import GenerationResult, Generator, MutationResult, Mutator
from .member3 import _copy_exclusively, _destination

FORMAT = "sqlite-wal"
GENERATOR = "sqlite-chrome-wal-damage"
OPERATORS = ("member3-wal-tail-truncation", "member3-wal-partial-frame", "member3-wal-payload-overwrite")


class WALHistoryOptions(Contract):
    records: int = Field(default=1000, strict=True, ge=1, le=100_000,
                         description="Initial URL rows; the final URL count stays the same.")
    transactions: int = Field(default=20, strict=True, ge=1, le=999,
                              description="Committed transactions retained in the uncheckpointed WAL.")
    workload: Literal["title-updates", "mixed"] = Field(default="mixed",
        description="Title updates only, or updates plus URL/visit inserts and deletes.")
    updates_per_transaction: int = Field(default=2, strict=True, ge=1, le=8,
        description="Title updates per mixed transaction; ignored for title-updates.")

    @model_validator(mode="after")
    def enough_distinct_records(self):
        required = self.transactions * (self.updates_per_transaction + 1 if self.workload == "mixed" else 1)
        if self.records < required:
            raise ValueError(f"This WAL workload needs at least {required} initial URL records")
        return self


class WALPayloadOptions(Contract):
    checksum_policy: Literal["preserve", "recompute"] = Field(default="preserve",
        description="Preserve detects damaged frames; recompute is a controlled checksum-valid corruption experiment.")


def inspect_wal_bundle(source: ArtifactSet, directory: Path):
    """Validate the complete declared pair without opening it with SQLite."""
    if source.format != FORMAT or set(source.files) != {source.primary, source.primary + "-wal"}:
        raise SynthDFBenchError("WAL mutations require a sqlite-wal bundle containing exactly the database and its adjacent -wal file")
    database = safe_file(directory, source.primary)
    safe_file(directory, source.primary + "-wal")
    from ..contrib.member3.mutations.wal import read_wal_pair
    try:
        pair = read_wal_pair(database)
    except ValueError as exc:
        raise SynthDFBenchError(f"Invalid clean WAL input: {exc}") from exc
    if not pair.wal.commit_frames:
        raise SynthDFBenchError("Clean WAL input needs at least one complete committed transaction")
    return database, pair


class SQLiteChromeWALDamageGenerator(Generator):
    name = GENERATOR
    version = "1.0.0"
    options_model = WALHistoryOptions

    def generate(self, ctx, options):
        options = self.options_model.model_validate(options.model_dump())
        names = ("history.sqlite", "history.sqlite-wal")
        destinations = [_destination(ctx, name) for name in names]
        try:
            from ..contrib.member3.generators.sqlite.generator import generate
            from ..contrib.member3.generators.sqlite import wal_fixture, wal_mixed_fixture
        except ModuleNotFoundError as exc:
            if exc.name != "faker":
                raise
            raise SynthDFBenchError("sqlite-chrome-wal-damage requires pip install -e '.[member3]'") from exc
        with tempfile.TemporaryDirectory(prefix="sdf-wal-generate-") as temp:
            root = Path(temp)
            baseline = generate("chrome-history", options.records, ctx.seed, str(root / "baseline"))
            fixture_dir = root / "fixture"
            builder = wal_mixed_fixture if options.workload == "mixed" else wal_fixture
            arguments = {"transactions": options.transactions, "seed": ctx.seed}
            if options.workload == "mixed":
                arguments["updates_per_transaction"] = options.updates_per_transaction
            fixture = builder.create_fixture(baseline["db"], baseline["ground_truth"], fixture_dir, **arguments)
            raw_truth = json.loads((fixture_dir / "ground_truth.json").read_bytes())
            records = [Record(record_id=str(row["record_id"]), fields={
                field: row[field] for field in ("url", "title", "visit_count", "timestamp")
            }) for row in raw_truth["records"]]
            for name, destination in zip(("history.db", "history.db-wal"), destinations, strict=True):
                _copy_exclusively(fixture_dir / name, destination)
        artifacts = ArtifactSet(format=FORMAT, primary=names[0], files=list(names))
        inspect_wal_bundle(artifacts, ctx.work_dir)
        notes = {
            "scope": "Final committed URL state of the database AND uncheckpointed WAL; never the earlier baseline truth.",
            "scoring": "One record per urls row; timestamp is last_visit_time in implicit UTC. No per-visit recovery rate is claimed.",
            "workload": options.workload, "faker": importlib.metadata.version("faker"),
            "member3_wal_fixture": fixture,
            "preservation": "Canonical salts/checksums belong only to generated synthetic fixtures. No acquired evidence is canonicalized.",
        }
        ctx.logger.info("generated WAL pair with %s final URL records and %s transactions", len(records), options.transactions)
        return GenerationResult(artifacts=artifacts, ground_truth=GroundTruth(
            case_id=ctx.case_id, artifact_type="sqlite", profile="chrome-history", records=records,
            notes=json.dumps(notes, sort_keys=True, allow_nan=False)))


class _Member3WALMutator(Mutator):
    version = "1.0.0"
    module_name: str
    report_name: str

    def mutate(self, ctx, source, source_dir, severity, options):
        severity = TypeAdapter(Severity).validate_python(severity)
        options = self.options_model.model_validate(options.model_dump())
        original, pair = inspect_wal_bundle(source, source_dir)
        before = bundle_hashes(source_dir, source)
        destinations = {name: _destination(ctx, name, safe_file(source_dir, name)) for name in source.files}
        if severity == 0:
            report = {
                "schema_version": "1.0", "mutation": self.report_name, "operator_version": "1.0",
                "severity": 0.0, "effective_severity": 0.0, "seed": ctx.seed, "seed_used": False,
                "bridge_control_bypass": True, "changes": [], "database_unchanged": True,
                "database_sha256": before[source.primary], "page_size": pair.wal.page_size,
                "original_wal_sha256": before[source.primary + "-wal"],
                "mutated_wal_sha256": before[source.primary + "-wal"],
                "original_wal_size": len(pair.wal.data), "mutated_wal_size": len(pair.wal.data),
                "reason": "Exact pair copy; no frame target discovery needed.",
            }
            if isinstance(options, WALPayloadOptions):
                report["checksum_policy"] = options.checksum_policy
            for name in source.files:
                _copy_exclusively(safe_file(source_dir, name), destinations[name])
        else:
            from ..contrib.member3.mutations import wal_tail_truncation, wal_partial_frame, wal_payload_overwrite
            module = {"wal_tail_truncation": wal_tail_truncation, "wal_partial_frame": wal_partial_frame,
                      "wal_payload_overwrite": wal_payload_overwrite}[self.module_name]
            arguments = {}
            if isinstance(options, WALPayloadOptions):
                if not hasattr(sqlite3.Connection, "deserialize"):
                    raise SynthDFBenchError("WAL payload overwrite requires sqlite3.deserialize and DBSTAT; run doctor --require-dbstat")
                try:
                    with closing(sqlite3.connect(":memory:")) as connection:
                        connection.execute("CREATE VIRTUAL TABLE temp.wal_capability USING dbstat(main)")
                except sqlite3.Error as exc:
                    raise SynthDFBenchError("WAL payload overwrite requires working DBSTAT; run doctor --require-dbstat") from exc
                arguments["checksum_policy"] = options.checksum_policy
            with tempfile.TemporaryDirectory(prefix="sdf-wal-mutate-") as temp:
                result = Path(temp) / "result"
                try:
                    report = module.mutate(original, result, severity, ctx.seed, **arguments)
                except ValueError as exc:
                    raise SynthDFBenchError(f"{self.name}: {exc}") from exc
                for old_name, name in (("corrupted.db", source.primary), ("corrupted.db-wal", source.primary + "-wal")):
                    _copy_exclusively(result / old_name, destinations[name])
        if bundle_hashes(source_dir, source) != before:
            raise SynthDFBenchError("WAL mutator changed the original pair")
        if sha256(destinations[source.primary]) != before[source.primary]:
            raise SynthDFBenchError("WAL mutator changed the main database")
        if (report["original_wal_sha256"] != before[source.primary + "-wal"]
                or report["mutated_wal_sha256"] != sha256(destinations[source.primary + "-wal"])):
            raise SynthDFBenchError("WAL report hashes differ from the pair bytes")
        changes = [MutationChange(file=source.primary + "-wal", operation=change["operation"],
            offset=change["byte_offset"], length=change["byte_end_exclusive"] - change["byte_offset"],
            details=change) for change in report["changes"]]
        ctx.logger.info("%s severity=%s effective=%s ranges=%s", self.name, severity, report["effective_severity"], len(changes))
        return MutationResult(artifacts=source, changes=changes, notes=json.dumps({
            "integration": "Unchanged contributed WAL operator applied to a preserved clean database/WAL pair.",
            "severity_note": "Physical transaction/frame/byte fraction rounded down; not a record-loss percentage.",
            "truth_note": "Truth stays at the final committed clean-pair state after mutation.",
            "wal_report": report,
        }, sort_keys=True, allow_nan=False))


class Member3WALTailTruncationMutator(_Member3WALMutator):
    name = OPERATORS[0]
    module_name = "wal_tail_truncation"
    report_name = "sqlite_wal_tail_truncation"


class Member3WALPartialFrameMutator(_Member3WALMutator):
    name = OPERATORS[1]
    module_name = "wal_partial_frame"
    report_name = "sqlite_wal_partial_final_frame"


class Member3WALPayloadOverwriteMutator(_Member3WALMutator):
    name = OPERATORS[2]
    module_name = "wal_payload_overwrite"
    report_name = "sqlite_wal_frame_payload_overwrite"
    options_model = WALPayloadOptions
