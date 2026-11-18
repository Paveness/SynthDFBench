"""Acceptance evidence for the two registered Member 3 standalone mutations.

Invokes the ordinary experiment/generate CLI and independently audits the saved
standalone case bytes. WAL has its own synthdfbench.wal_acceptance runner.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import logging
import os
import random
import sqlite3
import struct
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .errors import SynthDFBenchError
from .experiments import truth_content_hash, validate_experiment
from .models import ArtifactSet, GroundTruth, MutationLog
from .plugins.base import PluginContext
from .plugins.registry import default_registry
from .storage import read_model, sha256
from .validation import validate_case

OPERATORS = ("member3-database-truncation", "member3-partial-page-overwrite")
GENERATORS = ("sqlite-chrome-history", "sqlite-chrome-visits")
LEVELS = (0.1, 0.25, 0.5, 1.0)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SynthDFBenchError(f"Member 3 acceptance: {message}")


def _eligible_pages(path: Path, original: bytes, page_size: int) -> dict[int, tuple[str, set[int]]]:
    """Independent DBSTAT ownership plus file-format pointer/window inspection."""
    population = {}
    usable = page_size - original[20]
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("CREATE VIRTUAL TABLE temp.acceptance_pages USING dbstat(main)")
        rows = conn.execute("SELECT name,pageno FROM temp.acceptance_pages WHERE "
                            "name IN ('urls','visits') AND pagetype='leaf' AND ncell>0 AND pageno>1")
        for table, number in rows:
            page = original[(number - 1) * page_size:number * page_size]
            _require(page[0] == 13, "target is not a rowid table leaf")
            count = struct.unpack_from(">H", page, 3)[0]
            content = struct.unpack_from(">H", page, 5)[0] or 65536
            _require(8 + 2 * count <= content <= usable, "invalid clean cell area")
            starts = set()
            for index in range(count):
                offset = struct.unpack_from(">H", page, 8 + 2 * index)[0]
                _require(content <= offset < usable, "invalid clean cell pointer")
                if offset + 64 <= usable and any(page[offset:offset + 64]):
                    starts.add(offset)
            if starts:
                population[number] = table, starts
    return population


def _verify_clean_truth(path: Path, truth: GroundTruth) -> None:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        _require(conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "clean input is damaged")
        if truth.profile == "chrome-history":
            epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
            actual = {str(i): {"url": url, "title": title, "visit_count": count,
                               "timestamp": (epoch + timedelta(microseconds=stamp)).strftime("%Y-%m-%dT%H:%M:%S")}
                      for i, url, title, count, stamp in conn.execute(
                          "SELECT id,url,title,visit_count,last_visit_time FROM urls")}
        elif truth.profile == "chrome-visits-v1":
            names = ("url_id", "visit_time", "from_visit", "transition", "segment_id", "visit_duration")
            actual = {str(row[0]): dict(zip(names, row[1:])) for row in conn.execute(
                "SELECT id,url,visit_time,from_visit,transition,segment_id,visit_duration FROM visits")}
        else:
            raise SynthDFBenchError("Acceptance supports only the two declared Chrome generators")
    _require(actual == {record.record_id: record.fields for record in truth.records}, "clean semantic truth differs")


def audit_case(case: Path, *, reapply: bool = True) -> dict:
    case = case.resolve(strict=True)
    manifest = validate_case(case)
    _require(manifest.plugins.mutator.name in OPERATORS, "operator is outside the final supported list")
    inventory_before = {path.relative_to(case).as_posix(): sha256(path)
                        for path in case.rglob("*") if path.is_file()}
    truth = read_model(case / "ground_truth.json", GroundTruth)
    mutation = read_model(case / "mutation.json", MutationLog)
    raw = json.loads(mutation.notes)["member3_report"]
    original_path, changed_path = case / manifest.clean.primary, case / manifest.mutated.primary
    original, changed = original_path.read_bytes(), changed_path.read_bytes()
    encoded = int.from_bytes(original[16:18], "big")
    page_size = 65536 if encoded == 1 else encoded
    pages = len(original) // page_size
    _verify_clean_truth(original_path, truth)
    basename = Path(manifest.clean.primary).name
    _require(mutation.before == {basename: _hash(original)}, "logged before hash differs")
    _require(mutation.after == {basename: _hash(changed)}, "logged after hash differs")
    _require(raw["original_sha256"] == _hash(original) and raw["mutated_sha256"] == _hash(changed), "upstream hashes differ")
    _require(mutation.seed == manifest.stage_seeds["mutator"] == raw["seed"], "derived mutation seed differs")
    _require(raw["severity"] == mutation.severity == manifest.config.severity, "requested severity differs")
    _require(raw["original_size"] == len(original) and raw["mutated_size"] == len(changed), "logged sizes differ")
    _require(raw["original_page_count"] == pages and raw["page_size"] == page_size, "logged layout differs")
    _require(original[:page_size] == changed[:page_size], "page 1 changed")
    affected = []
    checks = {"clean_truth_matches_database": True, "before_after_hashes_match": True,
              "page_1_preserved": True, "derived_seed_matches": True}
    if mutation.severity == 0:
        _require(original == changed and not mutation.changes and raw["bridge_control_bypass"], "invalid zero control")
        denominator = pages - 1 if mutation.plugin.name == OPERATORS[0] else len(_eligible_pages(original_path, original, page_size))
        selected, changed_bytes, overwritten = 0, 0, 0
        effective = 0.0
        checks["exact_control_copy"] = True
    elif mutation.plugin.name == OPERATORS[0]:
        denominator = pages - 1
        selected = int(Decimal(str(mutation.severity)) * denominator)
        expected_size = (pages - selected) * page_size
        _require(changed == original[:expected_size], "truncation differs outside the expected suffix")
        _require(len(mutation.changes) == (1 if selected else 0), "incorrect truncation change count")
        if selected:
            item = mutation.changes[0]
            _require((item.operation, item.offset, item.length) == ("truncate", expected_size, len(original) - expected_size), "incorrect truncation range")
            _require(item.details["removed_sha256"] == _hash(original[expected_size:]), "removed-byte hash differs")
            _require(item.details["byte_offset"] == item.offset
                     and item.details["byte_end_exclusive"] == len(original)
                     and item.details["bytes_removed"] == item.length
                     and item.details["first_page_removed"] == pages - selected + 1
                     and item.details["last_page_removed"] == pages, "truncation range metadata differs")
            affected = [{"offset": item.offset, "length": item.length, "removed_sha256": item.details["removed_sha256"]}]
        _require(raw["pages_removed"] == selected and raw["eligible_pages"] == denominator, "truncation rounding/population differs")
        _require(raw["mutated_page_count"] == pages - selected and raw["bytes_removed"] == selected * page_size, "truncation physical counts differ")
        changed_bytes, overwritten = len(original) - len(changed), 0
        effective = selected / denominator if denominator else 0.0
        checks["retained_prefix_exact"] = True
    else:
        population = _eligible_pages(original_path, original, page_size)
        denominator = len(population)
        selected = int(Decimal(str(mutation.severity)) * denominator)
        _require(raw["eligible_pages"] == denominator and raw["pages_overwritten"] == selected, "overwrite rounding/population differs")
        _require({item["page_number"]: item["table"] for item in raw["eligible_population"]}
                 == {number: item[0] for number, item in population.items()}, "eligible inventory differs")
        _require(len(raw["eligible_population"]) == denominator and all(
            item["candidate_cell_starts"] == len(population[item["page_number"]][1])
            for item in raw["eligible_population"]), "eligible candidate counts differ")
        _require(len(mutation.changes) == selected and len(original) == len(changed), "overwrite count/size differs")
        rng = random.Random(mutation.seed)
        expected_pages = sorted(rng.sample(sorted(population), selected))
        expected_offsets = {number: rng.choice(sorted(population[number][1])) for number in expected_pages}
        rebuilt, seen = bytearray(original), set()
        for item in mutation.changes:
            detail = item.details
            page = item.offset // page_size + 1
            relative = item.offset % page_size
            _require(page in population and page not in seen, "unowned or repeated target page")
            owner, starts = population[page]
            _require((item.operation, item.length) == ("overwrite", 64), "incorrect overwrite pattern/length")
            _require(detail["table"] == owner and detail["page_number"] == page and relative in starts, "incorrect ownership/cell-start claim")
            _require(page in expected_offsets and relative == expected_offsets[page], "seeded selection differs")
            _require(detail["bytes_overwritten"] == 64 and detail["page_type"] == "table_leaf", "window metadata differs")
            _require(detail["page_byte_offset"] == relative and detail["byte_offset"] == item.offset
                     and detail["byte_end_exclusive"] == item.offset + 64, "raw and typed ranges differ")
            before = original[item.offset:item.offset + 64]
            after = changed[item.offset:item.offset + 64]
            _require(after == bytes(64) and detail["before_sha256"] == _hash(before)
                     and detail["after_sha256"] == _hash(after), "window bytes/hashes differ")
            start = (page - 1) * page_size
            _require(detail["page_before_sha256"] == _hash(original[start:start + page_size])
                     and detail["page_after_sha256"] == _hash(changed[start:start + page_size]), "page hashes differ")
            _require(detail["bytes_changed"] == sum(a != b for a, b in zip(before, after)), "changed-byte count differs")
            rebuilt[item.offset:item.offset + 64] = bytes(64)
            seen.add(page)
            affected.append({"table": owner, "page": page, "offset": item.offset, "length": 64,
                             "before_sha256": _hash(before), "after_sha256": _hash(after)})
        _require(bytes(rebuilt) == changed, "unlogged overwrite bytes exist")
        changed_bytes = sum(a != b for a, b in zip(original, changed))
        overwritten = selected * 64
        _require(raw["bytes_changed"] == changed_bytes and raw["bytes_overwritten"] == overwritten, "total overwrite counts differ")
        _require(raw["mutated_page_count"] == pages, "overwrite changed page count")
        effective = selected / denominator if denominator else 0.0
        checks["independent_page_ownership_and_population"] = True
        checks["all_output_bytes_reconstructed"] = True
        checks["seeded_selection_independently_reproduced"] = True
    _require(raw["effective_severity"] == effective, "effective severity differs")
    _require(raw["seed_used"] == (bool(selected) if mutation.plugin.name == OPERATORS[1] else False), "seed-use claim differs")
    _require([change.details for change in mutation.changes] == raw["changes"], "typed/raw change logs disagree")
    with zipfile.ZipFile(case / manifest.evidence.primary) as archive:
        _require(archive.namelist() == [basename] and archive.read(basename) == changed, "evidence ZIP differs or contains extra inputs")
    checks["mutated_only_zip_verified"] = True
    if reapply:
        # Directly re-invoke the registered bridge against the published clean
        # input, proving preservation with hashes taken before and after.
        with tempfile.TemporaryDirectory(prefix="m3-acceptance-reapply-") as directory:
            plugin, options = default_registry().resolve("mutator", manifest.config.mutator)
            source = ArtifactSet(format=manifest.clean.format, primary=basename, files=[basename])
            ctx = PluginContext(manifest.case_id, mutation.seed, Path(directory), logging.getLogger("m3-acceptance"))
            result = plugin.mutate(ctx, source, original_path.parent, mutation.severity, options)
            _require((Path(directory) / result.artifacts.primary).read_bytes() == changed, "registered bridge replay differs")
            _require(json.loads(result.notes)["member3_report"] == raw, "registered bridge replay log differs")
        checks["registered_bridge_replay_identical"] = True
    inventory_after = {path.relative_to(case).as_posix(): sha256(path)
                       for path in case.rglob("*") if path.is_file()}
    _require(inventory_before == inventory_after, "source case changed during audit or replay")
    checks["original_files_preserved_before_after_replay"] = True
    return {"case_id": manifest.case_id, "operator": mutation.plugin.name,
            "generator": manifest.config.generator.name, "root_seed": manifest.config.seed,
            "mutation_seed": mutation.seed, "requested_severity": mutation.severity,
            "effective_severity": effective, "eligible_pages": denominator, "selected_pages": selected,
            "original_bytes": len(original), "mutated_bytes": len(changed),
            "bytes_removed": len(original) - len(changed), "bytes_overwritten": overwritten,
            "actual_byte_differences": changed_bytes,
            "clean_sha256": _hash(original), "mutated_sha256": _hash(changed),
            "evidence_sha256": sha256(case / manifest.evidence.primary),
            "ground_truth_file_sha256_before": inventory_before["ground_truth.json"],
            "ground_truth_file_sha256_after": inventory_after["ground_truth.json"],
            "semantic_truth_sha256": truth_content_hash(truth), "ground_truth_records": len(truth.records),
            "changes": affected, "checks": checks, "all_checks_passed": True}


def run_acceptance(output: Path, *, records: int = 1000, seeds=(12345, 999),
                   levels=LEVELS, generators=GENERATORS, repeats: int = 2) -> dict:
    output = output.resolve()
    _require(not output.exists(), "choose a fresh acceptance output folder")
    _require(records >= 100 and repeats >= 1 and seeds and levels, "invalid acceptance plan")
    _require(all(name in GENERATORS for name in generators), "unsupported generator")
    _require(all(0 < level <= 1 for level in levels), "invalid paired-experiment severity")
    output.mkdir(parents=True)
    logs = output / "commands"
    logs.mkdir()
    commands, rows, rounding = [], [], []

    def invoke(arguments, *, expected_failure=False):
        argv = [sys.executable, "-B", "-m", "synthdfbench", *map(str, arguments)]
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", env=env)
        stem = f"{len(commands) + 1:03d}"
        (logs / f"{stem}.stdout.txt").write_text(result.stdout, encoding="utf-8")
        (logs / f"{stem}.stderr.txt").write_text(result.stderr, encoding="utf-8")
        commands.append({"argv": argv, "exit_code": result.returncode, "expected_failure": expected_failure,
                         "stdout": f"commands/{stem}.stdout.txt", "stderr": f"commands/{stem}.stderr.txt"})
        _require((result.returncode != 0) if expected_failure else (result.returncode == 0),
                 f"CLI command failed acceptance: {result.stderr[-1200:]}")
        return result

    for generator_index, generator in enumerate(generators):
        for operator_index, operator in enumerate(OPERATORS):
            for seed_index, seed in enumerate(seeds):
                reference = {}
                for repeat in range(repeats):
                    identifier = f"EXP-M3-A{generator_index}{operator_index}-S{seed_index}-R{repeat}"
                    invoke(["experiment", "--generator", generator, "--records", records,
                            "--mutator", operator, "--image-builder", "zip-bundle", "--seed", seed,
                            "--experiment-id", identifier, "--output-dir", output / "experiments",
                            "--severities", *levels])
                    experiment = output / "experiments" / identifier
                    checked = validate_experiment(experiment)
                    for entry in checked.cases:
                        row = audit_case(experiment / entry.case_path)
                        fingerprint = (row["clean_sha256"], row["mutated_sha256"], row["evidence_sha256"], row["semantic_truth_sha256"])
                        if repeat == 0:
                            reference[entry.severity] = fingerprint
                        _require(reference[entry.severity] == fingerprint, "repeat evidence or semantic truth differs")
                        row.update({"experiment": identifier, "case_path": f"experiments/{identifier}/{entry.case_path}",
                                    "repeat": repeat, "repeat_fingerprint_confirmed": repeat > 0})
                        rows.append(row)
                # Audit the positive rounding-to-zero boundary via public single
                # case generation, and prove paired generation rejects it.
                tiny = 0.000001
                identifier = f"CASE-M3-TINY-G{generator_index}-O{operator_index}-S{seed_index}"
                invoke(["generate", "--generator", generator, "--records", records, "--mutator", operator,
                        "--seed", seed, "--severity", tiny, "--case-id", identifier, "--output-dir", output / "rounding-cases"])
                row = audit_case(output / "rounding-cases" / identifier)
                _require(row["selected_pages"] == 0 and row["clean_sha256"] == row["mutated_sha256"], "tiny boundary did not round to zero")
                rejected_id = f"EXP-M3-TINY-G{generator_index}-O{operator_index}-S{seed_index}"
                rejected = invoke(["experiment", "--generator", generator, "--records", records, "--mutator", operator,
                                   "--seed", seed, "--severities", tiny, "--experiment-id", rejected_id,
                                   "--output-dir", output / "rounding-rejections"], expected_failure=True)
                _require("positive severity produced unchanged evidence" in rejected.stderr
                         and not (output / "rounding-rejections" / rejected_id).exists(), "rounding rejection was not cleanly enforced")
                row.update({"case_path": f"rounding-cases/{identifier}", "paired_experiment_rejected_as_unchanged": True})
                rounding.append(row)
    result = {"schema_version": "1.0", "created_at": datetime.now(timezone.utc).isoformat(),
              "scope": "standalone subset; WAL is audited by synthdfbench.wal_acceptance",
              "final_claimed_operators": list(OPERATORS), "wal_in_final_claims": False,
              "registered_mutators": [item["name"] for item in default_registry().describe()["mutator"]],
              "records_requested": records, "root_seeds": list(seeds), "positive_levels": list(levels),
              "repeats": repeats, "generators": list(generators),
              "runtime": {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                          "faker": importlib.metadata.version("faker"), "pydantic": importlib.metadata.version("pydantic")},
              "source_module_sha256": _hash(Path(__file__).read_bytes()), "commands": commands,
              "package_source_sha256": {path.relative_to(Path(__file__).parent).as_posix(): sha256(path)
                                         for path in sorted(Path(__file__).parent.rglob("*.py"))},
              "integrated_case_count": len(rows), "rounding_boundary_case_count": len(rounding),
              "all_checks_passed": True, "cases": rows, "rounding_boundary_cases": rounding,
              "forensic_recovery_measured": False}
    (output / "acceptance.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# Member 3 integrated acceptance evidence", "",
             f"Standalone audit: {', '.join(OPERATORS)}. WAL has a separate wal_acceptance runner.", "",
             f"{len(rows)} CLI experiment cases and {len(rounding)} single-case rounding boundaries passed byte audits.", "",
             "| Generator | Operator | Seed | Severity | Effective | Eligible | Selected | Removed bytes | Overwritten bytes | Actual byte differences |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row in rows:
        if row["repeat"] == 0:
            lines.append(f"| {row['generator']} | {row['operator']} | {row['root_seed']} | {row['requested_severity']:g} | "
                         f"{row['effective_severity']:.6f} | {row['eligible_pages']} | {row['selected_pages']} | "
                         f"{row['bytes_removed']} | {row['bytes_overwritten']} | {row['actual_byte_differences']} |")
    lines.extend(["", "Full per-range hashes, source-preservation checks, repeats and command transcripts are in acceptance.json and commands/.",
                  "Ground-truth file hashes are compared before/after each audit. Semantic truth is compared across cases because case IDs legitimately differ.",
                  "Positive severities rounding to no change are accepted by generate and rejected by experiment; both boundaries were exercised.",
                  "These are implementation checks, not forensic recovery measurements.", ""])
    (output / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--records", type=int, default=1000)
    parser.add_argument("--seeds", type=int, nargs="+", default=[12345, 999])
    parser.add_argument("--severities", type=float, nargs="+", default=list(LEVELS))
    parser.add_argument("--generators", nargs="+", choices=GENERATORS, default=list(GENERATORS))
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    try:
        result = run_acceptance(args.output_dir, records=args.records, seeds=args.seeds,
                                levels=args.severities, generators=args.generators, repeats=args.repeats)
    except (OSError, ValueError, SynthDFBenchError) as exc:
        parser.error(str(exc))
    print(f"Accepted {result['integrated_case_count']} integrated cases and "
          f"{result['rounding_boundary_case_count']} rounding boundary cases in the standalone subset.")


if __name__ == "__main__":
    main()
