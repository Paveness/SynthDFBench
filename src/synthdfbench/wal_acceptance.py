"""Run the public WAL experiment workflow and independently audit saved bytes.

This validates mutation mechanics and ordinary SQLite visibility on disposable
copies. It does not run a forensic recovery tool or measure recoverability.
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
from .plugins.member3_wal import FORMAT, GENERATOR, OPERATORS
from .plugins.registry import default_registry
from .storage import read_model, sha256
from .validation import validate_case

PLANS = ((OPERATORS[0], {}), (OPERATORS[1], {}),
         (OPERATORS[2], {"checksum_policy": "preserve"}),
         (OPERATORS[2], {"checksum_policy": "recompute"}))
LEVELS = (.1, .25, .5, 1.0)


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _require(value, message):
    if not value:
        raise SynthDFBenchError(f"WAL acceptance: {message}")


def _inventory(root):
    return {path.relative_to(root).as_posix(): sha256(path) for path in sorted(root.rglob("*")) if path.is_file()}


def _checksum(data, order, state=(0, 0)):
    first, second = state
    for offset in range(0, len(data), 8):
        first = (first + int.from_bytes(data[offset:offset + 4], order) + second) % (2**32)
        second = (second + int.from_bytes(data[offset + 4:offset + 8], order) + first) % (2**32)
    return first, second


def inspect_wal(database: bytes, wal: bytes, *, clean=False):
    """Independent format/checksum scanner, with no contributed parser calls."""
    _require(len(database) >= 100 and database[:16] == b"SQLite format 3\x00", "invalid database header")
    encoded = int.from_bytes(database[16:18], "big")
    size = 65536 if encoded == 1 else encoded
    _require(512 <= size <= 65536 and size & (size - 1) == 0 and len(database) % size == 0,
             "invalid database page layout")
    _require(database[18:20] == b"\x02\x02", "database is not in WAL mode")
    _require(len(wal) >= 32, "missing WAL header")
    magic, version, wal_size = struct.unpack(">III", wal[:12])
    _require(magic in (0x377F0682, 0x377F0683) and version == 3007000 and wal_size == size, "invalid WAL header")
    order = "little" if magic == 0x377F0682 else "big"
    state = _checksum(wal[:24], order)
    _require(struct.pack(">II", *state) == wal[24:32], "invalid WAL header checksum")
    frame_size, frames, stop, invalid = size + 24, [], None, None
    for offset in range(32, len(wal), frame_size):
        number = len(frames) + 1
        if len(wal) - offset < frame_size:
            stop, invalid = "partial_frame", number
            break
        header = wal[offset:offset + 24]
        page, commit = struct.unpack(">II", header[:8])
        if not 1 <= page <= 0xFFFFFFFE or commit > 0xFFFFFFFE:
            stop = "invalid_page_number_or_count"
        elif header[8:16] != wal[16:24]:
            stop = "salt_mismatch"
        else:
            next_state = _checksum(header[:8] + wal[offset + 24:offset + frame_size], order, state)
            if struct.pack(">II", *next_state) != header[16:24]:
                stop = "checksum_mismatch"
            else:
                state = next_state
        if stop:
            invalid = number
            break
        frames.append({"number": number, "page": page, "commit": commit, "offset": offset})
    if stop is None and frames and not frames[-1]["commit"]:
        stop = "uncommitted_tail"
    commits = [frame["number"] for frame in frames if frame["commit"]]
    if clean:
        _require(stop is None and commits and commits[-1] == len(frames), "clean WAL needs a complete valid committed tail")
    reader_frames = commits[-1] if commits else 0
    scan = {"physical_complete_frames": (len(wal) - 32) // frame_size, "valid_frames": len(frames),
            "valid_committed_transactions": len(commits), "reader_frame_count": reader_frames,
            "reader_prefix_size": 32 + reader_frames * frame_size, "first_invalid_frame": invalid,
            "trailing_bytes": (len(wal) - 32) % frame_size, "stop_reason": stop}
    return {"page_size": size, "frame_size": frame_size, "order": order, "frames": frames,
            "commits": commits, "scan": scan}


def committed_images(database, wal, layout):
    """Replay only committed transactions; normalize flags only in RAM."""
    data, size, first = bytearray(database), layout["page_size"], 1
    bound = len(database) // size + len(layout["frames"])
    for frame in layout["frames"]:
        page, count = frame["page"], frame["commit"]
        _require(page <= bound and count <= bound, "WAL exceeds bounded page population")
        end = page * size
        if len(data) < end:
            data.extend(bytes(end - len(data)))
        data[end - size:end] = wal[frame["offset"] + 24:frame["offset"] + 24 + size]
        if count:
            del data[count * size:]
            snapshot = bytearray(data)
            snapshot[18:20] = b"\x01\x01"
            yield first, frame["number"], bytes(snapshot)
            first = frame["number"] + 1


def _normal_database(database):
    snapshot = bytearray(database)
    snapshot[18:20] = b"\x01\x01"
    return bytes(snapshot)


def _url_rows(rows):
    epoch = datetime(1601, 1, 1, tzinfo=timezone.utc)
    result = {}
    for i, url, title, count, stamp in rows:
        if (type(i) is not int or i < 1 or str(i) in result or not isinstance(url, str)
                or not isinstance(title, str) or type(count) is not int or count < 0
                or type(stamp) is not int or stamp < 0):
            raise ValueError("URL query returned values outside the declared clean schema")
        result[str(i)] = {"url": url, "title": title, "visit_count": count,
                          "timestamp": (epoch + timedelta(microseconds=stamp)).strftime("%Y-%m-%dT%H:%M:%S")}
    return result


def _rows(connection):
    return _url_rows(connection.execute("SELECT id,url,title,visit_count,last_visit_time FROM urls"))


def snapshot_rows(image):
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.deserialize(image)
        _require(connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "clean committed snapshot is damaged")
        return _rows(connection)


def sqlite_pair_rows(database, wal):
    """SQLite sees only disposable copies, never the published evidence pair."""
    with tempfile.TemporaryDirectory(prefix="sdf-wal-read-") as directory:
        path = Path(directory) / "history.sqlite"
        path.write_bytes(database)
        Path(str(path) + "-wal").write_bytes(wal)
        try:
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("PRAGMA query_only=ON")
                integrity = [row[0] for row in connection.execute("PRAGMA integrity_check")]
                raw_rows = connection.execute("SELECT id,url,title,visit_count,last_visit_time FROM urls").fetchall()
                try:
                    rows = _url_rows(raw_rows)
                except (TypeError, ValueError, OverflowError) as exc:
                    return {"status": "invalid-values", "raw_url_rows": len(raw_rows), "integrity": integrity,
                            "normalization_error": f"{type(exc).__name__}: {exc}"}
            return {"status": "readable", "rows": rows, "raw_url_rows": len(raw_rows), "integrity": integrity}
        except sqlite3.Error as exc:
            return {"status": "query-error", "error": str(exc)}


def _cell_starts(page, usable):
    if page[0] != 13:
        return ()
    count = int.from_bytes(page[3:5], "big")
    content = int.from_bytes(page[5:7], "big") or 65536
    _require(8 + 2 * count <= content <= usable, "invalid clean cell area")
    starts = [int.from_bytes(page[index:index + 2], "big") for index in range(8, 8 + 2 * count, 2)]
    _require(all(content <= start < usable for start in starts), "invalid clean cell pointer")
    return tuple(sorted(start for start in starts if start + 64 <= usable and any(page[start:start + 64])))


def eligible_frames(database, wal, layout):
    """Independent committed-snapshot DBSTAT ownership and frame-cell parsing."""
    result, size, usable = [], layout["page_size"], layout["page_size"] - database[20]
    for first, last, image in committed_images(database, wal, layout):
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.deserialize(image)
            connection.execute("CREATE VIRTUAL TABLE temp.wal_audit_pages USING dbstat(main)")
            owners = {number: table for table, number in connection.execute(
                "SELECT name,pageno FROM temp.wal_audit_pages WHERE name IN ('urls','visits') "
                "AND pagetype='leaf' AND ncell>0 AND pageno>1")
                if _cell_starts(image[(number - 1) * size:number * size], usable)}
        for frame in layout["frames"][first - 1:last]:
            if frame["page"] in owners:
                page = wal[frame["offset"] + 24:frame["offset"] + 24 + size]
                starts = _cell_starts(page, usable)
                if starts:
                    result.append({"number": frame["number"], "page": frame["page"],
                                   "table": owners[frame["page"]], "starts": starts})
    return result


def audit_wal_case(case: Path, *, reapply=True):
    case = case.resolve(strict=True)
    manifest = validate_case(case)
    _require(manifest.plugins.generator.name == GENERATOR and manifest.plugins.mutator.name in OPERATORS,
             "case is outside the WAL acceptance scope")
    inventory_before = _inventory(case)
    primary = manifest.clean.primary.removeprefix("artifacts/clean/")
    names = [primary, primary + "-wal"]
    for stage, prefix in ((manifest.clean, "artifacts/clean/"), (manifest.mutated, "artifacts/mutated/")):
        _require(stage.format == FORMAT and stage.primary == prefix + primary
                 and sorted(stage.files) == sorted(prefix + name for name in names), "pair is incomplete or incorrectly named")
    original = {name: (case / "artifacts/clean" / name).read_bytes() for name in names}
    changed = {name: (case / "artifacts/mutated" / name).read_bytes() for name in names}
    database, wal, output = original[primary], original[primary + "-wal"], changed[primary + "-wal"]
    clean = inspect_wal(database, wal, clean=True)
    after = inspect_wal(database, output)
    truth = read_model(case / "ground_truth.json", GroundTruth)
    mutation = read_model(case / "mutation.json", MutationLog)
    raw = json.loads(mutation.notes)["wal_report"]
    fixture_notes = json.loads(truth.notes)
    fixture = fixture_notes["member3_wal_fixture"]
    expected_truth = {record.record_id: record.fields for record in truth.records}
    snapshots = list(committed_images(database, wal, clean))
    final_truth = snapshot_rows(snapshots[-1][2])
    baseline_truth = snapshot_rows(_normal_database(database))
    readback = sqlite_pair_rows(database, wal)
    _require(truth.profile == "chrome-history" and truth.artifact_type == "sqlite", "unexpected scoring task")
    _require(expected_truth == final_truth and readback.get("rows") == final_truth
             and readback.get("integrity") == ["ok"], "truth does not describe the final committed pair")
    _require(final_truth != baseline_truth, "WAL fixture does not exercise uncheckpointed changes")
    _require(fixture["database_sha256"] == _hash(database) and fixture["wal_sha256"] == _hash(wal)
             and fixture["transactions"] == len(clean["commits"]) == manifest.config.generator.options["transactions"]
             and fixture["wal_frames"] == len(clean["frames"])
             and fixture["seed"] == manifest.stage_seeds["generator"]
             and fixture["database_not_checkpointed_after_updates"], "fixture provenance differs")
    _require(changed[primary] == database and raw["database_unchanged"]
             and raw["database_sha256"] == _hash(database), "main database changed")
    _require(mutation.before == {name: _hash(data) for name, data in original.items()}
             and mutation.after == {name: _hash(data) for name, data in changed.items()}, "pair hash inventories differ")
    _require(raw["original_wal_sha256"] == _hash(wal) and raw["mutated_wal_sha256"] == _hash(output)
             and raw["original_wal_size"] == len(wal) and raw["mutated_wal_size"] == len(output), "WAL hashes/sizes differ")
    _require(mutation.seed == manifest.stage_seeds["mutator"] == raw["seed"]
             and raw["severity"] == mutation.severity == manifest.config.severity, "seed/severity differs")
    _require(raw["page_size"] == clean["page_size"] and output[:32] == wal[:32], "page size or WAL header changed")
    _require([item.details for item in mutation.changes] == raw["changes"], "typed and raw logs differ")
    for item in mutation.changes:
        _require(item.file == primary + "-wal" and item.details["target"] == "wal"
                 and (item.operation, item.offset, item.length) == (item.details["operation"], item.details["byte_offset"],
                     item.details["byte_end_exclusive"] - item.details["byte_offset"]), "log file/range differs")
    operator, severity = mutation.plugin.name, mutation.severity
    policy = manifest.config.mutator.options.get("checksum_policy")
    if operator == OPERATORS[2]:
        _require(policy == raw["checksum_policy"] and policy in ("preserve", "recompute"), "checksum policy differs")
    population = eligible_frames(database, wal, clean) if operator == OPERATORS[2] else []
    denominator = len(clean["commits"]) if operator == OPERATORS[0] else (
        clean["frame_size"] - 1 if operator == OPERATORS[1] else len(population))
    selected = int(Decimal(str(severity)) * denominator)
    effective = selected / denominator if denominator else 0.0
    checks = {"final_committed_truth_matches_independent_replay_and_sqlite": True,
              "truth_differs_from_checkpointed_baseline": True, "pair_hashes_and_fixture_provenance_match": True,
              "main_database_unchanged": True, "wal_header_preserved": True}
    payload_bytes, checksum_bytes = 0, 0
    if severity == 0:
        _require(wal == output and not mutation.changes and raw["bridge_control_bypass"], "invalid exact pair control")
        checks["exact_control_pair"] = True
    elif operator in OPERATORS[:2]:
        if operator == OPERATORS[0]:
            remaining = denominator - selected
            frames_kept = clean["commits"][remaining - 1] if remaining else 0
            cut = 32 + frames_kept * clean["frame_size"]
            _require(raw["original_transactions"] == denominator and raw["transactions_removed"] == selected
                     and raw["mutated_transactions"] == remaining and raw["mutated_frames"] == frames_kept
                     and raw["original_frames"] == len(clean["frames"])
                     and raw["frames_removed"] == len(clean["frames"]) - frames_kept
                     and raw["original_commit_frames"] == clean["commits"]
                     and raw["wal_bytes_removed"] == len(wal) - cut
                     and raw["checksum_byteorder"] == clean["order"], "transaction rounding/frame metadata differs")
            removed_frames = clean["frames"][frames_kept:]
            _require(len(raw["removed_frames"]) == len(removed_frames), "removed frame inventory differs")
            for declared, frame in zip(raw["removed_frames"], removed_frames, strict=True):
                start, end = frame["offset"], frame["offset"] + clean["frame_size"]
                _require(declared == {"frame_number": frame["number"], "page_number": frame["page"],
                    "commit_page_count": frame["commit"], "byte_offset": start, "byte_end_exclusive": end,
                    "frame_sha256": _hash(wal[start:end])}, "removed-frame hashes/metadata differ")
        else:
            cut = len(wal) - selected
            _require(raw["eligible_bytes"] == denominator and raw["bytes_removed"] == selected
                     and raw["frame_size"] == clean["frame_size"] and raw["original_frames"] == len(clean["frames"])
                     and raw["last_frame_bytes_remaining"] == clean["frame_size"] - selected, "partial-frame rounding differs")
        _require(output == wal[:cut] and len(mutation.changes) == bool(selected), "unlogged truncation or wrong cut")
        if selected:
            item = mutation.changes[0]
            _require((item.operation, item.offset, item.length) == ("truncate", cut, len(wal) - cut)
                     and item.details["bytes_removed"] == len(wal) - cut
                     and item.details["removed_sha256"] == _hash(wal[cut:]), "removed byte range/hash differs")
            if operator == OPERATORS[0]:
                _require(item.details["first_frame_removed"] == frames_kept + 1
                         and item.details["last_frame_removed"] == len(clean["frames"])
                         and item.details["first_transaction_removed"] == remaining + 1
                         and item.details["last_transaction_removed"] == denominator, "removed transaction range differs")
            else:
                _require(item.details["frame_number"] == len(clean["frames"]), "wrong partial frame number")
        checks["floor_rounding_and_exact_retained_prefix"] = True
    else:
        _require(policy == raw["checksum_policy"] and policy in ("preserve", "recompute"), "checksum policy differs")
        _require(raw["eligible_frames"] == denominator and raw["frames_overwritten"] == selected
                 and raw["eligible_population"] == [{"frame_number": row["number"], "table": row["table"],
                     "page_number": row["page"]} for row in population], "frame ownership/population/rounding differs")
        rng = random.Random(mutation.seed)
        chosen = sorted(rng.sample(population, selected), key=lambda row: row["number"])
        rebuilt = bytearray(wal)
        expected_ranges = {}
        for target in chosen:
            frame = clean["frames"][target["number"] - 1]
            relative = rng.choice(target["starts"])
            offset = frame["offset"] + 24 + relative
            expected_ranges[offset] = ("overwrite_payload", wal[offset:offset + 64], bytes(64), target, relative)
            rebuilt[offset:offset + 64] = bytes(64)
        if chosen and policy == "recompute":
            state = _checksum(rebuilt[:24], clean["order"])
            for frame in clean["frames"]:
                start = frame["offset"]
                state = _checksum(rebuilt[start:start + 8] + rebuilt[start + 24:start + clean["frame_size"]], clean["order"], state)
                expected = struct.pack(">II", *state)
                if frame["number"] >= chosen[0]["number"] and wal[start + 16:start + 24] != expected:
                    expected_ranges[start + 16] = ("recompute_checksum", wal[start + 16:start + 24], expected, frame, None)
                    rebuilt[start + 16:start + 24] = expected
        _require(sorted(item.offset for item in mutation.changes) == sorted(expected_ranges),
                 "missing, duplicated or additional overwrite log ranges")
        for item in mutation.changes:
            _require(item.offset in expected_ranges, "unowned frame/window or unexpected checksum range")
            operation, before, replacement, target, relative = expected_ranges[item.offset]
            detail = item.details
            _require(item.operation == operation and item.length == len(replacement)
                     and detail["frame_number"] == target["number"]
                     and detail["before_sha256"] == _hash(before) and detail["after_sha256"] == _hash(replacement)
                     and detail["bytes_overwritten"] == len(replacement)
                     and detail["bytes_changed"] == sum(a != b for a, b in zip(before, replacement)), "window/checksum bytes or metadata differ")
            if operation == "overwrite_payload":
                _require(detail["table"] == target["table"] and detail["page_number"] == target["page"]
                         and detail["page_byte_offset"] == relative, "false frame ownership or cell start")
            else:
                _require(detail["after_hex"] == replacement.hex(), "false checksum replacement")
        _require(output == bytes(rebuilt), "unlogged output bytes or checksum-chain differences")
        payload_bytes = selected * 64
        checksum_count = sum(item[0] == "recompute_checksum" for item in expected_ranges.values())
        checksum_bytes = checksum_count * 8
        _require(raw["checksum_fields_changed"] == checksum_count and raw["payload_bytes_overwritten"] == payload_bytes
                 and raw["checksum_bytes_overwritten"] == checksum_bytes
                 and raw["bytes_changed"] == sum(a != b for a, b in zip(wal, output)), "actual overwritten/changed byte counts differ")
        checks["independent_frame_ownership_seeded_windows_and_checksum_chain"] = True
    _require(raw["effective_severity"] == effective and raw["seed_used"] == bool(selected and operator == OPERATORS[2]),
             "effective severity or seed-use claim differs")
    if "wal_scan" in raw:
        _require(raw["wal_scan"] == after["scan"], "reader-valid prefix scan differs")
    checks["all_output_bytes_and_typed_raw_logs_match"] = True
    visible = sqlite_pair_rows(database, output)
    if operator != OPERATORS[2] or policy == "preserve" or not selected:
        images = list(committed_images(database, output, after))
        expected_visible = snapshot_rows(images[-1][2] if images else _normal_database(database))
        _require(visible.get("rows") == expected_visible and visible.get("integrity") == ["ok"], "SQLite visibility differs from last valid commit")
        checks["sqlite_visibility_matches_last_valid_committed_prefix"] = True
    visible_summary = {key: value for key, value in visible.items() if key != "rows"}
    if "rows" in visible:
        visible_summary["url_rows"] = len(visible["rows"])
        visible_summary["matches_final_clean_truth"] = visible["rows"] == expected_truth
    if manifest.evidence.format == "zip":
        with zipfile.ZipFile(case / manifest.evidence.primary) as archive:
            _require(archive.namelist() == sorted(names)
                     and all(archive.read(name) == changed[name] for name in names), "ZIP omits pair bytes or includes audit/truth files")
        checks["mutated_pair_only_zip_verified"] = True
    else:
        raise SynthDFBenchError("WAL acceptance runner requires zip-bundle evidence")
    if reapply:
        with tempfile.TemporaryDirectory(prefix="sdf-wal-replay-") as directory:
            plugin, options = default_registry().resolve("mutator", manifest.config.mutator)
            context = PluginContext(manifest.case_id, mutation.seed, Path(directory), logging.getLogger("synthdfbench.wal-acceptance"))
            result = plugin.mutate(context, ArtifactSet(format=FORMAT, primary=primary, files=names),
                                   case / "artifacts/clean", severity, options)
            _require(all((Path(directory) / name).read_bytes() == changed[name] for name in names)
                     and json.loads(result.notes)["wal_report"] == raw, "registered bridge replay differs")
        checks["registered_bridge_replay_identical"] = True
    inventory_after = _inventory(case)
    _require(inventory_before == inventory_after, "original case changed during audit/replay/SQLite inspection")
    checks["all_original_case_files_preserved"] = True
    return {"case_id": manifest.case_id, "operator": operator, "checksum_policy": policy,
            "workload": manifest.config.generator.options["workload"], "root_seed": manifest.config.seed,
            "generator_seed": manifest.stage_seeds["generator"], "mutation_seed": mutation.seed,
            "requested_severity": severity, "effective_severity": effective, "eligible_units": denominator,
            "selected_units": selected, "original_frames": len(clean["frames"]), "original_transactions": len(clean["commits"]),
            "original_wal_bytes": len(wal), "mutated_wal_bytes": len(output), "bytes_removed": len(wal) - len(output),
            "payload_bytes_overwritten": payload_bytes, "checksum_bytes_overwritten": checksum_bytes,
            "actual_byte_differences": len(wal) - len(output) if len(output) < len(wal) else sum(a != b for a, b in zip(wal, output)),
            "clean_sha256": mutation.before, "mutated_sha256": mutation.after,
            "evidence_sha256": sha256(case / manifest.evidence.primary), "semantic_truth_sha256": truth_content_hash(truth),
            "ground_truth_records": len(truth.records), "wal_scan": after["scan"], "sqlite_visibility": visible_summary,
            "changes": [item.model_dump(mode="json") for item in mutation.changes],
            "case_inventory_before": inventory_before, "case_inventory_after": inventory_after,
            "checks": checks, "all_checks_passed": True, "forensic_recovery_measured": False}


def run_acceptance(output: Path, *, records=200, transactions=20, seeds=(12345, 999),
                   levels=LEVELS, workloads=("title-updates", "mixed"), repeats=2):
    output = output.resolve()
    _require(not output.exists(), "choose a fresh output folder")
    _require(repeats >= 1 and seeds and workloads and levels and all(0 < level <= 1 for level in levels), "invalid acceptance plan")
    output.mkdir(parents=True)
    (output / "commands").mkdir()
    (output / "recipes").mkdir()
    rows, boundaries, commands = [], [], []

    def invoke(arguments, *, expected_failure=False):
        argv = [sys.executable, "-B", "-m", "synthdfbench", *map(str, arguments)]
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        result = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", env=env)
        stem = f"{len(commands) + 1:03d}"
        (output / "commands" / f"{stem}.stdout.txt").write_text(result.stdout, encoding="utf-8")
        (output / "commands" / f"{stem}.stderr.txt").write_text(result.stderr, encoding="utf-8")
        commands.append({"argv": argv, "exit_code": result.returncode, "expected_failure": expected_failure,
                         "stdout": f"commands/{stem}.stdout.txt", "stderr": f"commands/{stem}.stderr.txt"})
        _require((result.returncode != 0) if expected_failure else result.returncode == 0,
                 f"CLI result failed acceptance: {result.stderr[-1600:]}")
        return result

    for workload_index, workload in enumerate(workloads):
        for plan_index, (operator, options) in enumerate(PLANS):
            recipe = output / "recipes" / f"wal-{workload_index}-{plan_index}.toml"
            text = (f'[run.generator]\nname = "{GENERATOR}"\n[run.generator.options]\nrecords = {records}\n'
                    f'transactions = {transactions}\nworkload = "{workload}"\nupdates_per_transaction = 2\n'
                    f'[run.mutator]\nname = "{operator}"\n')
            if options:
                text += f'[run.mutator.options]\nchecksum_policy = "{options["checksum_policy"]}"\n'
            recipe.write_text(text, encoding="utf-8")
            for seed_index, seed in enumerate(seeds):
                reference = {}
                for repeat in range(repeats):
                    identifier = f"EXP-WAL-A{workload_index}{plan_index}-S{seed_index}-R{repeat}"
                    invoke(["experiment", "--config", recipe, "--seed", seed, "--severities", *levels,
                            "--experiment-id", identifier, "--output-dir", output / "experiments"])
                    experiment = output / "experiments" / identifier
                    manifest = validate_experiment(experiment)
                    for entry in manifest.cases:
                        row = audit_wal_case(experiment / entry.case_path)
                        fingerprint = (row["clean_sha256"], row["mutated_sha256"], row["evidence_sha256"], row["semantic_truth_sha256"])
                        if repeat == 0:
                            reference[entry.severity] = fingerprint
                        _require(reference[entry.severity] == fingerprint, "repeat pair/evidence/truth differs")
                        row.update({"case_path": f"experiments/{identifier}/{entry.case_path}", "repeat": repeat,
                                    "repeat_fingerprint_confirmed": repeat > 0, "experiment": identifier})
                        rows.append(row)
                case_id = f"CASE-WAL-TINY-{workload_index}{plan_index}-S{seed_index}"
                invoke(["generate", "--config", recipe, "--seed", seed, "--severity", .000001,
                        "--case-id", case_id, "--output-dir", output / "rounding-cases"])
                row = audit_wal_case(output / "rounding-cases" / case_id)
                _require(row["selected_units"] == 0 and row["clean_sha256"] == row["mutated_sha256"], "tiny severity did not round to zero")
                rejected_id = f"EXP-WAL-TINY-{workload_index}{plan_index}-S{seed_index}"
                rejected = invoke(["experiment", "--config", recipe, "--seed", seed, "--severities", .000001,
                                   "--experiment-id", rejected_id, "--output-dir", output / "rounding-rejections"], expected_failure=True)
                _require("positive severity produced unchanged evidence" in rejected.stderr
                         and not (output / "rounding-rejections" / rejected_id).exists(), "tiny paired rejection failed")
                row.update({"case_path": f"rounding-cases/{case_id}", "paired_experiment_rejected_as_unchanged": True})
                boundaries.append(row)
    result = {"schema_version": "1.0", "created_at": datetime.now(timezone.utc).isoformat(),
              "scope": "integrated WAL mutations", "wal_in_final_claims": True, "final_claimed_operators": list(OPERATORS),
              "payload_checksum_policies": ["preserve", "recompute"], "runtime": {
                  "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                  "faker": importlib.metadata.version("faker"), "pydantic": importlib.metadata.version("pydantic")},
              "records_requested": records, "transactions": transactions, "seeds": list(seeds),
              "severities": list(levels), "repeats": repeats, "workloads": list(workloads),
              "source_module_sha256": sha256(Path(__file__)),
              "package_source_sha256": {path.relative_to(Path(__file__).parent).as_posix(): sha256(path)
                                         for path in sorted(Path(__file__).parent.rglob("*.py"))},
              "commands": commands, "integrated_case_count": len(rows), "rounding_boundary_case_count": len(boundaries),
              "cases": rows, "rounding_boundary_cases": boundaries, "all_checks_passed": True,
              "forensic_recovery_measured": False}
    (output / "acceptance.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = ["# WAL integrated acceptance evidence", "", f"{len(rows)} CLI experiment cases and {len(boundaries)} rounding-boundary cases passed independent audits.",
             "", "| Workload | Operator | Checksum policy | Seed | Severity | Effective | Eligible units | Selected | Removed bytes | Payload bytes written | Checksum bytes written | Actual differing bytes | SQLite view |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for row in rows:
        if row["repeat"] == 0:
            lines.append(f"| {row['workload']} | {row['operator']} | {row['checksum_policy'] or '-'} | {row['root_seed']} | "
                         f"{row['requested_severity']:g} | {row['effective_severity']:.6f} | {row['eligible_units']} | {row['selected_units']} | "
                         f"{row['bytes_removed']} | {row['payload_bytes_overwritten']} | {row['checksum_bytes_overwritten']} | "
                         f"{row['actual_byte_differences']} | {row['sqlite_visibility']['status']} |")
    lines += ["", "Full pair/case inventories, byte ranges, checksum chains, committed-prefix scans and CLI transcripts are retained in acceptance.json and commands/.",
              "SQLite visibility uses disposable copies and is not a forensic recovery measurement. Clean truth remains the final committed pair state.", ""]
    (output / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--records", type=int, default=200)
    parser.add_argument("--transactions", type=int, default=20)
    parser.add_argument("--seeds", type=int, nargs="+", default=[12345, 999])
    parser.add_argument("--severities", type=float, nargs="+", default=list(LEVELS))
    parser.add_argument("--workloads", choices=["title-updates", "mixed"], nargs="+", default=["title-updates", "mixed"])
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    try:
        result = run_acceptance(args.output_dir, records=args.records, transactions=args.transactions,
            seeds=args.seeds, levels=args.severities, workloads=args.workloads, repeats=args.repeats)
    except (OSError, ValueError, SynthDFBenchError) as exc:
        parser.error(str(exc))
    print(f"Accepted {result['integrated_case_count']} WAL experiment cases and {result['rounding_boundary_case_count']} boundaries.")


if __name__ == "__main__":
    main()
