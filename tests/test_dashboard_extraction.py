"""Independent GUI extraction tests, isolated synthetic inputs and hand-authored truth.

Controlled failures are explicitly synthetic and do not describe an Autopsy run.
"""

import base64
import csv
import hashlib
from http.client import HTTPConnection
import io
import json
import math
import os
import random
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import zipfile
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

import pytest

import synthdfbench
from synthdfbench import dashboard_extraction as adapter
from synthdfbench import sqlite_extraction_runner as runner
from synthdfbench.dashboard import DashboardServer
from synthdfbench.dashboard_data import DashboardStore
from synthdfbench.dashboard_recording import MAX_UPLOAD_BYTES, RecordingJobs, RecordingRequest
from synthdfbench.dashboard_reporting import ReportingJobs
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import generate_experiment, validate_experiment
from synthdfbench.models import (
    ArtifactSet, GroundTruth, MutationChange, PluginSelection, Record, RunConfig,
)
from synthdfbench.plugins.base import GenerationResult, Generator, MutationResult, Mutator
from synthdfbench.plugins.builtin import NoOpMutator, ZipBundleBuilder
from synthdfbench.plugins.registry import Registry
from synthdfbench.plugins.result_evaluators import GenericCSVEvaluator
from synthdfbench.storage import sha256
from synthdfbench.tool_runs import validate_tool_run

REPOSITORY = Path(__file__).resolve().parents[1]
REAL_RUN = subprocess.run
HEADERS = ["id", "url", "title", "visit_count", "typed_count", "last_visit_time", "hidden"]
ROWS = [
    (3, "https://three.test/", "third", 2, 1, 11644473602000000, 1),
    (1, "https://one.test/", "first", 4, 0, 11644473600000000, 0),
    (2, "https://two.test/", "second", 9, 0, 11644473601000000, 0),
]
# Independent answers declared before extraction: Unix epoch, one and two seconds.
TRUTH = [
    Record(record_id="1", fields={"url": "https://one.test/", "title": "first",
                                 "visit_count": 4, "timestamp": "1970-01-01T00:00:00+00:00"}),
    Record(record_id="2", fields={"url": "https://two.test/", "title": "second",
                                 "visit_count": 9, "timestamp": "1970-01-01T00:00:01+00:00"}),
    Record(record_id="3", fields={"url": "https://three.test/", "title": "third",
                                 "visit_count": 2, "timestamp": "1970-01-01T00:00:02+00:00"}),
]
CHROME_OPTIONS = {
    "column_map": {"record_id": "id", "url": "url", "title": "title",
                   "visit_count": "visit_count", "timestamp": "last_visit_time"},
    "match_fields": ["record_id"],
    "compare_fields": ["url", "title", "visit_count", "timestamp"],
    "timestamp_fields": {"timestamp": {"truth_format": "iso8601", "result_format": "chrome_us",
                                       "naive_timezone": "UTC"}},
    "field_types": {"visit_count": "integer"}, "duplicate_policy": "count-fp",
}
PROVENANCE = {
    "execution.json", "rows.jsonl", "worker.stdout.txt", "worker.stderr.txt",
    "implementation/sqlite_extraction_runner.py", "implementation/sqlite_extraction_worker.py",
    "checksums.sha256",
}


def hashes(root):
    return {p.relative_to(root).as_posix(): sha256(p) for p in root.rglob("*") if p.is_file()}


def write_database(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=DELETE")
        # Physical column order and an extra field catch accidental SELECT * use.
        connection.execute("CREATE TABLE urls(noise TEXT, hidden, title, id, typed_count, url, "
                           "last_visit_time, visit_count)")
        connection.executemany(
            "INSERT INTO urls(id,url,title,visit_count,typed_count,last_visit_time,hidden,noise) "
            "VALUES(?,?,?,?,?,?,?,?)", [tuple(row) + ("unscored noise",) for row in rows])
        connection.commit()
    return path


class SyntheticChromeGenerator(Generator):
    name, version = "sqlite-chrome-history", "1.0.0"

    def __init__(self, *, rows=ROWS, profile="chrome-history", extra_file=False,
                 name="sqlite-chrome-history", artifact_type="sqlite", format="sqlite"):
        self.rows, self.profile, self.extra_file = rows, profile, extra_file
        self.name, self.artifact_type, self.format = name, artifact_type, format

    def generate(self, ctx, options):
        source = write_database(ctx.work_dir / "payload.bin", self.rows)
        files = [source.name]
        if self.extra_file:
            (ctx.work_dir / "support.dat").write_bytes(b"synthetic supporting file")
            files.append("support.dat")
        return GenerationResult(
            artifacts=ArtifactSet(format=self.format, primary=source.name, files=files),
            ground_truth=GroundTruth(case_id=ctx.case_id, artifact_type=self.artifact_type,
                                     profile=self.profile, records=TRUTH,
                                     notes="Hand-authored synthetic GUI integration fixture."))


class SyntheticMutation(Mutator):
    name, version = "synthetic-sqlite-change", "1.0.0"

    def __init__(self, mode):
        self.mode = mode

    def mutate(self, ctx, source, source_dir, severity, options):
        for name in source.files:
            destination = ctx.work_dir / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_dir / name, destination)
        changes = []
        if severity:
            destination = ctx.work_dir / source.primary
            if self.mode == "damaged":
                destination.write_bytes(destination.read_bytes()[:100])
            else:
                with closing(sqlite3.connect(destination)) as connection:
                    connection.execute("UPDATE urls SET title='altered' WHERE id=1")
                    connection.commit()
            changes = [MutationChange(file=source.primary, operation="synthetic-fixture-change",
                                      details={"synthetic": True, "mode": self.mode})]
        return MutationResult(artifacts=source, changes=changes,
                              notes="Synthetic controlled test mutation; no recovery claim.")


@dataclass
class Workspace:
    root: Path
    experiment: Path
    store: DashboardStore
    registry: Registry
    jobs: adapter.ExtractionJobs
    key: str = "EXP-GUI"

    def case(self, variant=False):
        return self.experiment / "cases" / ("CASE-GUI-M001" if variant else "CASE-GUI-CONTROL")

    def payload(self, *, variant=False, **changes):
        return {"request_id": str(uuid4()), "experiment_key": self.key,
                "case_id": self.case(variant).name, **changes}

    @property
    def attempts(self):
        return self.store.results_dir / self.key / "sqlite-extractions"

    @property
    def runs(self):
        return self.store.results_dir / self.key / "runs"


