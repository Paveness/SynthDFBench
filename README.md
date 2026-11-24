# SynthDFBench

SynthDFBench is a Python toolkit for generating synthetic SQLite evidence,
applying controlled damage, and evaluating forensic-tool exports against
independently recorded ground truth. It provides a command-line interface and a
local browser dashboard.

**[User manual](docs/user-manual.md)** · **[Installable wheel](release/README.md)** · **[Evaluation results](docs/member5-results-20261118/README.md)**

## What it does

- Generate seeded Chrome history, visits and downloads, Android SMS, and
  SQLite database/WAL fixtures.
- Create matched controls and damaged variants using page overwrite, database
  truncation, and WAL mutations. Run the same recipe across multiple seeds.
- Package evidence as ZIP or a raw FAT16 disk image. Verify saved SHA-256
  checksums and reproduce compatible cases from their recorded recipes.
- Record tool outcomes, score supported CSV exports, and produce experiment
  and robustness reports. Build a local SQLite catalog of verified records.

## Install

The instructions below use PowerShell on Windows x64. You need Git and an
existing Python installation to get started. Use a short, writable path outside
a synced folder. The setup installs the project's tested CPython 3.12.14 build
with the SQLite capabilities used for positive page overwrite and the full WAL
workflows. Internet access is needed for the initial dependency download.

~~~powershell
Set-Location -LiteralPath $env:USERPROFILE
git clone https://github.com/Paveness/SynthDFBench.git sdf
Set-Location sdf
python -m venv .runtime\bootstrap
& .\.runtime\bootstrap\Scripts\python.exe -m pip install uv==0.13.7
$pythonDir = Join-Path $PWD '.runtime\python'
$cacheDir = Join-Path $PWD '.runtime\uv-cache'
& .\.runtime\bootstrap\Scripts\uv.exe python install 3.12.14 --no-bin --no-registry --install-dir $pythonDir --cache-dir $cacheDir --no-config
$base = Join-Path $pythonDir 'cpython-3.12.14-windows-x86_64-none\python.exe'
& $base -m venv .venv

$py = '.\.venv\Scripts\python.exe'
$wheel = (Resolve-Path -LiteralPath '.\release\synthdfbench-0.1.0-py3-none-any.whl' -ErrorAction Stop).Path
$expected = ((Get-Content -LiteralPath '.\release\SHA256SUMS' -Raw -ErrorAction Stop).Trim() -split '\s+')[0]
if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256 -ErrorAction Stop).Hash -ne $expected) {
    throw 'Release wheel checksum mismatch.'
}
& $py -m pip install -c .\constraints.txt ($wheel + '[dev,member3,analysis]')
& $py -m pip check
& $py -m synthdfbench doctor --require-dbstat
~~~

Continue when the environment check reports `ready: true`. Keep the checkout
for configuration examples, scripts, and documentation. The [user manual](docs/user-manual.md#install-on-windows)
also covers installation from source. On Linux or macOS, use a local Python
3.11+ environment and check the SQLite capabilities required by your workflow.
Autopsy and standalone Sleuth Kit are installed separately for exercises that
use those tools.

## Quick start

From the checkout root, generate a synthetic 10-row case, export its records
with Python, and score the export. Use a fresh case ID and CSV filename for
each run.

~~~powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m synthdfbench generate --config examples/demo.toml --case-id CASE-QUICKSTART-001
& $py -m synthdfbench validate cases/CASE-QUICKSTART-001
& $py examples/export_demo_results.py cases/CASE-QUICKSTART-001 --output quickstart-001.csv
& $py -m synthdfbench evaluate cases/CASE-QUICKSTART-001 --results quickstart-001.csv
~~~

The evaluation JSON should show **10 true positives, zero false positives,
zero false negatives, and F1 = 1.00**.

Start the dashboard with the following command. Open the local URL printed in
PowerShell and leave that window open while using the dashboard.

~~~powershell
& $py -m synthdfbench dashboard --no-browser
~~~

For a full external-tool exercise, follow the [first Autopsy examination](docs/user-manual.md#first-examination-in-autopsy).
The [FAT16 guide](docs/fat16-image.md) covers building and independently
verifying a disk image.

## Evaluation

The recorded study used 18 FAT16 images across two seeds and three damage
conditions. Autopsy's SQLite viewer and a Sleuth Kit plus Python/SQLite
workflow recorded 36 outcomes, including 28 scored attempts and eight failures
without a numeric score. The study measures active-row extraction and field
fidelity. The scored WAL task measures the state represented by retained
commits. [Results and limitations](docs/member5-outcomes.md)

## Documentation and checks

| For | Read |
| --- | --- |
| Generate matched experiments across seeds | [Batch generation](docs/batch.md) |
| Index experiments, cases, runs, and reports | [SQLite catalog](docs/catalog.md) |
| Restore saved study evidence and validate it | [Study restoration](docs/user-manual.md#restore-the-completed-study) |
| Inspect design and case contracts | [Architecture](docs/architecture.md) |

Run the local test suite with `.\.venv\Scripts\python.exe -m pytest tests -q`.
The [CI workflow](.github/workflows/tests.yml) checks Windows and Linux across
Python 3.11–3.13.
