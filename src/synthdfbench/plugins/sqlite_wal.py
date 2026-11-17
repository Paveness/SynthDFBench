"""Bridges to Member 3's synthetic WAL fixture and tail-truncation operator."""
from __future__ import annotations
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from pydantic import Field, TypeAdapter, model_validator
from ..adapters.csv_adapter import CSVAdapterOptions
from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, EmptyOptions, GroundTruth, MutationChange, Record, Severity
from ..storage import safe_file
from ..wal_models import TASK_ID, WalFixtureMetadata, WalURLRecord
from .base import Evaluator, GenerationResult, Generator, MutationResult, Mutator
from .member3 import _copy_exclusively, _destination
from .result_evaluators import GenericCSVEvaluator

GENERATOR = "sqlite-chrome-wal"
MUTATOR = "sqlite-wal-tail-truncate"
EVALUATOR = "sqlite-wal-urls-csv"
PROFILE = "chrome-wal-urls-v1"
FIELDS = ("url", "title", "visit_count", "timestamp")
MATCHING_POLICY = (TASK_ID + ": exact id, URL, title, integer visit count and Chrome microsecond timestamp normalized to UTC; "
    "Record-level one-to-one exact comparison after explicitly configured scalar normalization; "
    "match_fields=['record_id']; compare_fields=['url', 'title', 'visit_count', 'timestamp']; "
    "duplicate_policy=count-fp. Wrong fields count as one FP and one FN; each truth key contributes at "
    "most one TP; all remaining output rows count as FP. Extra columns are ignored. "
    "Undefined metric denominators yield 0. See diagnostics for partial task scope "
    "and all effective normalization options.")
CSV_OPTIONS = {
    "column_map": {"record_id": "id", "timestamp": "last_visit_time"},
    "match_fields": ["record_id"], "compare_fields": list(FIELDS),
    "field_types": {"visit_count": "integer"},
    "timestamp_fields": {"timestamp": {"truth_format": "iso8601", "result_format": "chrome_us", "naive_timezone": "UTC"}},
    "duplicate_policy": "count-fp",
}

class ChromeWALOptions(Contract):
    records: int = Field(default=20, strict=True, ge=1, le=100_000)
    transactions: int = Field(default=10, strict=True, ge=1, le=999)

    @model_validator(mode="after")
    def sufficient_records(self):
        if self.transactions > self.records:
            raise ValueError("transactions must not exceed records; each updates a distinct URL")
        return self

def records_for_truth(rows):
    return [Record(record_id=str(row.record_id), fields={field: getattr(row, field) for field in FIELDS}) for row in rows]

class SQLiteChromeWALGenerator(Generator):
    name = GENERATOR
    version = "1.0.0"
    options_model = ChromeWALOptions

    def generate(self, ctx, options):
        options = self.options_model.model_validate(options.model_dump())
        try:
            from ..contrib.member3.generators.sqlite.generator import generate
            from ..contrib.member3.generators.sqlite.wal_fixture import create_fixture
        except ModuleNotFoundError as exc:
            if exc.name != "faker":
                raise
            raise SynthDFBenchError("sqlite-chrome-wal requires the optional member3 dependency") from exc
        if any(character in str(ctx.work_dir) for character in ("#", "?", "%")):
            raise SynthDFBenchError("WAL fixture scratch path cannot contain #, ? or %; choose a different output directory")
        with tempfile.TemporaryDirectory(prefix="synthdfbench-wal-generate-", dir=ctx.work_dir) as directory:
            scratch = Path(directory)
            generated = generate("chrome-history", options.records, ctx.seed, str(scratch / "baseline"))
            fixture_dir = scratch / "fixture"
            # Member 3 uses SQLite file: URIs; # in the default temp path is
            # interpreted as a fragment. Only this child gets an owned safe temp.
            environment = dict(os.environ, TMP=str(scratch), TEMP=str(scratch), TMPDIR=str(scratch))
            bootstrap = "import sys; from synthdfbench.contrib.member3.generators.sqlite.wal_fixture import create_fixture; create_fixture(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5]))"
            try:
                process = subprocess.run([sys.executable, "-c", bootstrap, str(generated["db"]),
                                          str(generated["ground_truth"]), str(fixture_dir),
                                          str(options.transactions), str(ctx.seed)], capture_output=True, text=True,
                                         env=environment, timeout=600)
            except subprocess.TimeoutExpired as exc:
                raise SynthDFBenchError("WAL fixture generation exceeded 10 minutes") from exc
            if process.returncode:
                raise SynthDFBenchError("WAL fixture generation failed: " + process.stderr.strip()[-4000:])
            fixture = json.loads((fixture_dir / "fixture.json").read_bytes())
            baseline = json.loads((fixture_dir / "baseline_ground_truth.json").read_bytes())
            final = json.loads((fixture_dir / "ground_truth.json").read_bytes())
            def rows(raw):
                return [WalURLRecord.model_validate({key: row[key] for key in ("record_id", *FIELDS)}) for row in raw["records"]]
            metadata = WalFixtureMetadata(baseline_records=rows(baseline), transactions=fixture["transaction_log"])
            final_rows = rows(final)
            _copy_exclusively(fixture_dir / "history.db", _destination(ctx, "history.sqlite"))
            _copy_exclusively(fixture_dir / "history.db-wal", _destination(ctx, "history.sqlite-wal"))
        truth = GroundTruth(case_id=ctx.case_id, artifact_type="sqlite", profile=PROFILE,
            records=records_for_truth(final_rows),
            notes=json.dumps({
                "scope": "Original fully committed synthetic URL state before damage; UTC timestamp. Active rows only, not deleted-record recovery.",
                "fixture": fixture["fixture"], "fixture_version": fixture["fixture_version"],
                "sqlite_version": fixture["sqlite_version"], "faker_version": importlib.metadata.version("faker"),
                "salt_policy": fixture["salt_policy"], "wal_checksum_byteorder": fixture["wal_checksum_byteorder"],
                "database_not_checkpointed_after_updates": fixture["database_not_checkpointed_after_updates"],
            }, sort_keys=True, allow_nan=False))
        return GenerationResult(ArtifactSet(format="sqlite-wal", primary="history.sqlite", files=["history.sqlite", "history.sqlite-wal"]), truth, metadata)