@pytest.fixture
def workspace(tmp_path, request):
    count = 0

    def create(*, mode=None, extractor=None, results_inside=False, **generator_options):
        nonlocal count
        count += 1
        root = tmp_path / str(count)
        root.mkdir()
        (root / "preserve-me.txt").write_bytes(b"unrelated synthetic sentinel")
        registry = Registry()
        generator = SyntheticChromeGenerator(**generator_options)
        for kind, plugin in [("generator", generator), ("mutator", NoOpMutator()),
                             ("image_builder", ZipBundleBuilder()),
                             ("evaluator", GenericCSVEvaluator())]:
            registry.register(kind, plugin)
        if mode:
            registry.register("mutator", SyntheticMutation(mode))
        experiment = generate_experiment(
            RunConfig(generator=PluginSelection(name=generator.name),
                      mutator=PluginSelection(name="synthetic-sqlite-change" if mode else "noop")),
            root / "experiments", severities=[.5] if mode else [],
            mode="corruption" if mode else "extraction", experiment_id="EXP-GUI", registry=registry)
        store = DashboardStore(root, results_dir=experiment / "outputs" if results_inside else None)
        jobs = adapter.ExtractionJobs(store, extractor=extractor)
        request.addfinalizer(jobs.close)
        return Workspace(root, experiment, store, registry, jobs)
    return create


def wait_done(jobs, request_id=None):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        job = jobs.latest(request_id)
        if job and job["status"] != "running":
            return job
        time.sleep(.01)
    raise AssertionError("GUI extraction or recording did not complete within 20 seconds")


def run(workspace, **changes):
    payload = workspace.payload(**changes)
    workspace.jobs.start(payload)
    return payload, wait_done(workspace.jobs, payload["request_id"])


def prepare(workspace, job):
    return workspace.jobs.prepare_recording({"request_id": job["request_id"]})


def decoded(file):
    return base64.b64decode(file["content_base64"], validate=True)


def expected_csv(rows=ROWS):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(HEADERS)
    writer.writerows(sorted(rows))
    return stream.getvalue().encode("utf-8")


def rewrite_inventory(directory):
    inventory = {p.relative_to(directory).as_posix(): sha256(p) for p in directory.rglob("*")
                 if p.is_file() and p.name != "checksums.sha256"}
    (directory / "checksums.sha256").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(inventory.items())), encoding="utf-8")


def controlled_partial(monkeypatch):
    """Synthetic interruption at the process seam, with one predeclared row."""
    def invoke(command, **kwargs):
        actual = REAL_RUN(command, **kwargs)
        assert actual.returncode == 0, "partial fixture requires a healthy worker input"
        rows_path = Path(command[command.index("--rows") + 1])
        result_path = Path(command[command.index("--result") + 1])
        rows_path.write_text(json.dumps(ROWS[1]) + "\n", encoding="utf-8")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        result.update(completed=False, row_count=1, error={
            "stage": "query", "type": "OperationalError", "message": "Synthetic interrupted query",
            "sqlite_errorcode": 11, "sqlite_errorname": "SQLITE_CORRUPT"})
        result_path.write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess(command, 1)
    monkeypatch.setattr(runner.subprocess, "run", invoke)


def test_runtime_import_and_chrome_mapping_are_independently_fixed():
    assert Path(synthdfbench.__file__).resolve().is_relative_to(REPOSITORY / "src")
    assert adapter.CHROME_EVALUATOR_OPTIONS == CHROME_OPTIONS
    assert json.loads((REPOSITORY / "examples/chrome-extraction-options.json").read_text()) == CHROME_OPTIONS
    assert "typed_count" not in CHROME_OPTIONS["compare_fields"]
    assert "hidden" not in CHROME_OPTIONS["compare_fields"]


def test_correct_selected_mutated_input_digest_fixed_scope_and_no_automatic_run(workspace):
    calls = []
    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return runner.extract_sqlite_urls(*args, **kwargs)
    ws = workspace(mode="title", extractor=spy)
    before = hashes(ws.experiment)
    options = ws.jobs.options(ws.key, ws.case(True).name)
    assert options["eligible"] is True
    payload, job = run(ws, variant=True, timeout_seconds=3.25)
    assert job["status"] == "succeeded", job
    assert (job["extraction_status"], job["row_count"], job["csv_available"]) == ("success", 3, True)
    assert len(calls) == 1
    args, kwargs = calls[0]
    source = ws.case(True) / "artifacts/mutated/payload.bin"
    clean = ws.case(True) / "artifacts/clean/payload.bin"
    manifest = json.loads((ws.case(True) / "manifest.json").read_text())
    declared = next(item["sha256"] for item in manifest["files"]
                    if item["path"] == "artifacts/mutated/payload.bin")
    assert source.read_bytes() != clean.read_bytes()
    assert args == (source, ws.attempts)
    assert kwargs == {"attempt_id": job["attempt_id"], "expected_sha256": declared,
                      "timeout_seconds": 3.25}
    assert re.fullmatch(r"EXTRACT-[A-Z0-9][A-Z0-9_-]{0,39}", job["attempt_id"])
    assert job["directory"] == str(ws.attempts / job["attempt_id"])
    assert job["request_id"] == payload["request_id"] and job["case_id"] == ws.case(True).name
    assert not ws.runs.exists()
    assert not list(ws.root.rglob("evaluation.json"))
    assert not list(ws.root.rglob("report.json"))
    assert hashes(ws.experiment) == before
    assert (ws.root / "preserve-me.txt").read_bytes() == b"unrelated synthetic sentinel"


@pytest.mark.parametrize("changes", [
    {"profile": "sqlite-demo"}, {"name": "sqlite-demo"}, {"extra_file": True},
    {"artifact_type": "other"}, {"format": "other"},
])
def test_eligibility_is_saved_profile_and_single_bundle_not_filename_or_query(workspace, changes):
    calls = []
    ws = workspace(extractor=lambda *a, **kw: calls.append((a, kw)), **changes)
    options = ws.jobs.options(ws.key, ws.case().name)
    assert options["eligible"] is False and options["reason"]
    _, job = run(ws)
    assert job["status"] == "failed" and job["extraction_status"] is None
    assert job["row_count"] is None and job["directory"] is None and job["service_error"]
    assert calls == [] and not ws.attempts.exists() and not ws.runs.exists()


@pytest.mark.parametrize("changes", [
    {"request_id": "not-a-uuid"}, {"experiment_key": ""}, {"case_id": "../outside"},
    {"timeout_seconds": True}, {"timeout_seconds": "30"}, {"timeout_seconds": None},
    {"timeout_seconds": 0}, {"timeout_seconds": -1}, {"timeout_seconds": 300.01},
    {"timeout_seconds": math.inf}, {"timeout_seconds": math.nan},
    {"input_path": "arbitrary.sqlite"}, {"output_dir": "outside"}, {"sql": "SELECT 1"},
    {"command": "anything"}, {"executable": "anything"}, {"implementation": "anything"},
    {"attempt_id": "EXTRACT-CLIENT"},
])
def test_strict_request_has_no_path_sql_command_or_client_attempt_controls(workspace, changes):
    ws = workspace()
    with pytest.raises(ValueError):
        ws.jobs.start(ws.payload(**changes))
    assert ws.jobs.latest() is None
    assert not ws.attempts.exists() and not ws.runs.exists()


