"""Framework bridges for the reviewed teammate generator and standalone mutators.

The contributed algorithms live in an isolated namespace. Optional Faker imports
occur only when the Chrome generator is invoked, so base installations still work.
"""

from __future__ import annotations

import importlib.metadata
import json
import shutil
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field, TypeAdapter

from ..errors import SynthDFBenchError
from ..models import ArtifactSet, Contract, GroundTruth, MutationChange, Record, Severity
from ..storage import safe_file
from .base import GenerationResult, Generator, MutationResult, Mutator, PluginContext
from .sqlite_tail_truncate import inspect_standalone_sqlite


class ChromeHistoryOptions(Contract):
    records: int = Field(default=1000, strict=True, ge=1, le=100_000)


def _destination(ctx: PluginContext, name: str, original: Path | None = None) -> Path:
    destination = ctx.work_dir.joinpath(*name.split("/"))
    if not destination.resolve().is_relative_to(ctx.work_dir.resolve()):
        raise SynthDFBenchError("output must be inside the plugin work directory")
    cursor = destination
    while cursor != ctx.work_dir:
        if cursor.is_symlink():
            raise SynthDFBenchError("symlink not permitted in plugin output")
        cursor = cursor.parent
    if original is not None and destination.resolve() == original.resolve():
        raise SynthDFBenchError("mutation output must be separate from the clean input")
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite {destination}")
    return destination


def _copy_exclusively(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as reader, destination.open("xb") as writer:
        shutil.copyfileobj(reader, writer)


class SQLiteChromeHistoryGenerator(Generator):
    name = "sqlite-chrome-history"
    version = "1.0.0"
    options_model = ChromeHistoryOptions

    def generate(self, ctx: PluginContext, options: ChromeHistoryOptions) -> GenerationResult:
        options = self.options_model.model_validate(options.model_dump())
        destination = _destination(ctx, "history.sqlite")
        try:
            from ..contrib.member3.generators.sqlite.generator import generate
        except ModuleNotFoundError as exc:
            if exc.name != "faker":
                raise
            raise SynthDFBenchError(
                "sqlite-chrome-history requires the optional member3 dependency; "
                "install with pip install -e '.[member3]'"
            ) from exc
        # The upstream generator replaces clean.db when reused. A fresh scratch
        # folder makes that behavior harmless and keeps its raw truth out of evidence.
        with tempfile.TemporaryDirectory(prefix="synthdfbench-member3-generate-") as temp:
            generated = generate("chrome-history", options.records, ctx.seed, temp)
            raw_truth = json.loads(Path(generated["ground_truth"]).read_bytes())
            records = [
                Record(
                    record_id=str(record["record_id"]),
                    fields={field: record[field] for field in (
                        "url", "title", "visit_count", "timestamp",
                    )},
                )
                for record in raw_truth["records"]
            ]
            _copy_exclusively(Path(generated["db"]), destination)
        faker_version = importlib.metadata.version("faker")
        ctx.logger.info("generated %s Chrome URL records with Faker %s", len(records), faker_version)
        return GenerationResult(
            artifacts=ArtifactSet(format="sqlite", primary=destination.name, files=[destination.name]),
            ground_truth=GroundTruth(
                case_id=ctx.case_id, artifact_type="sqlite", profile="chrome-history",
                records=records,
                notes=(
                    "Member 3 archive Chrome urls/visits generator; one scored record per urls row. "
                    "timestamp is last_visit_time converted from Chrome microseconds to implicit UTC "
                    "(YYYY-MM-DDTHH:MM:SS). visit_ids is omitted from scoring because exports can "
                    "represent individual visits; no per-visit recovery rate is claimed. "
                    f"Faker={faker_version}; fixed start_time=2026-01-01T00:00:00+00:00; "
                    "semantic truth comes from generated records before any mutation."
                ),
            ),
        )


class _Member3StandaloneMutator(Mutator):
    """Keep raw logs in the framework audit, never in the evidence file list."""

    version = "1.0.0"
    operator_module: str

    def mutate(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        severity: float, options: BaseModel,
    ) -> MutationResult:
        severity = TypeAdapter(Severity).validate_python(severity)
        self.options_model.model_validate(options.model_dump())
        if source.format != "sqlite" or len(source.files) != 1:
            raise SynthDFBenchError(f"{self.name} requires exactly one standalone SQLite file")
        original = safe_file(source_dir, source.primary)
        destination = _destination(ctx, source.primary, original)
        layout = inspect_standalone_sqlite(original, plugin_name=self.name)
        if severity == 0:
            # Controls need no DBSTAT discovery. The bytes and ground truth stay
            # identical even on SQLite builds without the optional virtual table.
            report = {
                "schema_version": "1.0", "mutation": self.operator_module,
                "operator_version": "1.0", "severity": 0.0,
                "effective_severity": 0.0, "seed": ctx.seed, "seed_used": False,
                "bridge_control_bypass": True, "changes": [],
                "original_size": layout.size_bytes, "mutated_size": layout.size_bytes,
                "page_size": layout.page_size, "original_page_count": layout.page_count,
                "mutated_page_count": layout.page_count,
                "reason": "Exact control copy; upstream page discovery was not needed.",
            }
            _copy_exclusively(original, destination)
        else:
            from ..contrib.member3.mutations import database_truncation, partial_page_overwrite

            module = (
                database_truncation if self.operator_module == "sqlite_database_truncation"
                else partial_page_overwrite
            )
            if module is partial_page_overwrite:
                # A clear prerequisite error is preferable to guessing page ownership.
                import sqlite3

                if not hasattr(sqlite3.Connection, "deserialize"):
                    raise SynthDFBenchError("Member 3 overwrite requires sqlite3.deserialize")
            with tempfile.TemporaryDirectory(prefix="synthdfbench-member3-mutate-") as temp:
                copied = Path(temp) / "corrupted.db"
                try:
                    report = module.mutate(original, copied, severity, ctx.seed)
                except ValueError as exc:
                    raise SynthDFBenchError(f"{self.name}: {exc}") from exc
                _copy_exclusively(copied, destination)
        from ..storage import sha256

        report.setdefault("original_sha256", sha256(original))
        report.setdefault("mutated_sha256", sha256(destination))
        changes = [
            MutationChange(
                file=source.primary, operation=change["operation"],
                offset=change["byte_offset"],
                length=change["byte_end_exclusive"] - change["byte_offset"],
                details=change,
            )
            for change in report["changes"]
        ]
        ctx.logger.info(
            "%s requested_severity=%s effective_severity=%s byte_ranges=%s",
            self.name, severity, report["effective_severity"], len(changes),
        )
        return MutationResult(
            artifacts=source, changes=changes,
            notes=json.dumps({
                "integration": "Reviewed Member 3 source; full upstream mutation report follows.",
                "severity_note": "Physical page fraction, rounded down; not an expected record-loss rate.",
                "member3_report": report,
            }, sort_keys=True, allow_nan=False),
        )


class Member3DatabaseTruncationMutator(_Member3StandaloneMutator):
    name = "member3-database-truncation"
    operator_module = "sqlite_database_truncation"


class Member3PartialPageOverwriteMutator(_Member3StandaloneMutator):
    name = "member3-partial-page-overwrite"
    operator_module = "sqlite_partial_page_overwrite"
