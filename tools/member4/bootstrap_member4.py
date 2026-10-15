"""Create a local Member 4 environment, test it, and verify a demo case."""
from __future__ import annotations

import sys

if sys.version_info < (3, 10):
    print("ERROR: Member 4 setup requires Python 3.10 or newer.", file=sys.stderr)
    raise SystemExit(1)

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import uuid
import venv

PROJECT_ROOT = Path(__file__).resolve().parent
ENVIRONMENT_NAME = ".venv-member4"


def python_environment() -> dict[str, str]:
    """Use the local environment without inherited Python import overrides."""
    environment = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH"):
        environment.pop(name, None)
    environment.update(PYTHONNOUSERSITE="1", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    return environment


def project_path(value: str) -> Path:
    path = Path(value).expanduser()
    return (path if path.is_absolute() else PROJECT_ROOT / path).resolve()


def environment_python(directory: Path) -> Path:
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def probe_environment(directory: Path) -> dict | None:
    executable = environment_python(directory)
    if not executable.is_file():
        return None
    code = (
        "import json,sys,sqlite3,venv; "
        "print(json.dumps({'version':list(sys.version_info[:3]),"
        "'prefix':sys.prefix,'base_prefix':sys.base_prefix,"
        "'executable':sys.executable,'sqlite_version':sqlite3.sqlite_version}))"
    )
    try:
        result = subprocess.run([str(executable), "-I", "-c", code],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=20, env=python_environment())
        if result.returncode != 0:
            return None
        details = json.loads(result.stdout)
        if (tuple(details["version"]) < (3, 10)
                or Path(details["prefix"]).resolve() != directory.resolve()
                or details["prefix"] == details["base_prefix"]):
            return None
        return details
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return None


def _assert_environment_child(path: Path) -> None:
    """Check both lexical and resolved paths before creating or moving a venv."""
    if path.parent != PROJECT_ROOT or path.resolve().parent != PROJECT_ROOT:
        raise ValueError("Environment path must be a direct child of the project")
    is_junction = getattr(path, "is_junction", lambda: False)
    if path.is_symlink() or is_junction():
        raise ValueError("Refusing to change an environment through a filesystem link")


def ensure_environment() -> dict:
    directory = PROJECT_ROOT / ENVIRONMENT_NAME
    _assert_environment_child(directory)
    details = probe_environment(directory)
    if details is not None:
        return {**details, "status": "reused", "path": str(directory), "backup": None}
    backup = None
    if directory.exists():
        if not directory.is_dir():
            raise ValueError(f"The environment path is not a directory: {directory}")
        suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = PROJECT_ROOT / (ENVIRONMENT_NAME + ".backup-" + suffix + "-" + uuid.uuid4().hex[:8])
        _assert_environment_child(backup)
        if backup.exists():
            raise FileExistsError(f"Environment backup already exists: {backup}")
        # Both absolute paths were checked above. Preserve copied/broken
        # environments rather than recursively deleting anyone's files.
        directory.rename(backup)
        print(f"Preserved the unusable environment: {backup}", flush=True)
    venv.EnvBuilder(with_pip=False).create(directory)
    details = probe_environment(directory)
    if details is None:
        raise RuntimeError(f"Could not create a working virtual environment at {directory}")
    return {**details, "status": "rebuilt" if backup else "created",
            "path": str(directory), "backup": str(backup) if backup else None}


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def run_command(command: list[str], log: Path) -> None:
    print("Running: " + subprocess.list2cmdline(command), flush=True)
    with log.open("w", encoding="utf-8") as output:
        with subprocess.Popen(command, cwd=PROJECT_ROOT, env=python_environment(),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace") as process:
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end="", flush=True)
                output.write(line)
            result = process.wait()
    if result:
        raise RuntimeError(f"Command failed with exit code {result}; see {log}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-only", action="store_true",
                        help="Prepare the local environment without tests or the demo")
    parser.add_argument("--skip-tests", action="store_true", help="Omit automated tests")
    parser.add_argument("--skip-demo", action="store_true", help="Omit the baseline image demo")
    parser.add_argument("--input-dir",
                        help="Use an existing clean.db and ground_truth.json instead of the bundled fixture")
    parser.add_argument("--repo", default="cases",
                        help="Case repository (relative paths are resolved from the project)")
    args = parser.parse_args(argv)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    setup_root = PROJECT_ROOT / "work" / "member4_setup"
    run_dir = setup_root / run_id
    report = {"status": "running", "run_id": run_id, "project": str(PROJECT_ROOT),
              "started_utc": datetime.now(timezone.utc).isoformat(), "steps": {}}
    report_path = run_dir / "report.json"
    step = "environment"
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
        write_json(report_path, report)
        print(f"Member 4 setup: {PROJECT_ROOT}", flush=True)
        print(f"Run report: {report_path}", flush=True)
        details = ensure_environment()
        report["environment"] = details
        report["steps"]["environment"] = "passed"
        print(f"Environment {details['status']}: {details['path']}", flush=True)
        python = str(environment_python(PROJECT_ROOT / ENVIRONMENT_NAME))
        write_json(report_path, report)

        step = "tests"
        if args.setup_only or args.skip_tests:
            report["steps"]["tests"] = "skipped"
        else:
            command = [python, "-m", "unittest", "test_scripts.test_member4",
                       "test_scripts.test_member4_setup", "-v"]
            log = run_dir / "tests.log"
            run_command(command, log)
            text = log.read_text(encoding="utf-8")
            count = re.search(r"Ran (\d+) tests?", text)
            skipped = re.search(r"OK \(skipped=(\d+)\)", text)
            report["tests"] = {"log": str(log), "count": int(count[1]) if count else None,
                               "skipped": int(skipped[1]) if skipped else 0}
            report["steps"]["tests"] = "passed"
        write_json(report_path, report)

        step = "demo"
        if args.setup_only or args.skip_demo:
            report["steps"]["demo"] = "skipped"
        else:
            command = [python, "-m", "examples.member4_setup_demo",
                       "--run-dir", str(run_dir), "--repo", str(project_path(args.repo))]
            if args.input_dir:
                command += ["--input-dir", str(project_path(args.input_dir))]
            run_command(command, run_dir / "demo.log")
            report["demo"] = json.loads((run_dir / "demo_summary.json").read_text(encoding="utf-8"))
            report["steps"]["demo"] = "passed"
        report["status"] = "success"
        print("\nMember 4 setup completed successfully.", flush=True)
        print("CLI: " + subprocess.list2cmdline([python, "-m", "member4", "--help"]), flush=True)
        return_code = 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report["status"] = "failed"
        report["steps"][step] = "failed"
        report["error"] = str(error)
        print(f"\nERROR during {step}: {error}", file=sys.stderr, flush=True)
        return_code = 1
    finally:
        report["finished_utc"] = datetime.now(timezone.utc).isoformat()
        if run_dir.is_dir():
            write_json(report_path, report)
            write_json(setup_root / "latest.json", report)
            print(f"Saved report: {report_path}", flush=True)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