def test_blocking_extractor_poll_retry_conflicts_fresh_attempts_and_shutdown(workspace):
    entered, release, closed = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def blocked(*args, **kwargs):
        calls.append((args, kwargs))
        entered.set()
        if not release.wait(8):
            raise RuntimeError("synthetic extractor release timed out")
        return runner.extract_sqlite_urls(*args, **kwargs)
    ws = workspace(extractor=blocked)
    payload = ws.payload()
    initial = ws.jobs.start(payload)
    assert entered.wait(3)
    started = time.monotonic()
    for _ in range(20):
        assert ws.jobs.latest(payload["request_id"])["status"] == "running"
    assert time.monotonic() - started < 1, "polling blocked behind extraction work"
    assert ws.jobs.start({**payload, "timeout_seconds": 30.0})["attempt_id"] == initial["attempt_id"]
    with pytest.raises(adapter.ExtractionConflict):
        ws.jobs.start({**payload, "timeout_seconds": 2})
    with pytest.raises(adapter.ExtractionConflict):
        ws.jobs.start(ws.payload())
    def close():
        ws.jobs.close()
        closed.set()
    closing = threading.Thread(target=close)
    closing.start()
    assert not closed.wait(.05), "close returned while its worker was still blocked"
    release.set()
    closing.join(10)
    assert closed.is_set()
    first = wait_done(ws.jobs)
    assert first["status"] == "succeeded", first
    assert len(calls) == 1
    assert ws.jobs.start(payload)["attempt_id"] == first["attempt_id"]
    # A separate live controller verifies deliberate new requests get new IDs.
    second_jobs = adapter.ExtractionJobs(ws.store)
    try:
        second_jobs.start(ws.payload())
        second = wait_done(second_jobs)
        assert second["status"] == "succeeded" and second["attempt_id"] != first["attempt_id"]
        assert Path(first["directory"]).is_dir() and Path(second["directory"]).is_dir()
    finally:
        second_jobs.close()


def test_partial_preserves_real_complete_rows_diagnostics_and_deepcopy(workspace, monkeypatch):
    ws = workspace()
    controlled_partial(monkeypatch)
    _, job = run(ws)
    assert job["status"] == "succeeded", job
    assert (job["extraction_status"], job["row_count"], job["csv_available"]) == ("partial", 1, True)
    directory = Path(job["directory"])
    diagnostic = json.loads((directory / "execution.json").read_text())
    assert job["errors"] == diagnostic["errors"]
    assert any(item["message"] == "Synthetic interrupted query" for item in job["errors"])
    job["errors"][0]["message"] = "caller mutation"
    assert ws.jobs.latest()["errors"] == diagnostic["errors"]
    prepared = prepare(ws, ws.jobs.latest())
    observation = prepared["recording"]["observation"]
    assert observation["status"] == "partial" and "Synthetic interrupted query" in observation["error"]
    assert decoded(prepared["recording"]["results"]) == expected_csv([ROWS[1]])


def test_empty_success_is_header_export_distinct_from_worker_failure_and_service_failure(workspace):
    empty = workspace(rows=[])
    _, job = run(empty)
    assert (job["status"], job["extraction_status"], job["row_count"], job["csv_available"]) == (
        "succeeded", "success", 0, True)
    prepared = prepare(empty, job)
    assert decoded(prepared["recording"]["results"]) == expected_csv([])
    assert prepared["recording"]["evaluator"]["name"] == "generic-csv"
    def unavailable(*args, **kwargs):
        raise OSError("synthetic unavailable extraction storage")
    broken = workspace(extractor=unavailable)
    _, failure = run(broken)
    assert failure["status"] == "failed" and failure["extraction_status"] is None
    assert failure["row_count"] is None and failure["directory"] is None
    assert "synthetic unavailable" in failure["service_error"]
    with pytest.raises((ValueError, SynthDFBenchError)):
        prepare(broken, failure)
    assert not broken.runs.exists()


def test_damaged_but_integrity_valid_case_reaches_actual_worker_without_sql_preflight(workspace, monkeypatch):
    ws = workspace(mode="damaged")
    assert validate_experiment(ws.experiment)
    before = hashes(ws.experiment)
    calls = []
    original = runner.subprocess.run
    def observe(command, **kwargs):
        calls.append(command)
        return original(command, **kwargs)
    monkeypatch.setattr(runner.subprocess, "run", observe)
    def forbidden(*args, **kwargs):
        raise AssertionError("dashboard must not open input SQLite as an eligibility gate")
    # All fixture generation has finished; no in-process SQL is needed thereafter.
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    from synthdfbench.plugins import sqlite_tail_truncate
    monkeypatch.setattr(sqlite_tail_truncate, "inspect_standalone_sqlite", forbidden)
    assert ws.jobs.options(ws.key, ws.case(True).name)["eligible"] is True
    _, job = run(ws, variant=True)
    assert len(calls) == 1 and "--database" in calls[0]
    assert (job["status"], job["extraction_status"], job["row_count"], job["csv_available"]) == (
        "succeeded", "failed", 0, False)
    directory = Path(job["directory"])
    assert not (directory / "urls.csv").exists() and job["errors"]
    prepared = prepare(ws, job)
    recording = prepared["recording"]
    assert recording["results"] is recording["evaluator"] is recording["normalization"] is None
    assert recording["observation"]["status"] == "failed" and recording["observation"]["error"]
    assert len(recording["attachments"]) == 1
    assert hashes(ws.experiment) == before and not ws.runs.exists()


@pytest.mark.parametrize("kind", ["unsafe-key", "foreign-case", "tampered-source", "occupied-output", "inside-experiment"])
def test_selection_and_output_boundaries_fail_without_invoking_extractor(workspace, kind):
    calls = []
    ws = workspace(extractor=lambda *a, **kw: calls.append((a, kw)), results_inside=kind == "inside-experiment")
    changes = {}
    if kind == "unsafe-key":
        changes["experiment_key"] = "../outside"
    elif kind == "foreign-case":
        changes["case_id"] = "CASE-FOREIGN"
    elif kind == "tampered-source":
        (ws.case() / "artifacts/mutated/payload.bin").write_bytes(b"unauthorized test tampering")
    elif kind == "occupied-output":
        ws.attempts.parent.mkdir(parents=True)
        ws.attempts.write_bytes(b"preserve occupied output")
    _, job = run(ws, **changes)
    assert job["status"] == "failed" and job["row_count"] is None and job["extraction_status"] is None
    assert calls == [] and not ws.runs.exists()
    if kind == "occupied-output":
        assert ws.attempts.read_bytes() == b"preserve occupied output"


