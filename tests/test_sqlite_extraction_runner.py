"""Independent synthetic behavior tests for the bounded active-urls extractor.

Rows and matching answers are hand-authored. Controlled subprocess outcomes
simulate faults; they are not observations of an external forensic-tool run.
"""

import ast
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from pathlib import Path

import pytest

import synthdfbench
from synthdfbench import sqlite_extraction_runner as runner
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment
from synthdfbench.models import ArtifactSet, GroundTruth, PluginSelection, Record, RunConfig
from synthdfbench.plugins.base import GenerationResult, Generator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reports import collect_experiment_report, generate_experiment_report
from synthdfbench.robustness import generate_robustness_report
from synthdfbench.tool_run_models import RunObservation, ToolDetails
from synthdfbench.tool_runs import record_tool_run, validate_tool_run

REPOSITORY = Path(__file__).resolve().parents[1]
HEADERS = ["id", "url", "title", "visit_count", "typed_count", "last_visit_time", "hidden"]
FIXED_SQL = (
    "SELECT id, url, title, visit_count, typed_count, last_visit_time, hidden "
    "FROM urls ORDER BY id"
)
INPUT_ROWS = [
    (30, "https://snow.test/雪?q=one,two", 'Say "hello"\r\nnext line', 7, 2, 9223372036854775807, 0),
    (2, None, None, None, None, None, None),
    (10, "https://empty.test/", "", 0, 0, -1, 1),
]
ORDERED_ROWS = [
    [2, None, None, None, None, None, None],
    [10, "https://empty.test/", "", 0, 0, -1, 1],
    [30, "https://snow.test/雪?q=one,two", 'Say "hello"\r\nnext line', 7, 2, 9223372036854775807, 0],
]
EXPECTED_CSV = [
    HEADERS,
    ["2", "", "", "", "", "", ""],
    ["10", "https://empty.test/", "", "0", "0", "-1", "1"],
    ["30", "https://snow.test/雪?q=one,two", 'Say "hello"\r\nnext line',
     "7", "2", "9223372036854775807", "0"],
]
REAL_RUN = subprocess.run


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inventory(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in Path(root).rglob("*") if p.is_file()}


def write_database(path, rows=INPUT_ROWS):
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        # Physical order differs; the extra field catches SELECT * / wrong mapping.
        connection.execute(
            "CREATE TABLE urls (noise TEXT, hidden, title, id, typed_count, url, "
            "last_visit_time, visit_count)"
        )
        connection.executemany(
            "INSERT INTO urls(id,url,title,visit_count,typed_count,last_visit_time,hidden,noise) "
            "VALUES(?,?,?,?,?,?,?,?)", [tuple(row) + ("not exported",) for row in rows],
        )
        connection.commit()
    finally:
        connection.close()
    return path


