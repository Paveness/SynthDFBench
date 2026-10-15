"""Small integration examples, not research-grade browser or disk-image plugins."""

from __future__ import annotations

import csv
import shutil
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, GroundTruth, Metrics, Record
from ..storage import safe_file
from .base import (
    EvaluationResult, Evaluator, GenerationResult, Generator, ImageBuilder,
    MutationResult, Mutator, PluginContext,
)


class SQLiteDemoOptions(Contract):
    records: int = Field(default=10, strict=True, ge=1, le=100_000)


class SQLiteDemoGenerator(Generator):
    name = "sqlite-demo"
    version = "1.0.0"
    options_model = SQLiteDemoOptions

    def generate(self, ctx: PluginContext, options: SQLiteDemoOptions) -> GenerationResult:
        rng = ctx.rng()
        epoch = datetime(2025, 1, 1, tzinfo=timezone.utc)
        records = [
            Record(
                record_id=str(index),
                fields={
                    "url": f"https://example.test/page/{rng.randrange(1, 1000)}",
                    "title": f"Synthetic page {index}",
                    "visit_count": rng.randrange(1, 10),
                    "visited_at": (epoch + timedelta(seconds=rng.randrange(31_536_000)))
                    .isoformat(),
                },
            )
            for index in range(1, options.records + 1)
        ]
        path = ctx.work_dir / "history.sqlite"
        # Explicitly close the connection before hashing or copying on Windows.
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA page_size=4096")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute(
                "CREATE TABLE visits (record_id TEXT PRIMARY KEY, url TEXT NOT NULL, "
                "title TEXT NOT NULL, visit_count INTEGER NOT NULL, visited_at TEXT NOT NULL)"
            )
            connection.executemany(
                "INSERT INTO visits VALUES (?, ?, ?, ?, ?)",
                [
                    (record.record_id, record.fields["url"], record.fields["title"],
                     record.fields["visit_count"], record.fields["visited_at"])
                    for record in records
                ],
            )
            connection.commit()
            if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise SynthDFBenchError("generated SQLite database failed integrity_check")
        finally:
            connection.close()
        ctx.logger.info("generated %s synthetic SQLite records", len(records))
        return GenerationResult(
            artifacts=ArtifactSet(format="sqlite", primary=path.name, files=[path.name]),
            ground_truth=GroundTruth(
                case_id=ctx.case_id, artifact_type="sqlite", profile="demo-history-v1",
                records=records,
                notes="Synthetic integration schema; not a Chrome History schema.",
            ),
        )


class NoOpMutator(Mutator):
    name = "noop"
    version = "1.0.0"

    def mutate(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        severity: float, options: BaseModel,
    ) -> MutationResult:
        if severity != 0:
            raise SynthDFBenchError("noop only supports severity 0; select a real mutation plugin")
        for name in source.files:
            destination = ctx.work_dir.joinpath(*name.split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_file(source_dir, name), destination)
        return MutationResult(
            artifacts=source, changes=[], notes="Baseline control: exact copy; no corruption.",
        )


class ZipBundleBuilder(ImageBuilder):
    name = "zip-bundle"
    version = "1.0.0"

    def build(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        options: BaseModel,
    ) -> ArtifactSet:
        path = ctx.work_dir / "evidence.zip"
        with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_STORED) as archive:
            for name in sorted(source.files):
                entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                # Fixed metadata and no compression avoid timestamps/zlib variability.
                with safe_file(source_dir, name).open("rb") as source_stream:
                    with archive.open(entry, "w", force_zip64=True) as destination:
                        shutil.copyfileobj(source_stream, destination)
        return ArtifactSet(format="zip", primary=path.name, files=[path.name])


def csv_value(value: object) -> str:
    if isinstance(value, (dict, list)):
        raise SynthDFBenchError("demo-csv accepts scalar ground-truth fields only")
    if isinstance(value, bool):
        return str(value).lower()
    return "" if value is None else str(value)


class DemoCSVEvaluator(Evaluator):
    name = "demo-csv"
    version = "1.0.0"

    def evaluate(
        self, ctx: PluginContext, truth: GroundTruth, results_path: Path,
        options: BaseModel,
    ) -> EvaluationResult:
        expected = {record.record_id: record.fields for record in truth.records}
        columns = {"record_id"}
        for fields in expected.values():
            columns.update(fields)
        seen: set[str] = set()
        true_positives = 0
        with results_path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if (
                reader.fieldnames is None
                or len(reader.fieldnames) != len(set(reader.fieldnames))
                or not columns.issubset(reader.fieldnames)
            ):
                raise SynthDFBenchError(f"CSV requires unique headers including: {sorted(columns)}")
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise SynthDFBenchError(f"malformed CSV row at line {reader.line_num}")
                record_id = row["record_id"]
                if not record_id or record_id in seen:
                    raise SynthDFBenchError(f"empty or duplicate CSV record_id at line {reader.line_num}")
                seen.add(record_id)
                fields = expected.get(record_id)
                if fields is not None and all(row[key] == csv_value(value) for key, value in fields.items()):
                    true_positives += 1
        return EvaluationResult(
            metrics=Metrics.from_counts(
                true_positives, len(seen) - true_positives, len(expected) - true_positives,
            ),
            matching_policy=(
                "Exact record_id and every ground-truth scalar field after canonical string "
                "conversion; duplicate IDs rejected; wrong fields count as one FP and one FN; "
                "extra CSV columns ignored; undefined metric denominators yield 0."
            ),
        )