def make_directory_link(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        if os.name != "nt":
            pytest.skip(f"directory links unavailable: {error}")
        result = REAL_RUN(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                          capture_output=True, text=True, check=False)
        if result.returncode:
            pytest.skip(f"cannot construct junction fixture: {result.stderr}")


def test_linked_output_descendant_cannot_hide_behind_resolve(workspace):
    calls = []
    ws = workspace(extractor=lambda *a, **kw: calls.append((a, kw)))
    target = ws.root / "linked-target"
    target.mkdir()
    (target / "marker.txt").write_bytes(b"preserve link target")
    ws.store.results_dir.mkdir()
    make_directory_link(ws.store.results_dir / ws.key, target)
    _, job = run(ws)
    assert job["status"] == "failed" and calls == []
    assert hashes(target) == {"marker.txt": hashlib.sha256(b"preserve link target").hexdigest()}


@pytest.mark.parametrize("kind", ["wrong-directory", "duplicate-inventory", "unsafe-inventory", "missing-execution", "wrong-count"])
def test_untrusted_published_attempt_is_rejected_and_files_are_kept(workspace, kind):
    published = []
    def faulty(source, output, **kwargs):
        result = runner.extract_sqlite_urls(source, output / "other" if kind == "wrong-directory" else output, **kwargs)
        published.append(result.directory)
        inventory = result.directory / "checksums.sha256"
        if kind == "duplicate-inventory":
            inventory.write_bytes(inventory.read_bytes() + inventory.read_bytes().splitlines(keepends=True)[0])
        elif kind == "unsafe-inventory":
            inventory.write_text(inventory.read_text() + "0" * 64 + "  ../escape.txt\n")
        elif kind == "missing-execution":
            (result.directory / "execution.json").unlink()
        elif kind == "wrong-count":
            result = replace(result, row_count=99)
        return result
    ws = workspace(extractor=faulty)
    _, job = run(ws)
    assert job["status"] == "failed" and job["extraction_status"] is None and job["row_count"] is None
    assert published[0].is_dir(), "adapter must preserve rejected diagnostic publication"
    assert not ws.runs.exists()
    with pytest.raises((ValueError, SynthDFBenchError)):
        prepare(ws, job)
    with pytest.raises((ValueError, SynthDFBenchError)):
        ws.jobs.folder({"request_id": job["request_id"]})


def test_preparation_keeps_original_export_and_exact_deterministic_provenance_without_writes(workspace):
    ws = workspace()
    _, job = run(ws)
    directory = Path(job["directory"])
    before = hashes(ws.root)
    prepared = prepare(ws, job)
    assert prepare(ws, job) == prepared
    assert re.fullmatch(r"[0-9a-f]{64}", prepared["identity"])
    assert prepared["request_id"] == job["request_id"]
    recording = prepared["recording"]
    diagnostic = json.loads((directory / "execution.json").read_text())
    assert recording["experiment_key"] == ws.key and recording["case_id"] == ws.case().name
    assert recording["input_kind"] == "artifact" and recording["normalization"] is None
    assert recording["observation"]["tool"] == diagnostic["tool"]
    assert recording["observation"]["performed_at"] == diagnostic["timing"]["attempt_started_at"]
    assert recording["observation"]["error"] is None
    assert job["attempt_id"] in recording["observation"]["notes"]
    assert sha256(ws.case() / "artifacts/mutated/payload.bin") in recording["observation"]["notes"]
    assert recording["results"]["name"] == "urls.csv"
    assert decoded(recording["results"]) == (directory / "urls.csv").read_bytes() == expected_csv()
    assert recording["evaluator"] == {"name": "generic-csv", "options": CHROME_OPTIONS}
    assert len(recording["attachments"]) == 1
    with zipfile.ZipFile(io.BytesIO(decoded(recording["attachments"][0]))) as archive:
        assert len(archive.infolist()) == 7 and set(archive.namelist()) == PROVENANCE
        for name in PROVENANCE:
            assert archive.read(name) == (directory / name).read_bytes()
    # The ordinary unchanged request validator accepts the prepared observation.
    RecordingRequest.model_validate({"request_id": str(uuid4()), **recording})
    assert hashes(ws.root) == before and not ws.runs.exists()
    assert ws.jobs.folder({"request_id": job["request_id"]}) == directory


@pytest.mark.parametrize("name", ["urls.csv", "execution.json", "checksums.sha256", "implementation/sqlite_extraction_worker.py", "coherent-execution", "coherent-checksums"])
def test_pinned_original_payloads_cannot_be_reauthorized_by_rewriting_checksums(workspace, name):
    ws = workspace()
    _, job = run(ws)
    prepared = prepare(ws, job)
    directory = Path(job["directory"])
    target = directory / ("execution.json" if name == "coherent-execution" else "checksums.sha256" if name == "coherent-checksums" else name)
    if name == "coherent-execution":
        diagnostic = json.loads(target.read_text())
        diagnostic["qualifications"].append("Synthetic coherent diagnostic rewrite")
        target.write_text(json.dumps(diagnostic), encoding="utf-8")
        rewrite_inventory(directory)
    elif name == "coherent-checksums":
        target.write_text("\n".join(reversed(target.read_text().splitlines())) + "\n", encoding="utf-8")
    else:
        target.write_bytes(target.read_bytes() + b"\nsynthetic later tamper")
        if name != "checksums.sha256":
            rewrite_inventory(directory)
    with pytest.raises((ValueError, SynthDFBenchError)):
        prepare(ws, job)
    # Folder access remains useful for inspecting the preserved, changed files.
    assert ws.jobs.folder({"request_id": job["request_id"]}) == directory
    assert target.is_file() and prepared["identity"] and not ws.runs.exists()


def test_preparation_rejects_source_and_manifest_identity_changes(workspace):
    ws = workspace()
    _, job = run(ws)
    prepare(ws, job)
    case = ws.case()
    manifest_path = case / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["environment"]["synthetic_identity"] = "changed since execution"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    checksum = case / "checksums.sha256"
    lines = checksum.read_text().splitlines()
    checksum.write_text("\n".join(f"{sha256(manifest_path)}  manifest.json" if line.endswith("  manifest.json") else line
                                 for line in lines) + "\n", encoding="utf-8")
    experiment_path = ws.experiment / "experiment.json"
    experiment = json.loads(experiment_path.read_text())
    experiment["cases"][0]["manifest_sha256"] = sha256(manifest_path)
    experiment_path.write_text(json.dumps(experiment), encoding="utf-8")
    (ws.experiment / "experiment.sha256").write_text(f"{sha256(experiment_path)}  experiment.json\n", encoding="utf-8")
    assert validate_experiment(ws.experiment), "identity fixture must remain independently integrity-valid"
    with pytest.raises((ValueError, SynthDFBenchError)):
        prepare(ws, job)
    assert not ws.runs.exists()


def test_oversize_combined_recording_handoff_preserves_valid_extraction_and_folder(workspace):
    # CSV and compressed provenance each fit individually; together exceed 10 MiB.
    title = base64.b64encode(random.Random(3215).randbytes(5 * 1024 * 1024)).decode("ascii")
    rows = [(1, "https://large.test/", title, 1, 0, 11644473600000000, 0)]
    ws = workspace(rows=rows)
    _, job = run(ws)
    assert job["status"] == "succeeded" and job["extraction_status"] == "success", job
    directory = Path(job["directory"])
    assert (directory / "urls.csv").stat().st_size < MAX_UPLOAD_BYTES
    with pytest.raises((ValueError, SynthDFBenchError), match="10 MiB"):
        prepare(ws, job)
    assert ws.jobs.folder({"request_id": job["request_id"]}) == directory
    assert not ws.runs.exists() and (directory / "urls.csv").is_file()


def test_explicit_unchanged_recording_and_reporting_score_hand_authored_rows_only_after_save(workspace):
    ws = workspace(mode="damaged")
    source_before = hashes(ws.experiment)
    _, success_job = run(ws)
    _, failed_job = run(ws, variant=True)
    assert success_job["status"] == failed_job["status"] == "succeeded"
    prepared = [prepare(ws, job) for job in (success_job, failed_job)]
    assert not ws.runs.exists() and not list(ws.root.rglob("evaluation.json"))
    recording = RecordingJobs(ws.store, registry=ws.registry)
    reporting = ReportingJobs(ws.store)
    try:
        runs = []
        for number, observation in enumerate(prepared):
            payload = {"request_id": str(uuid4()), "run_id": f"RUN-EXPLICIT-{number}", **observation["recording"]}
            recording.start(payload)
            result = wait_done(recording, payload["request_id"])
            assert result["status"] == "succeeded", result
            assert recording.start(payload)["run_id"] == result["run_id"]
            runs.append(validate_tool_run(Path(result["directory"])))
        assert len(list(ws.runs.glob("RUN-*"))) == 2
        assert all(item.recording_method == "manual" for item in runs)
        metrics = runs[0].metrics
        assert (metrics.true_positives, metrics.false_positives, metrics.false_negatives,
                metrics.precision, metrics.recall, metrics.f1) == (3, 0, 0, 1, 1, 1)
        assert runs[1].results is runs[1].evaluation is runs[1].metrics is None
        assert runs[1].status == "failed" and runs[1].error
        assert runs[0].tool == runs[1].tool
        assert runs[0].performed_at.isoformat() == prepared[0]["recording"]["observation"]["performed_at"].replace("Z", "+00:00")
        assert len(runs[0].attachments) == len(runs[1].attachments) == 1
        reporting.start({"request_id": str(uuid4()), "experiment_key": ws.key,
                         "report_id": "REPORT-EXPLICIT"})
        report_job = wait_done(reporting)
        assert report_job["status"] == "succeeded", report_job
        report = json.loads((Path(report_job["directory"]) / "report.json").read_text())
        by_status = {row["status"]: row for row in report["rows"]}
        assert by_status["success"]["evaluation"]["metrics"]["true_positives"] == 3
        assert by_status["failed"]["evaluation"] is None
        with (Path(report_job["directory"]) / "report.csv").open(newline="", encoding="utf-8") as stream:
            failed = next(row for row in csv.DictReader(stream) if row["status"] == "failed")
        assert failed["f1"] == "" and failed["precision"] == "" and failed["recall"] == ""
        assert hashes(ws.experiment) == source_before
    finally:
        recording.close()
        reporting.close()


@pytest.fixture
def http_server(workspace, request):
    ws = workspace()
    opened = []
    server = DashboardServer(ws.store, folder_opener=opened.append)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def stop():
        server.shutdown()
        server.server_close()
        thread.join(5)
    request.addfinalizer(stop)
    return ws, server, opened


def http(server, path, *, method="GET", body=None, headers=None, authenticated=True):
    values = {"X-Dashboard-Token": server.token} if authenticated else {}
    if body is not None:
        values["Content-Type"] = "application/json"
    values.update(headers or {})
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=values)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_http_extraction_assets_auth_scoped_actions_and_retry(http_server):
    ws, server, opened = http_server
    query = f"/api/extraction-options?key={ws.key}&case_id={ws.case().name}"
    for changes in [{"authenticated": False}, {"headers": {"Origin": "https://outside.test"}},
                    {"headers": {"Host": "outside.test"}}]:
        assert http(server, query, **changes)[0] == 403
    status, headers, body = http(server, query)
    assert status == 200 and json.loads(body)["eligible"] is True
    assert headers["Cache-Control"] == "no-store"
    assert http(server, "/api/extraction")[2] == b"null"
    status, headers, body = http(server, "/extraction.js", authenticated=False)
    assert status == 200 and "javascript" in headers["Content-Type"]
    assert b"/api/run-sqlite-extraction" in body
    assert b'/extraction.js' in http(server, "/", authenticated=False)[2]
    payload = ws.payload()
    status, _, body = http(server, "/api/run-sqlite-extraction", method="POST", body=json.dumps(payload))
    assert status == 202
    accepted = json.loads(body)
    result = wait_done(server.extraction, payload["request_id"])
    assert result["status"] == "succeeded", result
    status, _, body = http(server, "/api/run-sqlite-extraction", method="POST", body=json.dumps(payload))
    assert status == 202 and json.loads(body)["attempt_id"] == accepted["attempt_id"]
    assert http(server, "/api/run-sqlite-extraction", method="POST",
                body=json.dumps({**payload, "timeout_seconds": 2}))[0] == 409
    observation = json.dumps({"request_id": payload["request_id"]})
    assert http(server, "/api/prepare-extraction-recording", method="POST", body=observation)[0] == 200
    assert http(server, "/api/open-extraction-folder", method="POST", body=observation)[0] == 200
    assert opened == [Path(result["directory"])]
    assert not ws.runs.exists()
    assert http(server, "/api/extraction?request_id=invalid")[0] == 400


