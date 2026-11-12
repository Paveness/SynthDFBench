"""Verify a FAT16 case with an independently installed Sleuth Kit.

The output preserves external-tool logs and extracted bytes. This checks disk
image packaging only; it does not measure recovery of SQLite rows.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.storage import sha256
from synthdfbench.validation import validate_case


def verify(case_dir: Path, tool_dir: Path, output_dir: Path) -> Path:
    case_dir = case_dir.resolve()
    tool_dir = tool_dir.resolve()
    output_dir = output_dir.resolve()
    if output_dir.is_relative_to(case_dir) or case_dir.is_relative_to(output_dir):
        raise ValueError("verification output must not overlap the input case")
    manifest = validate_case(case_dir)
    if manifest.evidence.format != "raw-fat16":
        raise ValueError("select a case generated with the fat16-image builder")
    tools = {}
    for name in ("mmls", "fsstat", "fls", "icat"):
        executable = tool_dir / (name + (".exe" if sys.platform == "win32" else ""))
        if not executable.is_file():
            raise ValueError(f"missing Sleuth Kit executable: {executable}")
        tools[name] = executable
    output_dir.mkdir(parents=True, exist_ok=False)
    extracted = output_dir / "extracted"
    extracted.mkdir()
    commands = []

    def run(name, arguments, *, binary_output=None):
        command = [str(tools[name]), *map(str, arguments)]
        if binary_output is None:
            result = subprocess.run(command, capture_output=True, check=False, timeout=60)
            stdout_path = output_dir / f"{name}.stdout.txt"
            stdout_path.write_bytes(result.stdout)
        else:
            with binary_output.open("xb") as stream:
                result = subprocess.run(command, stdout=stream, stderr=subprocess.PIPE,
                                        check=False, timeout=60)
            stdout_path = binary_output
        stderr_path = output_dir / f"{len(commands):02d}-{name}.stderr.txt"
        stderr_path.write_bytes(result.stderr)
        commands.append({"command": command, "exit_code": result.returncode,
                         "stdout": str(stdout_path.relative_to(output_dir)),
                         "stderr": stderr_path.name})
        if result.returncode != 0:
            raise RuntimeError(f"{name} failed; inspect {stderr_path}")
        return result.stdout if binary_output is None else None

    image = case_dir / manifest.evidence.primary
    run("mmls", [image])
    run("fsstat", ["-o", "2048", image])
    listing = run("fls", ["-o", "2048", "-F", "-u", "-p", image]).decode("utf-8")
    inodes = {}
    for line in listing.splitlines():
        match = re.fullmatch(r"r/r (\d+):\t(.+)", line)
        if match and not match[2].endswith(" (Volume Label Entry)"):
            if match[2] in inodes:
                raise ValueError("Sleuth Kit returned duplicate artifact names")
            inodes[match[2]] = match[1]
    expected = {path.removeprefix("artifacts/mutated/"): path for path in manifest.mutated.files}
    if set(inodes) != set(expected):
        raise ValueError(f"filesystem filenames differ: expected {sorted(expected)}, observed {sorted(inodes)}")
    files = []
    for name, relative in sorted(expected.items()):
        if "/" in name:
            raise ValueError("this verification supports flat FAT16 bundles only")
        destination = extracted / name
        run("icat", ["-o", "2048", image, inodes[name]], binary_output=destination)
        actual = sha256(destination)
        wanted = sha256(case_dir / relative)
        if actual != wanted:
            raise ValueError(f"extracted file differs from mutated source: {name}")
        files.append({"name": name, "inode": inodes[name], "size_bytes": destination.stat().st_size,
                      "source_sha256": wanted, "extracted_sha256": actual, "matches": True})
    validate_case(case_dir)  # External reads must leave the source case intact.
    report = {
        "status": "passed", "scope": "FAT16 packaging and exact file extraction; no SQLite recovery claim",
        "case_id": manifest.case_id, "case_dir": str(case_dir),
        "image": str(image), "image_sha256": sha256(image),
        "manifest_sha256": sha256(case_dir / "manifest.json"), "partition_start_sector": 2048,
        "sector_size_bytes": 512,
        "tools": {name: {"path": str(path), "sha256": sha256(path),
                         "version": subprocess.check_output([str(path), "-V"], stderr=subprocess.STDOUT,
                                                            timeout=15).decode("utf-8").strip()}
                  for name, path in tools.items()},
        "files": files, "commands": commands,
    }
    report_path = output_dir / "verification.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_dir", type=Path)
    parser.add_argument("--tool-dir", type=Path, required=True, help="directory containing Sleuth Kit executables")
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory for preserved verification results")
    arguments = parser.parse_args()
    try:
        print(verify(arguments.case_dir, arguments.tool_dir, arguments.output_dir))
    except (OSError, ValueError, RuntimeError, SynthDFBenchError, subprocess.SubprocessError) as error:
        print(f"verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