def csv_rows(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


def diagnostics(result):
    assert result.diagnostics_path == result.directory / "execution.json"
    return json.loads(result.diagnostics_path.read_text(encoding="utf-8"))


def frames(rows):
    return b"".join(
        (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8") for row in rows
    )


@pytest.fixture
def database(tmp_path):
    return write_database(tmp_path / "inputs" / "history #100% 雪.sqlite")


def extract(database, tmp_path, attempt_id="EXTRACT-SYNTHETIC", **kwargs):
    return runner.extract_sqlite_urls(
        database, tmp_path / "extractions", attempt_id=attempt_id, **kwargs,
    )


def no_publication(tmp_path):
    output = tmp_path / "extractions"
    assert not (output / "EXTRACT-SYNTHETIC").exists()
    if (output / ".locks").exists():
        assert list((output / ".locks").iterdir()) == []
    if output.exists():
        assert not [p for p in output.iterdir() if p.name.startswith(".stage-")]


def controlled_worker(monkeypatch, *, journal, completed=False, reported_count=None,
                      exit_code=1, timed_out=False, result_present=True, mutate=None,
                      interrupted=False, payload_update=None):
    """One process seam; retain actual runtime, supply independent synthetic rows.

    A healthy real isolated worker supplies its protocol metadata envelope. Only
    the journal/outcome is replaced to simulate interruption or protocol faults.
    Expected rows/counts never come from that worker's output.
    """
    calls = []

    def invoke(command, **kwargs):
        values = list(command)
        copy = Path(values[values.index("--database") + 1])
        rows_path = Path(values[values.index("--rows") + 1])
        result_path = Path(values[values.index("--result") + 1])
        actual = REAL_RUN(command, **kwargs)
        assert actual.returncode == 0, "fault fixture requires a healthy input"
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        rows_path.write_bytes(journal)
        payload.update(
            completed=completed,
            row_count=reported_count if reported_count is not None else journal.count(b"\n"),
            error=None if completed else {
                "stage": "query", "type": "OperationalError",
                "message": "Synthetic interrupted worker fixture",
                "sqlite_errorcode": 11, "sqlite_errorname": "SQLITE_CORRUPT",
            },
        )
        if payload_update:
            payload.update(payload_update)
        if result_present:
            result_path.write_text(json.dumps(payload), encoding="utf-8")
        else:
            result_path.unlink()
        if mutate:
            mutate(copy)
        calls.append((values, kwargs, copy, rows_path, result_path))
        if interrupted:
            raise KeyboardInterrupt
        if timed_out:
            raise subprocess.TimeoutExpired(values, kwargs["timeout"])
        return subprocess.CompletedProcess(values, exit_code)

    monkeypatch.setattr(runner.subprocess, "run", invoke)
    return calls


def test_real_round_trip_independent_no_truth_input(database, tmp_path):
    (database.parent / "ground_truth.json").write_text('{"id":999,"title":"WRONG ANSWER"}')
    (database.parent / "sqlite3.py").write_text("raise RuntimeError('wrong sqlite import')\n")
    before = inventory(database.parent)
    result = extract(database, tmp_path, expected_sha256=digest(database).upper())
    assert (result.status, result.row_count) == ("success", 3)
    assert csv_rows(result.csv_path) == EXPECTED_CSV
    assert all(p.is_absolute() for p in (result.directory, result.csv_path, result.diagnostics_path))
    assert inventory(database.parent) == before
    data = diagnostics(result)
    assert (data["status"], data["row_count"]) == ("success", 3)
    assert data["worker"]["completed"] is True
    assert data["worker"]["exit_code"] == 0
    assert data["worker"]["timed_out"] is False
    assert data["journal"]["complete_rows"] == 3
    assert [json.loads(line) for line in (result.directory / "rows.jsonl").read_bytes().splitlines()] == ORDERED_ROWS
    with pytest.raises(FrozenInstanceError):
        result.status = "failed"
    for name in ("run.json", "evaluation.json", "report.json"):
        assert not list(tmp_path.rglob(name))


def test_visits_dispatch_uses_its_fixed_table_and_preserves_raw_rows(tmp_path):
    """Synthetic dual-table fixture: visits are selected literally, without repair."""
    database = tmp_path / "inputs" / "dual-table.sqlite"
    database.parent.mkdir()
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE urls (id INTEGER, url TEXT, title TEXT, visit_count INTEGER, "
            "typed_count INTEGER, last_visit_time INTEGER, hidden INTEGER)"
        )
        connection.execute("INSERT INTO urls VALUES(1,'https://url.test/','url row',1,0,7,0)")
        # Physical column order differs and the noise column must not leak into the export.
        connection.execute(
            "CREATE TABLE visits (noise TEXT, visit_duration INTEGER, id INTEGER, url INTEGER, "
            "segment_id INTEGER, transition INTEGER, from_visit INTEGER, visit_time INTEGER)"
        )
        connection.executemany(
            "INSERT INTO visits(id,url,visit_time,from_visit,transition,segment_id,visit_duration,noise) "
            "VALUES(?,?,?,?,?,?,?,?)",
            [
                (9, 3, 9223372036854775807, 0, 5, None, 202000000, "ignored"),
                (2, 1, None, None, 1, None, None, "ignored"),
                (9, 3, 9223372036854775807, 0, 5, None, 202000000, "ignored"),
            ],
        )

    visit_result = runner.extract_sqlite_visits(
        database, tmp_path / "extractions", attempt_id="EXTRACT-VISITS",
    )
    assert (visit_result.status, visit_result.row_count) == ("success", 3)
    assert visit_result.csv_path.name == "visits.csv"
    assert csv_rows(visit_result.csv_path) == [
        ["id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration"],
        ["2", "1", "", "", "1", "", ""],
        ["9", "3", "9223372036854775807", "0", "5", "", "202000000"],
        ["9", "3", "9223372036854775807", "0", "5", "", "202000000"],
    ]
    visit_diagnostics = diagnostics(visit_result)
    visit_settings = visit_diagnostics["tool"]["settings"]
    assert visit_settings["query"] == (
        "SELECT id, url, visit_time, from_visit, transition, segment_id, visit_duration "
        "FROM visits ORDER BY id"
    )
    assert visit_settings["headers"] == [
        "id", "url", "visit_time", "from_visit", "transition", "segment_id", "visit_duration",
    ]
    assert visit_diagnostics["method"]["id"] == visit_settings["method_id"]
    assert visit_diagnostics["implementation"]["combined_sha256"]

    url_result = runner.extract_sqlite_urls(
        database, tmp_path / "extractions", attempt_id="EXTRACT-URLS",
    )
    assert (url_result.status, url_result.row_count, url_result.csv_path.name) == ("success", 1, "urls.csv")
    assert csv_rows(url_result.csv_path)[1][1] == "https://url.test/"


def test_provenance_source_snapshots_checksums_and_actual_runtime(database, tmp_path):
    source_hash, source_size = digest(database), database.stat().st_size
    result = extract(database, tmp_path, expected_sha256=source_hash)
    data = diagnostics(result)
    for section in ("input", "isolated_copy"):
        assert data[section]["size_bytes"] == source_size
        assert data[section]["sha256_before"] == data[section]["sha256_after"] == source_hash
        assert data[section]["sidecars_before"] == data[section]["sidecars_after"]
    assert data["input"]["expected_sha256"] == source_hash
    assert Path(data["input"]["path"]) == database.resolve()
    for name in ("sqlite_extraction_runner.py", "sqlite_extraction_worker.py"):
        assert (result.directory / "implementation" / name).read_bytes() == (
            REPOSITORY / "src/synthdfbench" / name
        ).read_bytes()
    declared = {}
    for line in (result.directory / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        checksum, name = line.split("  ", 1)
        assert name not in declared
        assert re.fullmatch("[a-f0-9]{64}", checksum)
        assert digest(result.directory / name) == checksum
        declared[name] = checksum
    assert set(declared) == set(inventory(result.directory)) - {"checksums.sha256"}
    assert {
        "execution.json", "rows.jsonl", "urls.csv", "worker.stdout.txt", "worker.stderr.txt",
        "implementation/sqlite_extraction_runner.py", "implementation/sqlite_extraction_worker.py",
    } <= set(declared)
    assert not list(result.directory.rglob("*.sqlite"))
    assert data["errors"] == []
    assert data["implementation"] and data["outputs"] and data["qualifications"]
    timestamps = [
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        for key, value in data["timing"].items()
        if isinstance(value, str) and ("_at" in key or key.endswith("_utc"))
    ]
    assert timestamps and all(value.utcoffset() is not None for value in timestamps)
    for key, value in data["timing"].items():
        if "duration" in key and value is not None:
            assert math.isfinite(value) and value >= 0


def test_real_subprocess_is_archived_isolated_bounded_and_has_no_answers(database, tmp_path, monkeypatch):
    seen = []

    def observe(command, **kwargs):
        command = list(command)
        copy = Path(command[command.index("--database") + 1])
        archived_worker, cwd = Path(command[3]), Path(kwargs["cwd"])
        assert Path(command[0]).resolve() == Path(sys.executable).resolve()
        assert command[1:3] == ["-I", "-B"]
        assert archived_worker.is_absolute() and archived_worker.parent.name == "implementation"
        assert archived_worker.read_bytes() == (
            REPOSITORY / "src/synthdfbench/sqlite_extraction_worker.py"
        ).read_bytes()
        assert copy.is_absolute() and copy != database.resolve() and copy.is_relative_to(cwd)
        assert copy.read_bytes() == database.read_bytes()
        assert all("truth" not in path.name.lower() for path in cwd.rglob("*"))
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["shell"] is False and kwargs["check"] is False
        assert kwargs["timeout"] == 7.25
        seen.append((copy, cwd))
        return REAL_RUN(command, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", observe)
    assert extract(database, tmp_path, timeout_seconds=7.25).status == "success"
    assert len(seen) == 1
    assert all(not path.exists() for path in seen[0])


def test_worker_stdlib_only_from_other_cwd_with_escaped_uri(database, tmp_path):
    worker = REPOSITORY / "src/synthdfbench/sqlite_extraction_worker.py"
    imports = []
    for node in ast.walk(ast.parse(worker.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imports.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imports.append((node.module or "").split(".")[0])
    assert set(imports) <= sys.stdlib_module_names | {"__future__"}
    cwd = tmp_path / "unrelated"
    cwd.mkdir()
    journal, outcome = cwd / "synthetic-rows.jsonl", cwd / "synthetic-result.json"
    before = digest(database)
    result = REAL_RUN(
        [sys.executable, "-I", "-B", str(worker), "--database", str(database),
         "--rows", str(journal), "--result", str(outcome)],
        cwd=cwd, capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert [json.loads(line) for line in journal.read_bytes().splitlines()] == ORDERED_ROWS
    data = json.loads(outcome.read_text(encoding="utf-8"))
    assert data["completed"] is True and data["row_count"] == 3 and data["protocol_version"] == 1
    assert data["runtime"] and data["controls"]
    assert digest(database) == before


def test_real_empty_success_requires_confirmed_cursor_exhaustion(tmp_path):
    database = write_database(tmp_path / "inputs/empty.sqlite", [])
    result = extract(database, tmp_path)
    assert (result.status, result.row_count) == ("success", 0)
    assert csv_rows(result.csv_path) == [HEADERS]
    data = diagnostics(result)
    assert data["worker"]["completed"] is True
    assert data["worker"]["reported_row_count"] == 0
    assert (result.directory / "rows.jsonl").read_bytes() == b""


@pytest.mark.parametrize("kind", ["invalid", "missing-table", "missing-column", "corrupt-schema", "view", "virtual"])
def test_observed_sqlite_task_failure_has_no_invented_csv(tmp_path, kind):
    database = tmp_path / "inputs" / f"{kind}.sqlite"
    database.parent.mkdir()
    if kind == "invalid":
        database.write_bytes(b"not a SQLite database\n")
    else:
        connection = sqlite3.connect(database)
        try:
            if kind == "missing-table":
                connection.execute("CREATE TABLE unrelated(value TEXT)")
            elif kind == "missing-column":
                connection.execute("CREATE TABLE urls(id INTEGER, url TEXT)")
            elif kind == "corrupt-schema":
                connection.execute("CREATE TABLE urls(id INTEGER)")
                connection.execute("PRAGMA writable_schema=ON")
                connection.execute("UPDATE sqlite_master SET sql='CREATE TABLE urls (' WHERE name='urls'")
            elif kind == "view":
                connection.execute("CREATE VIEW urls AS SELECT 1 AS id, 'x' AS url")
            else:
                try:
                    connection.execute(
                        "CREATE VIRTUAL TABLE urls USING fts5("
                        "id,url,title,visit_count,typed_count,last_visit_time,hidden)"
                    )
                except sqlite3.OperationalError as exc:
                    pytest.skip(f"SQLite cannot construct virtual-table fixture: {exc}")
            connection.commit()
        finally:
            connection.close()
    before = digest(database)
    result = extract(database, tmp_path)
    assert (result.status, result.row_count, result.csv_path) == ("failed", 0, None)
    assert diagnostics(result)["worker"]["completed"] is False
    assert diagnostics(result)["errors"]
    assert not (result.directory / "urls.csv").exists()
    assert digest(database) == before


@pytest.mark.parametrize("value", [b"\x00binary\xff", float("inf"), -float("inf")])
@pytest.mark.parametrize("preceding_rows", [False, True])
def test_unsupported_values_fail_explicitly_with_only_completed_rows(tmp_path, value, preceding_rows):
    valid = (1, "https://valid.test", "valid", 1, 0, 0, 0)
    invalid = (2, "https://invalid.test", value, 1, 0, 0, 0)
    database = write_database(tmp_path / "inputs/unsupported.sqlite", [valid, invalid] if preceding_rows else [invalid])
    result = extract(database, tmp_path)
    assert diagnostics(result)["errors"]
    assert diagnostics(result)["worker"]["completed"] is False
    if preceding_rows:
        assert (result.status, result.row_count) == ("partial", 1)
        assert csv_rows(result.csv_path) == [HEADERS, ["1", "https://valid.test", "valid", "1", "0", "0", "0"]]
    else:
        assert (result.status, result.row_count, result.csv_path) == ("failed", 0, None)
        assert not (result.directory / "urls.csv").exists()


def test_duplicates_and_observed_wrong_values_are_not_filtered_or_repaired(tmp_path):
    row = (1, "https://same.test", "wrong title", 1, 0, 0, 0)
    database = write_database(tmp_path / "inputs/duplicates.sqlite", [row, row])
    (database.parent / "ground_truth.json").write_text('{"title":"correct title"}')
    result = extract(database, tmp_path)
    assert (result.status, result.row_count) == ("success", 2)
    assert csv_rows(result.csv_path) == [
        HEADERS, ["1", "https://same.test", "wrong title", "1", "0", "0", "0"],
        ["1", "https://same.test", "wrong title", "1", "0", "0", "0"],
    ]


@pytest.mark.parametrize("fault", [
    "error-after-row", "timeout-after-row", "timeout-incomplete-tail",
    "no-completion", "mismatched-count", "malformed-complete-frame",
])
def test_controlled_partial_preserves_only_complete_valid_rows(database, tmp_path, monkeypatch, fault):
    journal = frames(ORDERED_ROWS[:1])
    if fault == "timeout-incomplete-tail":
        journal += b'[10, "incomplete'
    if fault == "malformed-complete-frame":
        journal += b'["too", "few"]\n'
    calls = controlled_worker(
        monkeypatch, journal=journal,
        completed=fault in {"mismatched-count", "malformed-complete-frame"},
        reported_count=2 if fault == "mismatched-count" else 1,
        exit_code=0 if fault in {"no-completion", "mismatched-count", "malformed-complete-frame"} else 1,
        timed_out=fault.startswith("timeout"), result_present=fault != "no-completion",
    )
    result = extract(database, tmp_path)
    assert (result.status, result.row_count) == ("partial", 1)
    assert csv_rows(result.csv_path) == EXPECTED_CSV[:2]
    assert (result.directory / "rows.jsonl").read_bytes() == journal
    data = diagnostics(result)
    assert data["errors"]
    assert data["worker"]["timed_out"] == fault.startswith("timeout")
    if fault == "timeout-incomplete-tail":
        assert data["journal"]["incomplete_trailing_frame"] is True
        assert data["journal"]["incomplete_trailing_bytes"] > 0
    if fault == "malformed-complete-frame":
        assert data["journal"]["malformed_frames"]
    assert len(calls) == 1 and not calls[0][2].exists()


@pytest.mark.parametrize("fault", ["error", "timeout", "incomplete", "malformed", "header-only"])
def test_controlled_failure_before_complete_rows_has_no_csv(database, tmp_path, monkeypatch, fault):
    journal = {"error": b"", "timeout": b"", "incomplete": b'[1, "unfinished',
               "malformed": b'not-json\n', "header-only": b""}[fault]
    controlled_worker(
        monkeypatch, journal=journal, completed=False, reported_count=0,
        exit_code=0 if fault == "header-only" else 1,
        timed_out=fault in {"timeout", "incomplete"},
    )
    result = extract(database, tmp_path)
    assert (result.status, result.row_count, result.csv_path) == ("failed", 0, None)
    assert not (result.directory / "urls.csv").exists()
    assert diagnostics(result)["errors"]
    assert diagnostics(result)["worker"]["completed"] is False


@pytest.mark.parametrize("field,value", [
    ("timeout_seconds", True), ("timeout_seconds", False), ("timeout_seconds", 0),
    ("timeout_seconds", -1), ("timeout_seconds", 300.01),
    ("timeout_seconds", float("nan")), ("timeout_seconds", float("inf")),
    ("expected_sha256", "0" * 63), ("expected_sha256", "0" * 65),
    ("expected_sha256", "g" * 64), ("expected_sha256", "0" * 64),
    ("attempt_id", "extract-lower"), ("attempt_id", "EXTRACT-../ESCAPE"),
    ("attempt_id", "EXTRACT-"), ("attempt_id", "EXTRACT-" + "A" * 41),
])
def test_bad_requests_do_not_execute_or_publish(database, tmp_path, monkeypatch, field, value):
    calls = []
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: calls.append((a, kw)))
    options = {"attempt_id": "EXTRACT-SYNTHETIC", field: value}
    with pytest.raises((ValueError, TypeError, SynthDFBenchError)):
        runner.extract_sqlite_urls(database, tmp_path / "extractions", **options)
    assert calls == []
    no_publication(tmp_path)


@pytest.mark.parametrize("kind", ["missing", "directory"])
def test_nonregular_or_missing_source_rejected(tmp_path, kind):
    source = tmp_path / "inputs/source"
    source.parent.mkdir()
    if kind == "directory":
        source.mkdir()
    with pytest.raises((OSError, ValueError, SynthDFBenchError)):
        extract(source, tmp_path)
    no_publication(tmp_path)


@pytest.mark.parametrize("placement", ["containing-directory", "descendant"])
def test_output_outside_database_containing_directory(database, tmp_path, placement):
    output = database.parent if placement == "containing-directory" else database.parent / "nested"
    before = inventory(database.parent)
    with pytest.raises((ValueError, SynthDFBenchError)):
        runner.extract_sqlite_urls(database, output, attempt_id="EXTRACT-UNSAFE")
    assert inventory(database.parent) == before
    assert not (output / "EXTRACT-UNSAFE").exists()


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
@pytest.mark.parametrize("content", [b"", b"synthetic sidecar bytes"])
def test_even_empty_adjacent_sidecars_rejected(database, tmp_path, suffix, content):
    database.with_name(database.name + suffix).write_bytes(content)
    before = inventory(database.parent)
    with pytest.raises((ValueError, SynthDFBenchError)):
        extract(database, tmp_path)
    no_publication(tmp_path)
    assert inventory(database.parent) == before


def test_wal_mode_header_rejected_even_without_sidecars(database, tmp_path):
    content = bytearray(database.read_bytes())
    assert content[:16] == b"SQLite format 3\x00"
    content[18:20] = b"\x02\x02"
    database.write_bytes(content)
    before = digest(database)
    with pytest.raises((ValueError, SynthDFBenchError)):
        extract(database, tmp_path)
    no_publication(tmp_path)
    assert digest(database) == before


@pytest.mark.parametrize("collision", ["destination", "reservation"])
def test_existing_destination_reservation_preserved_before_execution(database, tmp_path, monkeypatch, collision):
    output = tmp_path / "extractions"
    target = output / ("EXTRACT-SYNTHETIC" if collision == "destination" else ".locks/EXTRACT-SYNTHETIC")
    target.mkdir(parents=True)
    marker = target / "owner.txt"
    marker.write_text("existing owner's marker")
    before, calls = inventory(output), []
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: calls.append((a, kw)))
    with pytest.raises((OSError, ValueError, SynthDFBenchError)):
        extract(database, tmp_path)
    assert calls == [] and inventory(output) == before
    assert marker.read_text() == "existing owner's marker"


def make_directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt":
            pytest.skip(f"directory links unavailable: {exc}")
        result = REAL_RUN(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                          capture_output=True, text=True, check=False)
        if result.returncode:
            pytest.skip(f"cannot construct Windows junction fixture: {result.stderr}")


@pytest.mark.parametrize("kind", ["input-component", "output-component"])
def test_linked_directory_and_windows_junction_components_rejected(database, tmp_path, kind):
    link = tmp_path / "linked"
    if kind == "input-component":
        make_directory_link(link, database.parent)
        source, output = link / database.name, tmp_path / "extractions"
    else:
        target = tmp_path / "ordinary-output"
        target.mkdir()
        make_directory_link(link, target)
        source, output = database, link / "extractions"
    before = digest(database)
    with pytest.raises((OSError, ValueError, SynthDFBenchError)):
        runner.extract_sqlite_urls(source, output, attempt_id="EXTRACT-LINKED")
    assert digest(database) == before
    assert not (output / "EXTRACT-LINKED").exists()


def test_linked_input_file_rejected_when_platform_permits_symlinks(database, tmp_path):
    link = database.parent / "linked.sqlite"
    try:
        link.symlink_to(database)
    except OSError as exc:
        pytest.skip(f"file symlinks need Windows symlink privilege: {exc}")
    with pytest.raises((OSError, ValueError, SynthDFBenchError)):
        extract(link, tmp_path)
    no_publication(tmp_path)


@pytest.mark.parametrize("drift", ["source", "copy", "source-sidecar", "copy-sidecar"])
def test_unexpected_source_copy_or_sidecar_drift_aborts_publication(database, tmp_path, monkeypatch, drift):
    def mutate(copy):
        target = database if drift.startswith("source") else copy
        if drift.endswith("sidecar"):
            target.with_name(target.name + "-journal").write_bytes(b"")
        else:
            content = target.read_bytes()
            target.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))

    calls = controlled_worker(
        monkeypatch, journal=frames(ORDERED_ROWS), completed=True, reported_count=3,
        exit_code=0, mutate=mutate,
    )
    with pytest.raises((OSError, ValueError, SynthDFBenchError)):
        extract(database, tmp_path)
    no_publication(tmp_path)
    assert len(calls) == 1 and not calls[0][2].exists()


def test_fresh_ids_and_stable_settings_across_input_hashes_counts_times(database, tmp_path):
    first = runner.extract_sqlite_urls(database, tmp_path / "extractions")
    second_db = write_database(tmp_path / "other-inputs/other.sqlite", INPUT_ROWS[:1])
    second = runner.extract_sqlite_urls(second_db, tmp_path / "extractions")
    assert first.directory != second.directory
    for result in (first, second):
        assert re.fullmatch(r"EXTRACT-[A-Z0-9][A-Z0-9_-]{0,39}", result.directory.name)
    one, two = diagnostics(first), diagnostics(second)
    assert one["input"]["sha256_before"] != two["input"]["sha256_before"]
    assert one["row_count"] == 3 and two["row_count"] == 1
    assert one["tool"] == two["tool"]
    tool = ToolDetails.model_validate(one["tool"])
    serialized = json.dumps(tool.settings, sort_keys=True, ensure_ascii=False)
    assert FIXED_SQL in serialized
    for value in (str(database), str(second_db), str(first.directory), str(second.directory),
                  one["input"]["sha256_before"], two["input"]["sha256_before"],
                  first.directory.name, second.directory.name):
        assert value not in serialized
    assert tool.name and tool.version and tool.settings
    assert sqlite3.sqlite_version in serialized and sys.version.split()[0] in serialized
    assert "query_only" in serialized and "trusted_schema" in serialized
    assert tool.settings["query"] == FIXED_SQL
    assert tool.settings["headers"] == HEADERS
    assert tool.settings["read_only_controls"] == {
        "uri_mode": "ro", "immutable": True, "query_only": True,
        "trusted_schema": False, "extensions_enabled": False,
    }
    runtime = tool.settings["runtime"]
    assert runtime["python_version_full"] == sys.version
    assert Path(runtime["executable"]).resolve() == Path(sys.executable).resolve()
    connection = sqlite3.connect(":memory:")
    try:
        assert runtime["sqlite_source_id"] == connection.execute("SELECT sqlite_source_id()").fetchone()[0]
    finally:
        connection.close()


COMPAT_ROWS = [
    (1, "https://one.test/", "first", 4, 0, 11644473600000000, 0),
    (2, "https://two.test/", "second", 9, 0, 11644473601000000, 0),
    (3, "https://three.test/", "third", 2, 1, 11644473602000000, 1),
]
# Independent predeclared answers: Unix epoch followed by one and two seconds.
COMPAT_TRUTH = [
    Record(record_id="1", fields={"url": "https://one.test/", "title": "first",
                                 "visit_count": 4, "timestamp": "1970-01-01T00:00:00+00:00"}),
    Record(record_id="2", fields={"url": "https://two.test/", "title": "second",
                                 "visit_count": 9, "timestamp": "1970-01-01T00:00:01+00:00"}),
    Record(record_id="3", fields={"url": "https://three.test/", "title": "third",
                                 "visit_count": 2, "timestamp": "1970-01-01T00:00:02+00:00"}),
]


class HandAuthoredURLsGenerator(Generator):
    name, version = "hand-authored-urls", "1.0.0"

    def generate(self, ctx, options):
        database = write_database(ctx.work_dir / "history.sqlite", COMPAT_ROWS)
        return GenerationResult(
            artifacts=ArtifactSet(format="sqlite", primary=database.name, files=[database.name]),
            ground_truth=GroundTruth(
                case_id=ctx.case_id, artifact_type="sqlite", profile="synthetic-urls-test",
                records=COMPAT_TRUTH, notes="Independent hand-authored synthetic test fixture.",
            ),
        )


def test_manual_recording_scoring_and_report_compatibility(tmp_path, monkeypatch):
    registry = default_registry()
    registry.register("generator", HandAuthoredURLsGenerator())
    experiment = generate_experiment(
        RunConfig(generator=PluginSelection(name="hand-authored-urls")),
        tmp_path / "experiments", severities=[], mode="extraction",
        experiment_id="EXP-EXTRACT-COMPAT", registry=registry,
    )
    case = experiment / "cases/CASE-EXTRACT-COMPAT-CONTROL"
    database = case / "artifacts/mutated/history.sqlite"
    before = inventory(experiment)
    success = extract(database, tmp_path, attempt_id="EXTRACT-COMPAT-SUCCESS")
    with monkeypatch.context() as context:
        controlled_worker(context, journal=frames([list(row) for row in COMPAT_ROWS[:2]]),
                          completed=False, reported_count=2, exit_code=1)
        partial = extract(database, tmp_path, attempt_id="EXTRACT-COMPAT-PARTIAL")
    with monkeypatch.context() as context:
        controlled_worker(context, journal=b"", completed=False, reported_count=0)
        failed = extract(database, tmp_path, attempt_id="EXTRACT-COMPAT-FAILED")
    options = json.loads((REPOSITORY / "examples/chrome-extraction-options.json").read_text())
    runs = []
    for result in (success, partial, failed):
        observation = RunObservation(
            tool=ToolDetails.model_validate(diagnostics(result)["tool"]),
            status=result.status, performed_at=datetime.now(timezone.utc),
            error="Synthetic interrupted extraction" if result.status != "success" else None,
            notes="Synthetic integration check; no external forensic-tool run.",
        )
        run_path = record_tool_run(
            case, observation, results_path=result.csv_path, evaluate=result.csv_path is not None,
            evaluator=PluginSelection(name="generic-csv", options=options) if result.csv_path else None,
            output_dir=tmp_path / "runs", run_id="RUN-" + result.status.upper(),
            attachments=[result.diagnostics_path, result.directory / "rows.jsonl"], registry=registry,
        )
        runs.append(validate_tool_run(run_path))
    assert [run.status for run in runs] == ["success", "partial", "failed"]
    assert all(run.recording_method == "manual" for run in runs)
    assert (runs[0].metrics.true_positives, runs[0].metrics.false_positives,
            runs[0].metrics.false_negatives, runs[0].metrics.f1) == (3, 0, 0, 1)
    assert (runs[1].metrics.true_positives, runs[1].metrics.false_positives,
            runs[1].metrics.false_negatives, runs[1].metrics.f1) == (2, 0, 1, 0.8)
    assert runs[2].results is runs[2].evaluation is runs[2].metrics is None
    assert inventory(experiment) == before
    report = collect_experiment_report(experiment, runs_dir=tmp_path / "runs")
    assert len(report.groups) == 1 and len(report.rows) == 3
    assert sum(row.status == "failed" for row in report.rows) == 1
    assert all(row.comparison in {"extraction_only", "not_scored"} for row in report.rows)
    report_root = generate_experiment_report(
        experiment, runs_dir=tmp_path / "runs", output_dir=tmp_path / "reports",
        report_id="REPORT-EXTRACT-COMPAT",
    )
    assert (report_root / "report.json").is_file()
    robust = generate_robustness_report(
        [experiment], runs_dirs=[tmp_path / "runs"], output_dir=tmp_path / "robustness",
        report_id="REPORT-EXTRACT-ROBUST",
    )
    summaries = json.loads((robust / "report.json").read_text())["summaries"]
    assert sum(item["recorded_attempts"] for item in summaries) == 3
    assert sum(item["failed_attempts"] for item in summaries) == 1
    assert sum(item["partial_attempts"] for item in summaries) == 1
    assert inventory(experiment) == before


def run_cli(tmp_path, *arguments):
    cwd = tmp_path / "different-working-directory"
    cwd.mkdir(exist_ok=True)
    environment = {**os.environ, "PYTHONPATH": str(REPOSITORY / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    return REAL_RUN(
        [sys.executable, "-B", "-m", "synthdfbench", *map(str, arguments)],
        cwd=cwd, env=environment, capture_output=True, text=True, check=False, timeout=20,
    )


def test_cli_other_cwd_imports_checkout_and_handles_success_collision(database, tmp_path):
    assert Path(synthdfbench.__file__).resolve().is_relative_to(REPOSITORY / "src")
    probe = REAL_RUN(
        [sys.executable, "-B", "-c", "import synthdfbench; print(synthdfbench.__file__)"],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(REPOSITORY / "src")},
        capture_output=True, text=True, check=False, timeout=10,
    )
    assert probe.returncode == 0, probe.stderr
    assert Path(probe.stdout.strip()).resolve().is_relative_to(REPOSITORY / "src")
    result = run_cli(tmp_path, "extract-sqlite-urls", database, "--output-dir",
                     tmp_path / "cli-extractions", "--attempt-id", "EXTRACT-CLI")
    assert result.returncode == 0, result.stderr
    destination = Path(result.stdout.strip())
    assert destination == (tmp_path / "cli-extractions/EXTRACT-CLI").resolve()
    assert csv_rows(destination / "urls.csv") == EXPECTED_CSV
    assert "success" in result.stderr.lower()
    assert not result.stdout.startswith(("INFO", "ERROR"))
    before = inventory(destination)
    collision = run_cli(tmp_path, "extract-sqlite-urls", database, "--output-dir",
                        tmp_path / "cli-extractions", "--attempt-id", "EXTRACT-CLI")
    assert collision.returncode == 1 and collision.stdout.strip() == ""
    assert "ERROR" in collision.stderr and inventory(destination) == before


def test_cli_help_syntax_empty_success_and_failed_status(tmp_path):
    help_result = run_cli(tmp_path, "extract-sqlite-urls", "--help")
    assert help_result.returncode == 0
    for flag in ("--output-dir", "--attempt-id", "--expected-sha256", "--timeout-seconds"):
        assert flag in help_result.stdout
    syntax = run_cli(tmp_path, "extract-sqlite-urls")
    assert syntax.returncode == 2 and syntax.stdout.strip() == ""
    empty_db = write_database(tmp_path / "inputs/empty.sqlite", [])
    empty = run_cli(tmp_path, "extract-sqlite-urls", empty_db, "--output-dir",
                    tmp_path / "cli", "--attempt-id", "EXTRACT-EMPTY")
    assert empty.returncode == 0, empty.stderr
    assert csv_rows(Path(empty.stdout.strip()) / "urls.csv") == [HEADERS]
    invalid = empty_db.parent / "invalid.sqlite"
    invalid.write_bytes(b"synthetic invalid SQLite")
    failure = run_cli(tmp_path, "extract-sqlite-urls", invalid, "--output-dir",
                      tmp_path / "cli", "--attempt-id", "EXTRACT-FAILED")
    assert failure.returncode == 1
    destination = Path(failure.stdout.strip())
    assert destination.is_dir() and not (destination / "urls.csv").exists()
    assert json.loads((destination / "execution.json").read_text())["status"] == "failed"
    assert "failed" in failure.stderr.lower()


def test_cli_partial_exit_one_publishes_diagnostic_attempt(database, tmp_path, monkeypatch, capsys):
    from synthdfbench.cli import main

    controlled_worker(monkeypatch, journal=frames(ORDERED_ROWS[:1]),
                      completed=False, reported_count=1, exit_code=1)
    status = main([
        "extract-sqlite-urls", str(database), "--output-dir", str(tmp_path / "extractions"),
        "--attempt-id", "EXTRACT-CLI-PARTIAL",
    ])
    captured = capsys.readouterr()
    assert status == 1
    directory = Path(captured.out.strip())
    assert directory == (tmp_path / "extractions/EXTRACT-CLI-PARTIAL").resolve()
    assert csv_rows(directory / "urls.csv") == EXPECTED_CSV[:2]
    assert "partial" in captured.err.lower()


def test_worker_observably_uses_readonly_uri_controls_and_only_the_fixed_data_query(
        database, tmp_path, monkeypatch):
    from synthdfbench import sqlite_extraction_worker as worker

    native_connect = sqlite3.connect
    evidence_queries, connections = [], []

    class ObservedConnection:
        def __init__(self, native, evidence):
            self.native, self.evidence = native, evidence

        def execute(self, sql, *args):
            if self.evidence:
                evidence_queries.append(sql)
                if sql == FIXED_SQL:
                    assert self.native.execute("PRAGMA query_only").fetchone() == (1,)
                    assert self.native.execute("PRAGMA trusted_schema").fetchone() == (0,)
                    with pytest.raises(sqlite3.OperationalError):
                        self.native.execute("CREATE TABLE forbidden_write(value)")
            return self.native.execute(sql, *args)

        def close(self):
            self.native.close()

        def enable_load_extension(self, enabled):
            assert enabled is False, "worker must never enable extensions"
            return self.native.enable_load_extension(False)

        def load_extension(self, *args):
            raise AssertionError("worker must never load an extension")

    def observe_connect(target, **kwargs):
        evidence = target != ":memory:"
        if evidence:
            assert target == database.resolve().as_uri() + "?mode=ro&immutable=1"
            assert kwargs["uri"] is True
            connections.append(target)
        return ObservedConnection(native_connect(target, **kwargs), evidence)

    before = digest(database)
    monkeypatch.setattr(worker.sqlite3, "connect", observe_connect)
    assert worker.main([
        "--database", str(database), "--rows", str(tmp_path / "observed-rows.jsonl"),
        "--result", str(tmp_path / "observed-worker.json"),
    ]) == 0
    assert len(connections) == 1
    assert [sql for sql in evidence_queries if sql.lstrip().upper().startswith("SELECT")] == [FIXED_SQL]
    assert not any("integrity_check" in sql.lower() or "quick_check" in sql.lower()
                   or "count(" in sql.lower().replace(" ", "") for sql in evidence_queries)
    assert digest(database) == before
    assert [json.loads(line) for line in (tmp_path / "observed-rows.jsonl").read_bytes().splitlines()] == ORDERED_ROWS


def test_initial_copy_mismatch_is_rejected_before_worker_execution(database, tmp_path, monkeypatch):
    original_copy = runner.shutil.copyfile
    source_hash, worker_calls = digest(database), []

    def corrupt_copy(source, target):
        answer = original_copy(source, target)
        Path(target).write_bytes(Path(target).read_bytes() + b"synthetic copy fault")
        return answer

    monkeypatch.setattr(runner.shutil, "copyfile", corrupt_copy)
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: worker_calls.append((a, kw)))
    with pytest.raises(SynthDFBenchError):
        extract(database, tmp_path)
    assert worker_calls == []
    assert digest(database) == source_hash
    no_publication(tmp_path)


def test_keyboard_interruption_after_complete_row_is_partial(database, tmp_path, monkeypatch):
    controlled_worker(monkeypatch, journal=frames(ORDERED_ROWS[:1]),
                      completed=False, reported_count=1, interrupted=True)
    result = extract(database, tmp_path)
    assert (result.status, result.row_count) == ("partial", 1)
    assert csv_rows(result.csv_path) == EXPECTED_CSV[:2]
    assert diagnostics(result)["worker"]["interrupted"] is True
    assert any(error["stage"] == "worker_interrupted" for error in diagnostics(result)["errors"])


@pytest.mark.parametrize("invalid_result", [
    {"protocol_version": 999}, {"completed": "yes"}, {"row_count": True},
    {"row_count": -1}, {"controls": None},
])
def test_inconsistent_or_malformed_completion_cannot_claim_success(
        database, tmp_path, monkeypatch, invalid_result):
    controlled_worker(monkeypatch, journal=frames(ORDERED_ROWS[:1]), completed=True,
                      reported_count=1, exit_code=0, payload_update=invalid_result)
    result = extract(database, tmp_path)
    assert (result.status, result.row_count) == ("partial", 1)
    assert csv_rows(result.csv_path) == EXPECTED_CSV[:2]
    assert diagnostics(result)["errors"]


def test_real_timeout_terminates_child_before_parsing_and_keeps_complete_frames(
        database, tmp_path, monkeypatch):
    import time

    # Synthetic delayed subprocess replaces execution at the same process seam.
    # It would leave a marker after its sleep if timeout did not terminate it.
    marker = tmp_path / "child-would-still-be-alive.txt"
    script = (
        "import pathlib,sys,time\n"
        "with pathlib.Path(sys.argv[1]).open('wb') as stream:\n"
        " stream.write(b'[2,null,null,null,null,null,null]\\n[10,\"unfinished'); stream.flush()\n"
        "time.sleep(1.5)\n"
        "pathlib.Path(sys.argv[2]).write_text('child survived timeout')\n"
    )

    def delayed_process(command, **kwargs):
        journal = command[command.index("--rows") + 1]
        return REAL_RUN([sys.executable, "-I", "-B", "-c", script, journal, str(marker)], **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", delayed_process)
    result = extract(database, tmp_path, timeout_seconds=0.5)
    assert (result.status, result.row_count) == ("partial", 1)
    assert csv_rows(result.csv_path) == EXPECTED_CSV[:2]
    data = diagnostics(result)
    assert data["worker"]["timed_out"] is True
    assert data["journal"]["incomplete_trailing_frame"] is True
    assert data["worker"]["exit_code"] is None
    time.sleep(1.6)
    assert not marker.exists()