@pytest.mark.parametrize("path", ["/api/run-sqlite-extraction", "/api/prepare-extraction-recording", "/api/open-extraction-folder"])
def test_http_extraction_requires_bounded_json_and_no_paths(http_server, path):
    ws, server, opened = http_server
    for changes in [{"authenticated": False}, {"headers": {"Origin": "https://outside.test"}},
                    {"headers": {"Host": "outside.test"}}]:
        assert http(server, path, method="POST", body="{}", **changes)[0] == 403
    for body in ["{", "[]", "null", json.dumps({"request_id": str(uuid4()), "path": "arbitrary"})]:
        assert http(server, path, method="POST", body=body)[0] == 400
    for headers in [{"Content-Type": "text/plain"}, {"Content-Length": "65537"},
                    {"Transfer-Encoding": "chunked"}]:
        assert http(server, path, method="POST", body="{}", headers=headers)[0] == 400
    assert server.extraction.latest() is None and opened == []
    assert not ws.attempts.exists() and not ws.runs.exists()


def test_completed_session_retry_and_deliberate_rerun_have_stable_then_fresh_ids(workspace):
    ws = workspace()
    payload, first = run(ws)
    before = hashes(Path(first["directory"]))
    assert ws.jobs.start(payload)["attempt_id"] == first["attempt_id"]
    _, second = run(ws)
    assert second["status"] == "succeeded" and second["attempt_id"] != first["attempt_id"]
    assert hashes(Path(first["directory"])) == before
    assert len(list(ws.attempts.glob("EXTRACT-*"))) == 2


