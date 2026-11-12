"""Prepare reference answers for an existing clean Chrome extraction experiment.

This never creates a tool export or an observed result. Install this checkout
first (including the member3 extra to generate Chrome inputs).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import validate_experiment
from synthdfbench.models import GroundTruth
from synthdfbench.plugins.sqlite_tail_truncate import inspect_standalone_sqlite
from synthdfbench.storage import read_model, safe_file, sha256, staged_directory, write_json
from synthdfbench.validation import validate_case


def iso_to_chrome_us(value: str) -> int:
    """Convert ISO text to microseconds since 1601 UTC, using integer arithmetic.

    Naive semantic-truth timestamps mean UTC. Explicit ISO offsets are accepted;
    precision finer than one microsecond is rejected rather than truncated.
    This is independent of the generator and evaluator conversion routines.
    """
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
        r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?", value,
    ):
        raise SynthDFBenchError("truth timestamp must be ISO text with second/microsecond precision")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = parsed.astimezone(timezone.utc) - datetime(1601, 1, 1, tzinfo=timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise SynthDFBenchError(f"invalid truth timestamp: {value!r}") from exc
    return delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds


def _plain_path(path: Path) -> Path:
    """Check existing ancestors before resolving, so aliases cannot hide links."""
    absolute = path.absolute()
    for cursor in (absolute, *absolute.parents):
        try:
            metadata = cursor.lstat()
        except FileNotFoundError:
            # A new output path need not exist; existing ancestors still matter.
            continue
        # Windows exposes this reparse tag before Path.is_junction was added
        # in Python 3.12. Inspect it before resolve() can hide a junction alias.
        junction = getattr(metadata, "st_reparse_tag", 0) == getattr(
            stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003,
        )
        if stat.S_ISLNK(metadata.st_mode) or junction:
            raise SynthDFBenchError(f"symlinks/junctions are not permitted: {cursor}")
    return absolute.resolve()


def _expected_records(truth: GroundTruth) -> tuple[list[dict], dict[str, tuple]]:
    records = []
    expected = {}
    for record in truth.records:
        fields = record.fields
        if (
            set(fields) != {"url", "title", "visit_count", "timestamp"}
            or not isinstance(fields["url"], str)
            or not isinstance(fields["title"], str)
            or type(fields["visit_count"]) is not int
            or fields["visit_count"] < 0
        ):
            raise SynthDFBenchError(f"unexpected Chrome truth fields: {record.record_id}")
        chrome_time = iso_to_chrome_us(fields["timestamp"])
        expected[record.record_id] = (
            fields["url"], fields["title"], fields["visit_count"], chrome_time,
        )
        records.append({
            "record_id": record.record_id,
            "fields": dict(fields),
            "last_visit_time": chrome_time,
        })
    return records, expected


def _verify_database(database: Path, expected: dict[str, tuple]) -> None:
    # This checks rollback-mode headers, adjacent sidecars and integrity_check
    # through mode=ro&immutable=1. The second connection independently reads
    # every scored value, without invoking the generator or evaluator.
    inspect_standalone_sqlite(database, plugin_name="Chrome extraction reference")
    connection = sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        rows = connection.execute(
            "SELECT id,url,title,visit_count,last_visit_time FROM urls"
        ).fetchall()
    except sqlite3.DatabaseError as exc:
        raise SynthDFBenchError(f"cannot read Chrome urls table: {exc}") from exc
    finally:
        connection.close()
    actual = {str(row[0]): row[1:] for row in rows}
    if len(actual) != len(rows) or actual != expected:
        raise SynthDFBenchError("Chrome urls readback disagrees with semantic ground truth")


def prepare_reference(
    experiment_dir: Path, results_root: Path = Path("results"),
) -> Path:
    """Validate, independently read back, then publish a new reference result root.

    Return results/<experiment-ID>/reference/expected.json. The entire per-ID
    result directory must be absent; existing runs/references are never changed.
    """
    experiment_dir = _plain_path(Path(experiment_dir))
    results_root = _plain_path(Path(results_root))
    report = validate_experiment(experiment_dir)
    if (
        report.mode != "extraction" or len(report.cases) != 1
        or report.baseline_config.generator.name != "sqlite-chrome-history"
        or report.baseline_config.mutator.name != "noop"
        or report.baseline_config.image_builder.name != "zip-bundle"
    ):
        raise SynthDFBenchError("reference requires one clean Chrome extraction control with noop/zip-bundle")
    destination = results_root / report.experiment_id
    if (
        destination.is_relative_to(experiment_dir)
        or experiment_dir.is_relative_to(destination)
        or results_root.is_relative_to(experiment_dir)
    ):
        raise SynthDFBenchError("reference output must not overlap the experiment/evidence")
    _plain_path(destination)
    if destination.exists():
        raise SynthDFBenchError(f"results destination already exists: {destination}")
    entry = report.cases[0]
    case = safe_file(experiment_dir, f"{entry.case_path}/manifest.json").parent
    manifest = validate_case(case)
    if any(
        bundle.format != "sqlite" or len(bundle.files) != 1
        for bundle in (manifest.clean, manifest.mutated)
    ):
        raise SynthDFBenchError("reference requires a single standalone SQLite artifact")
    database = safe_file(experiment_dir, entry.artifact_path)
    truth_path = safe_file(case, "ground_truth.json")
    truth = read_model(truth_path, GroundTruth)
    count = manifest.config.generator.options.get("records")
    if (
        truth.profile != "chrome-history" or truth.artifact_type != "sqlite"
        or type(count) is not int or count < 1
        or len(truth.records) != count
    ):
        raise SynthDFBenchError("Chrome truth profile/count disagrees with the configured URL count")
    records, expected = _expected_records(truth)
    _verify_database(database, expected)
    options_path = Path(__file__).with_name("chrome-extraction-options.json")
    options = json.loads(options_path.read_text(encoding="utf-8"))
    reference = {
        "reference_only": True,
        "task_id": "CHROME-URLS-EXTRACTION-001",
        "description": (
            "Export all active urls rows with their IDs, URL, title, visit count and "
            "last visit time. Expected answers come only from pre-tool semantic truth; "
            "this is not an Autopsy export or observation."
        ),
        "experiment_id": report.experiment_id,
        "case_id": entry.case_id,
        "table": "urls",
        "record_count": count,
        "evaluator": "generic-csv",
        "evaluator_options": options,
        "sources": {
            "ground_truth": {
                "path": f"{entry.case_path}/ground_truth.json",
                "sha256": sha256(truth_path),
            },
            "submitted_database": {
                "path": entry.artifact_path,
                "sha256": sha256(database),
            },
            "experiment_manifest_sha256": sha256(
                safe_file(experiment_dir, "experiment.json")
            ),
        },
        "records": records,
        "expected_metrics": {
            "true_positives": count, "false_positives": 0, "false_negatives": 0,
            "precision": 1.0, "recall": 1.0, "f1": 1.0,
        },
    }
    # Recheck sources immediately before publication; readback never repairs them.
    validate_experiment(experiment_dir)
    _plain_path(results_root)
    _plain_path(results_root / ".locks")
    with staged_directory(results_root, report.experiment_id, kind="reference results") as (stage, final):
        (stage / "reference").mkdir()
        write_json(stage / "reference/expected.json", reference)
        (stage / "autopsy/csv").mkdir(parents=True)
    return final / "reference/expected.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment_dir", type=Path)
    parser.add_argument("--results-root", type=Path, default=Path("results"))
    args = parser.parse_args()
    try:
        print(prepare_reference(args.experiment_dir, args.results_root))
    except (SynthDFBenchError, OSError, ValueError, sqlite3.DatabaseError) as exc:
        parser.exit(1, f"Reference preparation failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
