"""Framework bridges for synthetic offline SQLite database/WAL pairs.

The contributed source remains byte-for-byte preserved. These bridges retain
final committed semantic truth, never baseline truth, and submit only evidence.
"""

from __future__ import annotations

import importlib.metadata
import json
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, GroundTruth, MutationChange, Record, Severity
from ..storage import safe_file, sha256
from .base import GenerationResult, Generator, MutationResult, Mutator, PluginContext
from .member3 import _copy_exclusively, _destination


class ChromeWALOptions(Contract):
    records: int = Field(default=100, strict=True, ge=1, le=100_000)
    transactions: int = Field(default=10, strict=True, ge=1, le=999)

    @model_validator(mode="after")
    def sufficient_records(self):
        if self.transactions > self.records:
            raise ValueError("transactions must not exceed records; every update uses a distinct URL")
        return self


class SQLiteChromeWALGenerator(Generator):
    name = "sqlite-chrome-wal"
    version = "1.0.0"
    options_model = ChromeWALOptions

    def generate(self, ctx: PluginContext, options: ChromeWALOptions) -> GenerationResult:
        options = self.options_model.model_validate(options.model_dump())
        database = _destination(ctx, "history.sqlite")
        wal = _destination(ctx, "history.sqlite-wal")
        try:
            from ..contrib.member3.generators.sqlite.generator import generate
            from ..contrib.member3.generators.sqlite.wal_fixture import create_fixture
        except ModuleNotFoundError as exc:
            if exc.name != "faker":
                raise
            raise SynthDFBenchError("sqlite-chrome-wal requires pip install -e '.[member3]'") from exc
        with tempfile.TemporaryDirectory(prefix="synthdfbench-wal-generate-") as directory:
            scratch = Path(directory)
            baseline = generate("chrome-history", options.records, ctx.seed, str(scratch / "baseline"))
            fixture_dir = scratch / "fixture"
            fixture = create_fixture(
                baseline["db"], baseline["ground_truth"], fixture_dir,
                options.transactions, ctx.seed,
            )
            # This file describes every final committed transaction. The earlier
            # baseline_ground_truth.json is deliberately not used as the answer.
            final_truth = json.loads((fixture_dir / "ground_truth.json").read_bytes())
            records = [Record(
                record_id=str(row["record_id"]),
                fields={name: row[name] for name in ("url", "title", "visit_count", "timestamp")},
            ) for row in final_truth["records"]]
            _copy_exclusively(fixture_dir / "history.db", database)
            _copy_exclusively(fixture_dir / "history.db-wal", wal)
        ctx.logger.info("generated offline WAL pair: %s URL rows, %s committed updates",
                        options.records, options.transactions)
        return GenerationResult(
            artifacts=ArtifactSet(format="sqlite-wal", primary=database.name,
                                  files=[database.name, wal.name]),
            ground_truth=GroundTruth(
                case_id=ctx.case_id, artifact_type="sqlite", profile="chrome-history",
                records=records,
                notes=json.dumps({
                    "scope": "Final committed active URL rows, including every WAL title update; not deleted-data recovery.",
                    "truth_source": "Generated semantic records updated from the declared transaction log before mutation.",
                    "timestamp": "Chrome last_visit_time converted to implicit UTC YYYY-MM-DDTHH:MM:SS.",
                    "faker_version": importlib.metadata.version("faker"),
                    "fixture": fixture,
                    "recovery_limit": "Physical availability and recoverability after damage are not asserted by this truth.",
                }, sort_keys=True, allow_nan=False),
            ),
        )


class WALPayloadOptions(Contract):
    checksum_policy: Literal["preserve", "recompute"] = "preserve"


class _WALMutator(Mutator):
    version = "1.0.0"
    operator_module: str

    def mutate(self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
               severity: float, options: BaseModel) -> MutationResult:
        severity = TypeAdapter(Severity).validate_python(severity)
        options = self.options_model.model_validate(options.model_dump())
        wal_name = source.primary + "-wal"
        if source.format != "sqlite-wal" or set(source.files) != {source.primary, wal_name}:
            raise SynthDFBenchError(f"{self.name} requires an offline sqlite-wal database/WAL pair")
        original = safe_file(source_dir, source.primary)
        original_wal = safe_file(source_dir, wal_name)
        destination = _destination(ctx, source.primary, original)
        destination_wal = _destination(ctx, wal_name, original_wal)
        from ..contrib.member3.mutations.wal import read_wal_pair

        try:
            # Validate exact offline evidence bytes without opening them in SQLite.
            pair = read_wal_pair(original)
            if severity == 0:
                report = {
                    "mutation": self.operator_module, "severity": 0.0,
                    "effective_severity": 0.0, "seed": ctx.seed, "seed_used": False,
                    "bridge_control_bypass": True, "database_unchanged": True,
                    "database_sha256": sha256(original),
                    "original_wal_sha256": sha256(original_wal),
                    "mutated_wal_sha256": sha256(original_wal), "changes": [],
                    "original_frames": len(pair.wal.frames),
                    "original_transactions": len(pair.wal.commit_frames),
                    "reason": "Exact byte control; no page-discovery or damage operator invoked.",
                }
                _copy_exclusively(original, destination)
                _copy_exclusively(original_wal, destination_wal)
            else:
                from ..contrib.member3.mutations import (
                    wal_partial_frame, wal_payload_overwrite, wal_tail_truncation,
                )
                module = {
                    "sqlite_wal_tail_truncation": wal_tail_truncation,
                    "sqlite_wal_partial_final_frame": wal_partial_frame,
                    "sqlite_wal_frame_payload_overwrite": wal_payload_overwrite,
                }[self.operator_module]
                with tempfile.TemporaryDirectory(prefix="synthdfbench-wal-mutate-") as directory:
                    scratch = Path(directory) / "damaged"
                    extra = {"checksum_policy": options.checksum_policy} if isinstance(options, WALPayloadOptions) else {}
                    report = module.mutate(original, scratch, severity, ctx.seed, **extra)
                    _copy_exclusively(scratch / "corrupted.db", destination)
                    _copy_exclusively(scratch / "corrupted.db-wal", destination_wal)
        except ValueError as exc:
            raise SynthDFBenchError(f"{self.name}: {exc}") from exc
        changes = [MutationChange(
            file=wal_name, operation=entry["operation"], offset=entry["byte_offset"],
            length=entry["byte_end_exclusive"] - entry["byte_offset"], details=entry,
        ) for entry in report["changes"]]
        ctx.logger.info("%s severity=%s changed WAL ranges=%s", self.name, severity, len(changes))
        return MutationResult(
            artifacts=source, changes=changes,
            notes=json.dumps({
                "member3_report": report,
                "scope": "Main database retained exactly; only WAL bytes are mutated.",
                "scoring": "Final committed pre-damage truth retained. Physical severity is not an expected recall loss.",
            }, sort_keys=True, allow_nan=False),
        )


class SQLiteWALTailTruncationMutator(_WALMutator):
    name = "sqlite-wal-tail-truncate"
    operator_module = "sqlite_wal_tail_truncation"


class SQLiteWALPartialFrameMutator(_WALMutator):
    name = "sqlite-wal-partial-frame"
    operator_module = "sqlite_wal_partial_final_frame"


class SQLiteWALPayloadOverwriteMutator(_WALMutator):
    name = "sqlite-wal-payload-overwrite"
    operator_module = "sqlite_wal_frame_payload_overwrite"
    options_model = WALPayloadOptions