def test_expensive_validation_does_not_hold_the_poll_lock(workspace, monkeypatch):
    ws = workspace()
    entered, release = threading.Event(), threading.Event()
    original = adapter.validate_experiment
    def slow(*args, **kwargs):
        entered.set()
        if not release.wait(8):
            raise RuntimeError("synthetic validation release timed out")
        return original(*args, **kwargs)
    monkeypatch.setattr(adapter, "validate_experiment", slow)
    try:
        payload = ws.payload()
        ws.jobs.start(payload)
        assert entered.wait(3)
        started = time.monotonic()
        assert ws.jobs.latest(payload["request_id"])["status"] == "running"
        assert time.monotonic() - started < 1
    finally:
        release.set()
    assert wait_done(ws.jobs)["status"] == "succeeded"


def test_preparation_blocks_source_drift_after_a_successful_attempt(workspace):
    ws = workspace()
    _, job = run(ws)
    prepare(ws, job)
    source = ws.case() / "artifacts/mutated/payload.bin"
    source.write_bytes(source.read_bytes() + b"synthetic unexpected later modification")
    with pytest.raises((ValueError, SynthDFBenchError)):
        prepare(ws, job)
    assert not ws.runs.exists()


NODE_HARNESS = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const plain = value => JSON.parse(JSON.stringify(value));
const deferred = () => { let resolve, reject; const promise = new Promise((a,b) => {resolve=a; reject=b;}); return {promise,resolve,reject}; };
const tick = async () => { await new Promise(resolve => setImmediate(resolve)); };
class Element {
  constructor(id='') { this.id=id; this.value=''; this.textContent=''; this.disabled=false; this.hidden=false; this.open=false; this.files=[]; this.children=[]; this.events={}; this.isConnected=true; }
  addEventListener(name, action) { (this.events[name] ||= []).push(action); }
  async fire(name, fields={}) { for (const action of this.events[name] || []) await action({target:this,preventDefault(){},...fields}); }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children=[...children]; }
  get firstChild() { return this.children[0]; }
  reset() {}
  reportValidity() { return true; }
  showModal() { this.open=true; }
  close() { this.open=false; for (const action of this.events.close || []) action({target:this}); }
}
function harness(filename) {
  const nodes = new Map(), calls=[], navigated=[], recorded=[];
  const get = id => { if(!nodes.has(id)) nodes.set(id,new Element(id)); return nodes.get(id); };
  const element=(tag,cls,text) => {const node=new Element(); node.className=cls; node.textContent=text || ''; return node;};
  let route=async () => null, serial=0;
  const context={console, Uint8Array, Date, Intl, URL, window:{}, state:{key:'EXP-A',data:null,revision:1},
    $:get, el:element, add:(parent,...nodes) => {parent.append(...nodes); return parent;},
    button:(text,action) => {const node=element('button','',text); node.addEventListener('click',action); return node;},
    setTimeout:() => 1,clearTimeout:() => {},
    crypto:{randomUUID:() => `00000000-0000-4000-8000-${String(++serial).padStart(12,'0')}`},
    btoa:value => Buffer.from(value,'binary').toString('base64'),
    api:async (path,body) => {calls.push({path,body:body ? plain(body) : null}); return route(path,body);},
    notice:() => {},renderExperiment:() => {},
    selectExperiment:async key => {navigated.push(key); context.state.key=key; ++context.state.revision;},
  };
  context.window.openRecordingForm=async (...args) => {recorded.push(args); return true;};
  vm.createContext(context); vm.runInContext(fs.readFileSync(filename,'utf8'),context,{filename});
  return {context,get,calls,navigated,recorded,setRoute:callback => {route=callback;}};
}
const options=(key,caseId) => ({eligible:true,reason:null,experiment_id:key,case_id:caseId,
 input:{path:`${key}/${caseId}/payload.bin`,sha256:'a'.repeat(64)},output_directory:`results/${key}/sqlite-extractions`,
 method:{name:'SQLite query',version:'1',scope:'active urls only'},timeout_seconds:30,max_timeout_seconds:300});
const job=payload => ({request_id:payload.request_id,key:payload.experiment_key,experiment_id:payload.experiment_key,
 case_id:payload.case_id,attempt_id:'EXTRACT-SYNTHETIC',status:'succeeded',phase:'finished',message:'Synthetic completed',
 extraction_status:'success',row_count:3,csv_available:true,directory:'synthetic-output',errors:[],service_error:null});
const buttonNamed=(root,text) => { if(root.textContent===text)return root; for(const child of root.children){const found=buttonNamed(child,text); if(found)return found;} return null; };
const recordOptions={evaluators:[{name:'generic-csv',version:'1',options_schema:{}},{name:'sqlite-extraction-csv',version:'1',options_schema:{}},{name:'demo-csv',version:'1',options_schema:{}}],results_dir:'results',max_upload_bytes:10485760,max_attachments:5};
const caseInfo=(id='CASE-A') => ({case_id:id,role:'control',severity:0,artifact_file:'synthetic-input',evidence_file:'synthetic-evidence'});
const prepared=() => ({request_id:'11111111-1111-4111-8111-111111111111',identity:'pinned-identity',
 context:{key:'EXP-A',experiment_id:'EXP-A',case:caseInfo()},recording:{experiment_key:'EXP-A',case_id:'CASE-A',input_kind:'artifact',
 observation:{tool:{name:'SQLite query',version:'1',settings:{query:'fixed query',runtime:'actual runtime'}},status:'success',
 performed_at:'2026-01-01T00:00:00.123456+00:00',error:null,notes:'original supervised note'},
 results:{name:'urls.csv',content_base64:'aWQKdGVzdAo='},attachments:[{name:'provenance.zip',content_base64:'UEs='}],
 evaluator:{name:'generic-csv',options:{match_fields:['record_id']}},normalization:null}});
"""


def run_frontend(script, *, asset):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is unavailable for the bounded frontend behavior harness")
    code = NODE_HARNESS + "\n(async () => {\n" + script + "\n})().catch(error => {console.error(error);process.exitCode=1;});"
    result = REAL_RUN([node, "-e", code, str(REPOSITORY / "src/synthdfbench/dashboard_assets" / asset)],
                      capture_output=True, text=True, check=False, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_frontend_extraction_ignores_late_options_and_preparation_and_keeps_captured_selection():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick();
const a=deferred(),b=deferred(),preparation=deferred();
h.setRoute(async(path,payload) => {
 if(path.startsWith('/api/extraction-options')) {
  const key=new URL(path,'http://local').searchParams.get('key');
  return key==='EXP-A'?a.promise:key==='EXP-B'?b.promise:options(key,'CASE-C');
 }
 if(path==='/api/run-sqlite-extraction')return job(payload);
 if(path==='/api/prepare-extraction-recording')return preparation.promise;
 return null;
});
const openingA=h.context.window.openExtractionForm('EXP-A','CASE-A');
h.get('extraction-dialog').close();
const openingB=h.context.window.openExtractionForm('EXP-B','CASE-B');
b.resolve(options('EXP-B','CASE-B')); await openingB;
a.resolve(options('EXP-A','CASE-A')); await openingA;
assert.match(h.get('extraction-input').textContent,/EXP-B\/CASE-B/);
h.context.state.key='EXP-OTHER';
await h.get('extraction-form').fire('submit');
const sent=h.calls.find(call=>call.path==='/api/run-sqlite-extraction').body;
assert.equal(sent.experiment_key,'EXP-B'); assert.equal(sent.case_id,'CASE-B');
assert.equal(h.context.state.key,'EXP-OTHER'); assert.equal(h.navigated.length,0);
const review=buttonNamed(h.get('extraction-result'),'Review and record'); assert.ok(review);
const waiting=review.fire('click'); await tick(); h.get('extraction-dialog').close();
await h.context.window.openExtractionForm('EXP-C','CASE-C');
preparation.resolve(prepared()); await waiting;
assert.equal(h.recorded.length,0); assert.match(h.get('extraction-input').textContent,/EXP-C\/CASE-C/);
""", asset="extraction.js")