class SQLiteWALTailTruncationMutator(Mutator):
    name = MUTATOR
    version = "1.0.0"

    def mutate(self, ctx, source, source_dir, severity, options):
        severity = TypeAdapter(Severity).validate_python(severity)
        self.options_model.model_validate(options.model_dump())
        if source.format != "sqlite-wal" or source.primary != "history.sqlite" or set(source.files) != {"history.sqlite", "history.sqlite-wal"}:
            raise SynthDFBenchError("sqlite-wal-tail-truncate requires exactly history.sqlite and adjacent history.sqlite-wal")
        original = safe_file(source_dir, source.primary)
        safe_file(source_dir, "history.sqlite-wal")
        from ..contrib.member3.mutations.wal_tail_truncation import mutate
        try:
            with tempfile.TemporaryDirectory(prefix="synthdfbench-wal-mutate-") as directory:
                scratch = Path(directory) / "changed"
                report = mutate(original, scratch, severity, ctx.seed)
                if severity > 0 and not report["transactions_removed"]:
                    raise SynthDFBenchError("positive severity removes no complete transactions; increase severity")
                _copy_exclusively(scratch / "corrupted.db", _destination(ctx, "history.sqlite", original))
                _copy_exclusively(scratch / "corrupted.db-wal", _destination(ctx, "history.sqlite-wal"))
        except (ValueError, OSError) as exc:
            raise SynthDFBenchError(f"{self.name}: {exc}") from exc
        changes = [MutationChange(file="history.sqlite-wal", operation="truncate", offset=item["byte_offset"],
                    length=item["bytes_removed"], details=item) for item in report["changes"]]
        return MutationResult(source, changes, json.dumps({"member3_report": report,
            "scope": "Complete latest committed WAL transactions removed; main database unchanged."}, sort_keys=True))

class SQLiteWALURLsCSVEvaluator(Evaluator):
    name = EVALUATOR
    version = "1.0.0"
    options_model = EmptyOptions

    def evaluate(self, ctx, truth, results_path, options):
        self.options_model.model_validate(options.model_dump())
        if truth.profile != PROFILE or truth.artifact_type != "sqlite" or not truth.records:
            raise SynthDFBenchError("sqlite-wal-urls-csv requires the validated WAL task target")
        result = GenericCSVEvaluator().evaluate(ctx, truth, results_path, CSVAdapterOptions(**CSV_OPTIONS))
        metrics = result.metrics
        diagnostics = dict(result.diagnostics or {})
        diagnostics["wal_task"] = {"task_id": TASK_ID, "expected_rows": len(truth.records),
            "outcome": "pass" if metrics.true_positives == len(truth.records) and not metrics.false_positives and not metrics.false_negatives else "fail"}
        return replace(result, diagnostics=diagnostics,
            matching_policy=MATCHING_POLICY)
