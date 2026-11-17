"""Load prepared study images with Autopsy's supported sequential command line.

Autopsy must be fully closed. This uses no ingest modules, changes no native
database directly, and verifies native data-source identities after each launch.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from synthdfbench.storage import sha256, write_json
from synthdfbench.validation import validate_case


def now():
    return datetime.now(timezone.utc).isoformat()


def assert_closed():
    if os.name != "nt":
        raise RuntimeError("this loader targets the installed Windows Autopsy CLI")
    query = r"Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'autopsy64.exe' -or (($_.Name -eq 'java.exe' -or $_.Name -eq 'javaw.exe') -and $_.ExecutablePath -like 'C:\Program Files\Autopsy-*') } | Select-Object ProcessId,Name | ConvertTo-Json -Compress"
    check = subprocess.run(["powershell.exe", "-NoProfile", "-Command", query], capture_output=True, check=True, timeout=20)
    if check.stdout.strip():
        raise RuntimeError("Autopsy is running; close its UI/CLI normally before loading images")


def native_inventory(case_dir: Path):
    database = case_dir / "autopsy.db"
    wal = case_dir / "autopsy.db-wal"
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError("native case has an uncheckpointed WAL; close Autopsy normally before inventory")
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT i.obj_id,i.display_name,i.size,n.name AS image_path FROM tsk_image_info i JOIN tsk_image_names n ON n.obj_id=i.obj_id WHERE n.sequence=0 ORDER BY i.obj_id").fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["files"] = [dict(file) for file in connection.execute(
                "SELECT obj_id,name,parent_path,size,mime_type FROM tsk_files WHERE data_source_obj_id=? AND name IN ('history.sqlite','history.sqlite-wal') ORDER BY name,obj_id", (row["obj_id"],))]
            result.append(item)
        return result
    finally:
        connection.close()


def json_stream(data: str):
    decoder = json.JSONDecoder()
    objects = []
    while data.strip():
        data = data.lstrip()
        item, end = decoder.raw_decode(data)
        objects.append(item)
        data = data[end:]
    return objects


def command_proof(case_dir: Path, object_id: int):
    proofs = []
    for path in sorted((case_dir / "Command Output").glob("*.json")):
        try:
            entries = json_stream(path.read_text(encoding="utf-8-sig"))
        except (ValueError, UnicodeError):
            continue
        if any(str(item.get("@dataSourceObjectId")) == str(object_id) for item in entries):
            proofs.append(path)
    return proofs


def canonical(path: str | Path):
    return os.path.normcase(str(Path(path).resolve()))


def find_source(inventory, aliases):
    matches = [item for item in inventory if canonical(item["image_path"]) in {canonical(p) for p in aliases}]
    if len(matches) > 1:
        raise ValueError("the native case has duplicate data sources for one study input")
    return matches[0] if matches else None


def verify_mapping(item, entry, alias, manifest):
    backing = Path(item["image_path"])
    if sha256(backing) != entry["image_sha256"] or sha256(alias) != entry["image_sha256"]:
        raise ValueError("native backing image or named copy differs from the prepared image")
    expected = {Path(name).name: (Path(entry["case_directory"]) / name).stat().st_size for name in manifest.mutated.files}
    actual = {file["name"]: file["size"] for file in item["files"]}
    if len(actual) != len(item["files"]) or actual != expected:
        raise ValueError("native filesystem inventory does not match the prepared SQLite artifact bundle")


def create_cli_case(root: Path, gui_case: Path, executable: Path, timeout: float):
    """Use official creation because CLI lookup rejects GUI folder naming."""
    assert_closed()
    output = root / "results/member5-study-20261118/autopsy-load/create-cli-case"
    record = output / "created-case.json"
    if record.exists():
        return Path(json.loads(record.read_bytes())["native_case"])
    output.mkdir(parents=True, exist_ok=False)
    before = set(gui_case.parent.glob(gui_case.name + "_*"))
    command = [str(executable), "--nosplash", "--createCase", "--caseName", gui_case.name,
               "--caseBaseDir", str(gui_case.parent)]
    write_json(output / "request.json", {"started_at": now(), "command": command,
               "preserved_original_gui_case": str(gui_case)})
    result = subprocess.run(command, cwd=executable.parent, capture_output=True, timeout=timeout,
                            creationflags=subprocess.CREATE_NO_WINDOW, check=False)
    (output / "stdout.txt").write_bytes(result.stdout)
    (output / "stderr.txt").write_bytes(result.stderr)
    write_json(output / "result.json", {"ended_at": now(), "exit_code": result.returncode})
    assert_closed()
    added = set(gui_case.parent.glob(gui_case.name + "_*")) - before
    if result.returncode or len(added) != 1:
        raise RuntimeError("official CLI case creation failed; inspect preserved creation logs")
    case = added.pop().resolve()
    if not (case / "autopsy.db").is_file() or not (case / (gui_case.name + ".aut")).is_file():
        raise RuntimeError("created native case is incomplete")
    write_json(record, {"native_case": str(case), "created_at": now(),
                       "preserved_original_gui_case": str(gui_case)})
    print(f"Created official CLI study case: {case}", flush=True)
    return case


def load(root: Path, case_dir: Path, executable: Path, *, resume: bool, timeout: float):
    assert_closed()
    preparation = root / "results/member5-study-20261118/preparation.json"
    entries = json.loads(preparation.read_bytes())["cases"]
    logs_root = root / "results/member5-study-20261118/autopsy-load"
    logs_root.mkdir(parents=True, exist_ok=True)
    initial = logs_root / "initial-case-snapshot"
    if not initial.exists():
        initial.mkdir()
        for source in [case_dir / "autopsy.db", *case_dir.glob("*.aut")]:
            shutil.copyfile(source, initial / source.name)
        write_json(initial / "snapshot.json", {"created_at": now(), "case_directory": str(case_dir),
                   "files": {path.name: sha256(path) for path in initial.iterdir() if path.is_file()}})
    mappings = []
    for index, entry in enumerate(entries, 1):
        assert_closed()
        case = Path(entry["case_directory"])
        manifest = validate_case(case)
        source = Path(entry["image"])
        if sha256(case / "manifest.json") != entry["manifest_sha256"] or sha256(source) != entry["image_sha256"]:
            raise ValueError("prepared evidence changed before native loading")
        alias = root / "results" / entry["experiment_id"] / "autopsy/inputs" / (entry["case_id"] + ".dd")
        alias.parent.mkdir(parents=True, exist_ok=True)
        if not alias.exists():
            with source.open("rb") as reader, alias.open("xb") as writer:
                shutil.copyfileobj(reader, writer)
        if sha256(alias) != entry["image_sha256"]:
            raise ValueError("existing named input copy differs; it will not be replaced")
        before = native_inventory(case_dir)
        item = find_source(before, (alias, source))
        if item is not None and not resume:
            raise ValueError("study source already loaded; use --resume for verified reuse")
        command = None
        if item is None:
            attempt_number = 1
            attempt = logs_root / f"{index:03d}-{entry['case_id']}-attempt-{attempt_number:02d}"
            while attempt.exists():
                attempt_number += 1
                attempt = logs_root / f"{index:03d}-{entry['case_id']}-attempt-{attempt_number:02d}"
            attempt.mkdir()
            metadata = list(case_dir.glob("*.aut"))
            if len(metadata) != 1:
                raise ValueError("native case must have one unambiguous .aut metadata file")
            command = [str(executable), "--nosplash", "--caseName", metadata[0].stem,
                       "--caseBaseDir", str(case_dir.parent), "--addDataSource",
                       "--dataSourcePath", str(alias), "--listAllDataSources"]
            write_json(attempt / "request.json", {"started_at": now(), "command": command,
                       "timeout_seconds": timeout, "image_sha256": entry["image_sha256"],
                       "before": before, "scope": "Supported Autopsy CLI image addition; --runIngest deliberately absent."})
            clock = time.perf_counter()
            try:
                result = subprocess.run(command, cwd=executable.parent, capture_output=True,
                    timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            except subprocess.TimeoutExpired as exc:
                (attempt / "stdout.txt").write_bytes(exc.stdout or b"")
                (attempt / "stderr.txt").write_bytes(exc.stderr or b"")
                write_json(attempt / "result.json", {"ended_at": now(), "timed_out": True,
                           "duration_seconds": time.perf_counter()-clock})
                raise RuntimeError("Autopsy CLI timed out; inspect preserved logs and process state before resuming") from exc
            (attempt / "stdout.txt").write_bytes(result.stdout)
            (attempt / "stderr.txt").write_bytes(result.stderr)
            # A Windows launcher may return just before its child finishes exiting.
            deadline = time.monotonic() + 30
            while True:
                try:
                    assert_closed()
                    break
                except RuntimeError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Autopsy did not exit after its CLI call; stop before another invocation")
                    time.sleep(1)
            after = native_inventory(case_dir)
            write_json(attempt / "result.json", {"ended_at": now(), "timed_out": False,
                       "exit_code": result.returncode, "duration_seconds": time.perf_counter()-clock,
                       "after": after, "native_database_sha256": sha256(case_dir / "autopsy.db")})
            if result.returncode:
                raise RuntimeError(f"Autopsy CLI returned {result.returncode}; inspect {attempt}")
            item = find_source(after, (alias,))
            if item is None or len(after) != len(before)+1 or {x["obj_id"] for x in after}-{x["obj_id"] for x in before} != {item["obj_id"]}:
                raise RuntimeError("CLI did not add exactly the intended single native data source")
            proofs = command_proof(case_dir, item["obj_id"])
            if not proofs:
                raise RuntimeError("native Command Output did not confirm the new object ID")
            output = attempt / "native-command-output"
            output.mkdir()
            for proof in proofs:
                shutil.copyfile(proof, output / proof.name)
        else:
            proofs = command_proof(case_dir, item["obj_id"])
        verify_mapping(item, entry, alias, manifest)
        validate_case(case)
        mapping = {**entry, "named_input": str(alias), "native_case": str(case_dir),
                   "native_image_object_id": item["obj_id"], "native_display_name": item["display_name"],
                   "native_backing_path": item["image_path"], "native_files": item["files"],
                   "command_output": [{"path": str(path), "sha256": sha256(path)} for path in proofs]}
        mappings.append(mapping)
        mapping_dir = root / "results" / entry["experiment_id"] / "autopsy"
        mapping_path = mapping_dir / (entry["case_id"] + "-native-mapping.json")
        if mapping_path.exists():
            saved_mapping = json.loads(mapping_path.read_bytes())
            # Later listAllDataSources files also mention earlier objects. Keep
            # their original proof set when reusing an otherwise identical map.
            comparison = {key: value for key, value in mapping.items() if key != "command_output"}
            saved_comparison = {key: value for key, value in saved_mapping.items() if key != "command_output"}
            if saved_comparison != comparison:
                raise ValueError("saved native mapping disagrees; preserve it for review")
            for proof in saved_mapping["command_output"]:
                if sha256(Path(proof["path"])) != proof["sha256"]:
                    raise ValueError("saved native Command Output proof changed")
            mapping = saved_mapping
            mappings[-1] = mapping
        else:
            write_json(mapping_path, mapping)
        print(f"Loaded {index}/18 {entry['case_id']} -> native data source {item['obj_id']}", flush=True)
    destination = logs_root / "native-mapping.json"
    summary = {"prepared_sha256": sha256(preparation), "native_case": str(case_dir),
               "autopsy_executable": str(executable), "autopsy_executable_sha256": sha256(executable),
               "scope": "Native image additions and filesystem inventory; no SQLite-viewer export or recovery score yet.",
               "cases": mappings}
    if destination.exists():
        if json.loads(destination.read_bytes()) != summary:
            raise ValueError("saved complete native mapping disagrees")
    else:
        write_json(destination, summary)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--case-dir", type=Path, required=True)
    parser.add_argument("--autopsy", type=Path, default=Path(r"C:\Program Files\Autopsy-4.23.1\bin\autopsy64.exe"))
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--create-cli-case", action="store_true", help="preserve the GUI-created case and create a supported timestamp-folder case beside it")
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()
    root, case, executable = args.root.resolve(), args.case_dir.resolve(), args.autopsy.resolve()
    if args.create_cli_case:
        case = create_cli_case(root, case, executable, args.timeout)
    print(load(root, case, executable, resume=args.resume, timeout=args.timeout))


if __name__ == "__main__":
    main()