def test_frontend_uncertain_extraction_retry_resends_identical_uuid_and_choices():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick(); let attempts=0;
h.setRoute(async(path,payload) => {
 if(path.startsWith('/api/extraction-options')) return options('EXP-A','CASE-A');
 if(path==='/api/run-sqlite-extraction') {if(++attempts===1)throw Error('synthetic lost response'); return job(payload);}
 return null;
});
await h.context.window.openExtractionForm('EXP-A','CASE-A');
await h.get('extraction-form').fire('submit');
h.get('extraction-dialog').close(); h.context.state.key='EXP-B';
await h.context.window.openExtractionForm('EXP-B','CASE-B');
h.get('extraction-timeout').value='299';
await h.get('extraction-form').fire('submit');
const sent=h.calls.filter(call=>call.path==='/api/run-sqlite-extraction').map(call=>call.body);
assert.equal(sent.length,2); assert.deepEqual(sent[0],sent[1]);
assert.equal(sent[1].experiment_key,'EXP-A'); assert.equal(sent[1].case_id,'CASE-A'); assert.equal(sent[1].timeout_seconds,30);
assert.equal(h.navigated.length,0);
""", asset="extraction.js")


def test_frontend_normal_recording_defaults_use_captured_context_and_ignore_closed_options():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick(); const first=deferred();
h.context.state.data={experiment:{experiment_id:'EXP-A'},cases:[caseInfo()],extraction_test:{evaluator:'sqlite-extraction-csv'}};
h.setRoute(async path => path==='/api/recording-options'?first.promise:null);
const opening=h.context.window.openRecordingForm('EXP-A','CASE-A');
h.context.state.key='EXP-B'; h.context.state.data={experiment:{experiment_id:'EXP-B'},cases:[caseInfo('CASE-B')],extraction_test:{evaluator:'demo-csv'}};
first.resolve(recordOptions); assert.equal(await opening,true);
assert.equal(h.get('record-evaluator').value,'sqlite-extraction-csv');
assert.equal(h.get('record-experiment').textContent,'EXP-A');
h.get('record-options').value='{"synthetic_manual_option":true}';
h.get('record-evaluator').value='generic-csv'; await h.get('record-evaluator').fire('change');
assert.deepEqual(JSON.parse(h.get('record-options').value),{});
h.get('record-dialog').close();
const late=deferred(),next=deferred(); let count=0;
h.setRoute(async path => path==='/api/recording-options'?(++count===1?late.promise:next.promise):null);
h.context.state.key='EXP-A'; h.context.state.data={experiment:{experiment_id:'EXP-A'},cases:[caseInfo()]};
const stale=h.context.window.openRecordingForm('EXP-A','CASE-A'); h.get('record-dialog').close();
h.context.state.key='EXP-B'; h.context.state.data={experiment:{experiment_id:'EXP-B'},cases:[caseInfo('CASE-B')],extraction_test:{evaluator:'demo-csv'}};
const current=h.context.window.openRecordingForm('EXP-B','CASE-B'); next.resolve(recordOptions); await current;
late.resolve({...recordOptions,results_dir:'STALE'}); await stale;
assert.equal(h.get('record-evaluator').value,'demo-csv'); assert.match(h.get('record-destination').textContent,/EXP-B/);
assert.doesNotMatch(h.get('record-destination').textContent,/STALE/);
""", asset="recording.js")


def test_frontend_prepared_save_keeps_metadata_precision_files_and_exact_uncertain_retry():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick(); const source=prepared(); let saves=0,checks=0;
h.setRoute(async(path,payload) => {
 if(path==='/api/recording-options')return recordOptions;
 if(path==='/api/prepare-extraction-recording'){++checks;return {request_id:source.request_id,identity:source.identity};}
 if(path==='/api/record-run'){++saves; if(saves===1)throw Error('synthetic lost accepted response'); return {...job(payload),run_id:'RUN-EXPLICIT'};}
 return null;
});
assert.equal(await h.context.window.openRecordingForm('EXP-A','CASE-A',source),true);
assert.equal(h.calls.filter(call=>call.path==='/api/record-run').length,0);
for(const id of ['record-case','record-input','record-tool','record-version','record-modules','record-time','record-outcome','record-reason','record-settings','record-export','record-attachments','record-normalization'])assert.equal(h.get(id).disabled,true,id);
assert.equal(h.get('record-export').required,false); assert.equal(h.get('record-notes').disabled,false);
assert.equal(h.get('record-evaluator').value,'generic-csv');
const canonical=plain(source.recording.evaluator.options);
h.get('record-evaluator').value=''; await h.get('record-evaluator').fire('change');
h.get('record-evaluator').value='generic-csv'; await h.get('record-evaluator').fire('change');
assert.deepEqual(JSON.parse(h.get('record-options').value),canonical);
// Disabled source fields cannot change the source-bound payload even if altered programmatically.
h.get('record-tool').value='invented tool'; h.get('record-case').value='CASE-WRONG';
h.get('record-time').value='2000-01-01T00:00'; h.get('record-notes').value='reviewed note';
h.get('record-evaluator').value=''; await h.get('record-form').fire('submit');
assert.equal(checks,1); assert.equal(saves,1);
const other=prepared(); other.context.key='EXP-B'; other.context.experiment_id='EXP-B'; other.context.case=caseInfo('CASE-B'); other.recording.experiment_key='EXP-B'; other.recording.case_id='CASE-B';
assert.equal(await h.context.window.openRecordingForm('EXP-B','CASE-B',other),false);
h.get('record-notes').value='changed after uncertain response';
await h.get('record-form').fire('submit');
const sent=h.calls.filter(call=>call.path==='/api/record-run').map(call=>call.body);
assert.equal(sent.length,2);assert.deepEqual(sent[0],sent[1]);assert.equal(checks,1);
const payload=sent[1]; assert.equal(payload.case_id,'CASE-A');assert.equal(payload.experiment_key,'EXP-A');
assert.deepEqual(payload.observation.tool,source.recording.observation.tool);
assert.equal(payload.observation.performed_at,'2026-01-01T00:00:00.123456+00:00');
assert.equal(payload.observation.notes,'reviewed note');assert.deepEqual(payload.results,source.recording.results);
assert.deepEqual(payload.attachments,source.recording.attachments);assert.equal(payload.evaluator,null);assert.equal(payload.normalization,null);
assert.equal(h.navigated.length,0);
""", asset="recording.js")


@pytest.mark.parametrize("failure", ["changed", "rejected"])
def test_frontend_prepared_first_save_revalidates_identity_and_blocks_changed_or_rejected_source(failure):
    run_frontend("const failure=" + json.dumps(failure) + ";" + r"""
