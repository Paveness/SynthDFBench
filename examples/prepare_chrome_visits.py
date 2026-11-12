"""Prepare a reference for an existing Chrome visits overwrite experiment.

This reads only clean/control databases and writes no tool export or observation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import stat
import zipfile
from contextlib import closing
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import validate_experiment
from synthdfbench.models import GroundTruth, MutationLog
from synthdfbench.plugins.chrome_visits import (
    COLUMNS, CSV_OPTIONS, EVALUATOR, GENERATOR, TASK_ID, test_description,
    validate_truth,
)
from synthdfbench.plugins.sqlite_tail_truncate import inspect_standalone_sqlite
from synthdfbench.storage import read_model, safe_file, sha256, staged_directory, write_json
from synthdfbench.validation import validate_case


def _plain_path(path: Path) -> Path:
    """Check existing ancestors before resolution can hide a link or junction."""
    absolute = path.absolute()
    for cursor in (absolute, *absolute.parents):
        try:
            metadata = cursor.lstat()
        except FileNotFoundError:
            continue
        junction = getattr(metadata, "st_reparse_tag", 0) == getattr(
            stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003,
        )
        if stat.S_ISLNK(metadata.st_mode) or junction:
            raise SynthDFBenchError(f"symlinks/junctions are not permitted: {cursor}")
    return absolute.resolve()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify_database(database: Path, truth: GroundTruth) -> None:
    """Separately compare literal clean SQL rows with pre-mutation truth."""
    expected = sorted((int(record.record_id), record.fields["url_id"],
        record.fields["visit_time"], record.fields["from_visit"], record.fields["transition"],
        record.fields["segment_id"], record.fields["visit_duration"]) for record in truth.records)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
        if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise SynthDFBenchError("reference database failed SQLite integrity_check")
        columns = [row[1] for row in con.execute("PRAGMA table_info(visits)")]
        rows = con.execute("SELECT id,url,visit_time,from_visit,transition,segment_id,visit_duration "
                           "FROM visits ORDER BY id").fetchall()
    if columns != ["id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration"] or rows != expected:
        raise SynthDFBenchError("reference visits readback disagrees with pre-mutation truth")


def _eligible_pages(database: Path, data: bytes, page_size: int) -> dict[tuple[str, int], list[int]]:
    """Independently inspect clean table-leaf page ownership and candidate cells."""
    usable = page_size - data[20]
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
        rows = con.execute(
            "SELECT name,pageno FROM dbstat WHERE name IN ('urls','visits') "
            "AND pagetype='leaf' AND ncell>0 AND pageno>1 ORDER BY pageno"
        ).fetchall()
    eligible = {}
    for table, number in rows:
        page = data[(number - 1) * page_size:number * page_size]
        if len(page) != page_size or page[0] != 0x0d:
            raise SynthDFBenchError("invalid clean table leaf page")
        ncell = int.from_bytes(page[3:5], "big")
        end = 8 + 2 * ncell
        start = int.from_bytes(page[5:7], "big") or 65536
        if not end <= start <= usable:
            raise SynthDFBenchError("invalid clean page cell area")
        offsets = [int.from_bytes(page[i:i + 2], "big") for i in range(8, end, 2)]
        if any(not start <= offset < usable for offset in offsets):
            raise SynthDFBenchError("invalid clean page cell pointer")
        candidates = sorted(offset for offset in offsets if offset + 64 <= usable
                            and page[offset:offset + 64] != bytes(64))
        if candidates:
            eligible[(table, number)] = candidates
    return eligible


def _verify_overwrite(clean: Path, damaged: Path, mutation: MutationLog, page_size: int) -> dict:
    before, after = clean.read_bytes(), damaged.read_bytes()
    if len(before) != len(after):
        raise SynthDFBenchError("overwrite unexpectedly changed database length")
    try:
        report = json.loads(mutation.notes)["member3_report"]
    except (KeyError, TypeError, ValueError) as exc:
        raise SynthDFBenchError("missing Member 3 overwrite report") from exc
    eligible = _eligible_pages(clean, before, page_size)
    population = [{"table": table, "page_number": page, "candidate_cell_starts": len(offsets)}
                  for (table, page), offsets in sorted(eligible.items(), key=lambda item: item[0][1])]
    selected = int((Decimal(str(mutation.severity)) * len(eligible)).to_integral_value(rounding=ROUND_FLOOR))
    if (report.get("mutation") != "sqlite_partial_page_overwrite"
            or report.get("page_size") != page_size or report.get("eligible_population") != population
            or report.get("eligible_pages") != len(eligible)
            or report.get("eligible_pages_by_table") != {
                name: sum(table == name for table, _ in eligible) for name in ("urls", "visits")}
            or report.get("pages_overwritten") != selected
            or report.get("changes") != [change.details for change in mutation.changes]
            or len(mutation.changes) != selected
            or report.get("original_sha256") != _digest(before)
            or report.get("mutated_sha256") != _digest(after)):
        raise SynthDFBenchError("overwrite report disagrees with clean input or mutation log")
    reconstructed = bytearray(before)
    changed_total = 0
    seen: set[tuple[str, int]] = set()
    for change in mutation.changes:
        detail = change.details
        table, page = detail.get("table"), detail.get("page_number")
        key = (table, page)
        offset = detail.get("page_byte_offset")
        if (key not in eligible or key in seen or offset not in eligible[key]
                or change.operation != "overwrite" or change.offset != (page - 1) * page_size + offset
                or change.length != 64 or detail.get("byte_offset") != change.offset
                or detail.get("byte_end_exclusive") != change.offset + 64
                or detail.get("bytes_overwritten") != 64):
            raise SynthDFBenchError("overwrite window disagrees with an eligible clean cell")
        seen.add(key)
        start = change.offset
        old, new = before[start:start + 64], after[start:start + 64]
        count = sum(a != b for a, b in zip(old, new))
        page_start = (page - 1) * page_size
        if (new != bytes(64) or detail.get("bytes_changed") != count
                or detail.get("before_sha256") != _digest(old) or detail.get("after_sha256") != _digest(new)
                or detail.get("page_before_sha256") != _digest(before[page_start:page_start + page_size])
                or detail.get("page_after_sha256") != _digest(after[page_start:page_start + page_size])):
            raise SynthDFBenchError("logged overwrite hashes or byte counts disagree with actual bytes")
        reconstructed[start:start + 64] = bytes(64)
        changed_total += count
    if (bytes(reconstructed) != after or report.get("bytes_overwritten") != selected * 64
            or report.get("bytes_changed") != changed_total):
        raise SynthDFBenchError("damaged bytes differ outside the logged overwrite windows")
    return {"requested_severity": mutation.severity, "eligible_pages": len(eligible),
            "eligible_pages_by_table": report["eligible_pages_by_table"],
            "pages_overwritten": selected, "bytes_overwritten": selected * 64,
            "bytes_changed": changed_total, "page_size": page_size,
            "changes": [change.details for change in mutation.changes],
            "severity_note": "Fraction of eligible pages, not a record-loss rate."}


def prepare_reference(experiment_dir: Path, results_root: Path = Path("results")) -> Path:
    experiment_dir, results_root = _plain_path(Path(experiment_dir)), _plain_path(Path(results_root))
    experiment = validate_experiment(experiment_dir)
    if (experiment.mode != "corruption" or len(experiment.cases) != 2
            or experiment.baseline_config.generator.name != GENERATOR
            or experiment.baseline_config.mutator.name != "member3-partial-page-overwrite"
            or experiment.baseline_config.image_builder.name != "zip-bundle"):
        raise SynthDFBenchError("reference requires a Chrome visits control and one partial-page overwrite with ZIP")
    destination = results_root / experiment.experiment_id
    if (destination.is_relative_to(experiment_dir) or experiment_dir.is_relative_to(destination)
            or results_root.is_relative_to(experiment_dir)):
        raise SynthDFBenchError("reference output must not overlap the experiment/evidence")
    _plain_path(destination)
    if destination.exists():
        raise SynthDFBenchError(f"results destination already exists: {destination}")
    sources, facts, truths = [], [], []
    for entry in experiment.cases:
        case = safe_file(experiment_dir, f"{entry.case_path}/manifest.json").parent
        manifest = validate_case(case)
        if (any(bundle.format != "sqlite" or len(bundle.files) != 1 for bundle in (manifest.clean, manifest.mutated))
                or manifest.evidence.format != "zip" or len(manifest.evidence.files) != 1):
            raise SynthDFBenchError("reference requires standalone SQLite and one ZIP per case")
        clean = safe_file(case, manifest.clean.primary)
        submitted = safe_file(case, manifest.mutated.primary)
        archive_path = safe_file(case, manifest.evidence.primary)
        truth_path = safe_file(case, "ground_truth.json")
        truth = read_model(truth_path, GroundTruth)
        validate_truth(truth, manifest.config.generator.options.get("records"))
        layout = inspect_standalone_sqlite(clean, plugin_name="Chrome visits reference")
        _verify_database(clean, truth)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = submitted.with_name(submitted.name + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                raise SynthDFBenchError("submitted artifact has an undeclared SQLite sidecar")
        if entry.role == "control":
            inspect_standalone_sqlite(submitted, plugin_name="Chrome visits control")
            _verify_database(submitted, truth)
            if clean.read_bytes() != submitted.read_bytes():
                raise SynthDFBenchError("control artifact differs from clean input")
        with zipfile.ZipFile(archive_path) as archive:
            member = manifest.mutated.primary.removeprefix("artifacts/mutated/")
            if archive.namelist() != [member] or archive.read(member) != submitted.read_bytes():
                raise SynthDFBenchError("ZIP membership or submitted bytes disagree")
        mutation_path = safe_file(case, "mutation.json")
        mutation = read_model(mutation_path, MutationLog)
        physical = None if entry.role == "control" else _verify_overwrite(clean, submitted, mutation, layout.page_size)
        source = {"case_id": entry.case_id, "role": entry.role,
                  "ground_truth": {"path": f"{entry.case_path}/ground_truth.json", "sha256": sha256(truth_path)},
                  "clean": {"path": f"{entry.case_path}/{manifest.clean.primary}", "sha256": sha256(clean)},
                  "submitted": {"path": entry.artifact_path, "sha256": sha256(submitted)},
                  "zip": {"path": entry.evidence_path, "sha256": sha256(archive_path)},
                  "mutation": {"path": f"{entry.case_path}/mutation.json", "sha256": sha256(mutation_path)}}
        sources.append(source)
        facts.append({"case_id": entry.case_id, "role": entry.role, "physical_overwrite": physical})
        truths.append(truth)
    description = test_description(truths[0], experiment.baseline_config.generator.options["records"])
    reference = {"reference_only": True, "task_id": TASK_ID, "experiment_id": experiment.experiment_id,
                 "description": "Expected pre-mutation information; not a tool export, observation or recoverability claim.",
                 "table": "visits", "columns": list(COLUMNS), "url_count": description["url_count"],
                 "record_count": description["record_count"], "evaluator": EVALUATOR,
                 "evaluator_options": {}, "fixed_matching_policy": CSV_OPTIONS,
                 "conditional_expected_metrics": description["expected_metrics"],
                 "sources": sources, "experiment_manifest_sha256": sha256(safe_file(experiment_dir, "experiment.json")),
                 "records": [record.model_dump(mode="json") for record in truths[0].records]}
    summary = {"reference_only": True, "experiment_id": experiment.experiment_id,
               "purpose": "Verified physical preparation facts, not tool observations or expected damage outcomes.",
               "cases": facts, "sources": sources}
    # Recheck source integrity and all output ancestors immediately before publication.
    validate_experiment(experiment_dir)
    _plain_path(results_root)
    _plain_path(results_root / ".locks")
    with staged_directory(results_root, experiment.experiment_id, kind="reference results") as (stage, final):
        (stage / "reference").mkdir()
        write_json(stage / "reference/expected.json", reference)
        write_json(stage / "reference/preparation-summary.json", summary)
        (stage / "autopsy/csv").mkdir(parents=True)
        (stage / "autopsy/observations").mkdir(parents=True)
    return final / "reference/expected.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment_dir", type=Path)
    parser.add_argument("--results-root", type=Path, default=Path("results"))
    args = parser.parse_args()
    try:
        print(prepare_reference(args.experiment_dir, args.results_root))
    except (SynthDFBenchError, OSError, ValueError, sqlite3.DatabaseError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Reference preparation failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
