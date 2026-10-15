# Set up Member 4 on another computer

Clone the private repository using your own GitHub access, then run this command
from its root:

    .\tools\member4\setup_member4.cmd

Use Python 3.10 or newer with the standard venv and SQLite modules. The setup
creates this component's own environment without downloading Python packages.
Do not copy a teammate's virtual environment.

The Windows launcher searches the local Member 4 environment, py, python, and
python3. For a Python installation in another location, either invoke it directly
or set SYNTHDF_PYTHON to its executable path:

    & "C:\Path To Python\python.exe" tools/member4/bootstrap_member4.py

The launcher and Python script resolve project paths from their own directory.
They work from another current directory and with spaces in the checkout path.
No environment activation or PowerShell execution-policy change is required.

## Automatic checks

The default run validates or creates the local environment, runs 18 tests,
materializes the bundled two-record SQLite fixture, verifies its semantic
records, packages a baseline, checks its SHA-256 hashes, and rebuilds it in a
fresh directory. A repeated run retains the existing original case and creates
a new reproduction comparison. A broken environment is preserved under a unique
backup name before a replacement is created; this setup does not delete it.

The optional independent 7-Zip extraction test is skipped when 7-Zip is not
installed, and the report records the skip.

The fixture has no corruption. It checks packaging and reproduction from saved
artifact bytes. Realistic mutations, Autopsy acceptance, full regeneration from
seeds, and integration with the shared framework are separate milestones.

## Options

Run these commands from the repository root:

    .\tools\member4\setup_member4.cmd --setup-only
    .\tools\member4\setup_member4.cmd --skip-demo
    .\tools\member4\setup_member4.cmd --skip-tests
    .\tools\member4\setup_member4.cmd --help

The input-dir option accepts an older standalone Member 2 clean.db and
ground_truth.json pair with the chrome-history profile:

    .\tools\member4\setup_member4.cmd --input-dir "C:\Path To Baseline"

Relative input-dir and repo paths are resolved from tools/member4, rather than
from the shell's current directory. The shared framework's case/truth schema
is different; do not pass those documents through this legacy baseline option.

## Reports

Latest report:

    tools/member4/work/member4_setup/latest.json

Each run also keeps a directory named with a UTC timestamp and unique suffix.
It contains report.json, tests.log, demo.log, demo_summary.json, demo inputs, and
the reproduced case. Skipped steps do not create their logs. Failed steps
produce a nonzero exit code, identify the failing stage, and retain available
logs. Each demo retains a 16 MiB reproduced image.

The original baseline is under tools/member4/cases. Source-control exclusions
cover the environment, backups, generated work, and generated cases.