const h=harness(process.argv[1]); await tick(); const source=prepared();
h.setRoute(async(path,payload) => {
 if(path==='/api/recording-options')return recordOptions;
 if(path==='/api/prepare-extraction-recording'){
  if(failure==='rejected'){const error=Error('synthetic original payload changed');error.status=400;throw error;}
  return {request_id:source.request_id,identity:'different identity'};
 }
 if(path==='/api/record-run')throw Error('recording must not be called');
 return null;
});
await h.context.window.openRecordingForm('EXP-A','CASE-A',source); await h.get('record-form').fire('submit');
assert.equal(h.calls.filter(call=>call.path==='/api/prepare-extraction-recording').length,1);
assert.equal(h.calls.filter(call=>call.path==='/api/record-run').length,0);
assert.match(h.get('record-error').textContent,/changed/);
""", asset="recording.js")


def test_frontend_failed_worker_outcome_has_error_banner_without_automatic_navigation():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick();
h.setRoute(async(path,payload) => {
 if(path.startsWith('/api/extraction-options'))return options('EXP-A','CASE-A');
 if(path==='/api/run-sqlite-extraction')return {...job(payload),extraction_status:'failed',row_count:0,csv_available:false,errors:[{stage:'query',type:'DatabaseError',message:'Synthetic damaged input'}]};
 return null;
});
await h.context.window.openExtractionForm('EXP-A','CASE-A'); await h.get('extraction-form').fire('submit');
assert.match(h.get('extraction-status').className,/error/);
assert.ok(buttonNamed(h.get('extraction-result'),'Review and record'));
assert.equal(h.navigated.length,0);
""", asset="extraction.js")


def test_frontend_reopening_options_clears_prior_case_preview_while_loading():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick(); const late=deferred();
h.setRoute(async path => {
 if(path.startsWith('/api/extraction-options'))return path.includes('EXP-A')?options('EXP-A','CASE-A'):late.promise;
 return null;
});
await h.context.window.openExtractionForm('EXP-A','CASE-A');
assert.match(h.get('extraction-output').textContent,/EXP-A/); h.get('extraction-dialog').close();
const opening=h.context.window.openExtractionForm('EXP-B','CASE-B');
assert.doesNotMatch(h.get('extraction-output').textContent,/EXP-A/);
assert.doesNotMatch(h.get('extraction-method').textContent,/SQLite query/);
assert.equal(h.get('submit-extraction').disabled,true);
late.resolve(options('EXP-B','CASE-B')); await opening;
assert.match(h.get('extraction-output').textContent,/EXP-B/);
""", asset="extraction.js")


def test_frontend_wal_input_requires_choice_and_reopening_restores_legacy_and_prepared_values():
    run_frontend(r"""
const h=harness(process.argv[1]); await tick();
const walCase={...caseInfo('CASE-WAL'),
 artifact_file:'EXP-WAL/CASE-WAL/artifacts/mutated/history.sqlite',
 evidence_file:'EXP-WAL/CASE-WAL/evidence/evidence.zip',
 wal_task:{wal_file:'EXP-WAL/CASE-WAL/artifacts/mutated/history.sqlite-wal',evaluator:'sqlite-wal-urls-csv'}};
const walOptions={...recordOptions,evaluators:[...recordOptions.evaluators,
 {name:'sqlite-wal-urls-csv',version:'1.0.0',options_schema:{}}]};
h.context.state.data={experiment:{experiment_id:'EXP-WAL'},cases:[walCase]};
h.context.state.key='EXP-WAL';
h.setRoute(async path => path==='/api/recording-options'?walOptions:null);
assert.equal(await h.context.window.openRecordingForm('EXP-WAL','CASE-WAL'),true);
let input=h.get('record-input');
assert.equal(input.value,''); assert.equal(input.required,true);
assert.deepEqual(input.children.map(option=>[option.value,option.textContent]),[
 ['', 'Choose the input actually used'],
 ['artifact','Database and adjacent WAL artifact pair'],
 ['evidence','Evidence package']]);
assert.equal(h.get('record-input-path').textContent,'Choose what was actually used.');
assert.equal(h.get('record-evaluator').value,'sqlite-wal-urls-csv');
input.value='artifact'; await input.fire('change');
assert.match(h.get('record-input-path').textContent,/Database: EXP-WAL\/CASE-WAL\/artifacts\/mutated\/history\.sqlite/);
assert.match(h.get('record-input-path').textContent,/Adjacent WAL: EXP-WAL\/CASE-WAL\/artifacts\/mutated\/history\.sqlite-wal/);
input.value='evidence'; await input.fire('change');
assert.equal(h.get('record-input-path').textContent,'EXP-WAL/CASE-WAL/evidence/evidence.zip');
h.get('record-dialog').close();

// Reopening a legacy extraction case removes the WAL prompt, restores the
// artifact default, and chooses its established evaluator.
h.context.state.data={experiment:{experiment_id:'EXP-A'},cases:[caseInfo('CASE-A')],
 extraction_test:{evaluator:'sqlite-extraction-csv'}};
h.context.state.key='EXP-A';
assert.equal(await h.context.window.openRecordingForm('EXP-A','CASE-A'),true);
input=h.get('record-input');
assert.equal(input.required,false); assert.equal(input.value,'artifact');
assert.deepEqual(input.children.map(option=>[option.value,option.textContent]),[
 ['artifact','Artifact file (for example, the SQLite database)'],['evidence','Evidence package']]);
assert.equal(h.get('record-evaluator').value,'sqlite-extraction-csv');
h.get('record-dialog').close();

// A prepared observation keeps its recorded input and evaluator options when
// the same form is opened again after the WAL case.
const source=prepared();
assert.equal(await h.context.window.openRecordingForm('EXP-A','CASE-A',source),true);
input=h.get('record-input');
assert.equal(input.required,false); assert.equal(input.value,'artifact');
assert.equal(h.get('record-evaluator').value,'generic-csv');
assert.deepEqual(JSON.parse(h.get('record-options').value),{match_fields:['record_id']});
assert.equal(h.get('record-tool').value,'SQLite query');
assert.equal(h.get('record-version').value,'1');
assert.equal(h.get('record-settings').value,JSON.stringify({query:'fixed query',runtime:'actual runtime'},null,2));
assert.equal(h.get('record-notes').value,'original supervised note');
""", asset="recording.js")
