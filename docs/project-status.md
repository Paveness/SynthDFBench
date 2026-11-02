# Working copy, setup and project checklist

Completion pass: **3 November 2026, Singapore time**. The existing checkout was
fast-forwarded from `4c05054` to upstream `ed6dda9c19d9244618e63dbd2556d47c97851df2`
(`feat: support case selection in experiment reports`, 2 November 2026).
Implementation is on local branch `codex/complete-working-mvp`.

Project folder on this machine:
`C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench`.
The unrelated `DF` chat workspace was left intact. The supplied ICT3215 proposal
was used as a requirements reference; it was not changed.

## What is ready

| Proposal capability | Working implementation and limits |
| --- | --- |
| Seeded SQLite generation | Demo, known-row extraction, Chrome-style URL history, and offline database/WAL pairs. Synthetic profiles, not complete browser installations. |
| Artifact-aware corruption | Whole-tail loss, partial-page overwrite, demo field changes, WAL transaction-tail loss, incomplete final frame, and WAL payload overwrite with explicit checksum policy. Physical severity and rounding are recorded. |
| Independent ground truth | Semantic records captured before damage; WAL truth includes final committed updates, not the earlier checkpointed baseline. |
| Forensic image output | Deterministic MBR/FAT16 `.dd` image, or deterministic ZIP transport. FAT16 preserves exact flat filenames and sidecars; nested directories are rejected. |
| Reproducible case package | Separate clean/mutated artifacts, recipe, stage seeds, versions, SHA-256 inventories and exact mutation ranges. Validators detect changes; files remain writable by their owner. |
| Case and batch management | Matching control/severity experiments; new atomic multi-seed `batch` command and hash-verified `reproduce` command. |
| Tool observations | Manual recording and GUI imports; bounded real SQLite active-row query runner with isolated copies and execution diagnostics. |
| Scoring and profiles | Normalized CSV adapters, TP/FP/FN/precision/recall/F1, experiment reports and multi-seed robustness summaries. Failures remain separate from accuracy scores. |
| Local interface | CLI and local browser dashboard, including experiment creation, extraction, recording and reports. |
| Testable delivery | Environment diagnostics, Windows setup/launch scripts, automated workflow smoke test, independent filesystem extraction check. |

The main additions in this completion pass are the raw image builder, four WAL
bridges, multi-seed batches, verified regeneration, setup diagnostics and executable
smoke/TSK verification workflows. Four contributed utility sources that were
already present locally but untracked are now included with their exact recorded
provenance hashes. Imported mutation algorithms were preserved.

## What to install

| Item | Requirement | This machine |
| --- | --- | --- |
| Git and repository access | Required to clone/pull this private repository. | Git 2.52.0 available; latest main pulled. |
| Python 3.11+ with pip/venv | Required for the framework. | Python 3.12.0 available in `.venv`. |
| Pydantic, Faker and pytest | Install the constrained `dev,member3` extras. | Installed in both local environments. |
| DBSTAT-capable Python SQLite build | Required for positive page-overwrite and WAL-payload mutations and the complete contributed suite. `sqlite3.deserialize` is also needed for WAL page targeting. | `.venv-dbstat` prepared with Python 3.12.14 / SQLite 3.53.1. |
| The Sleuth Kit | Useful external disk-image verification tools. | Portable 4.15.0 under `.tools/sleuthkit-4.15.0-win32/bin`. |
| Autopsy for Windows | Install for the GUI examination/export experiment in the proposal. | No Autopsy examination was performed in this completion pass. |

Docker, a database server, paid forensic software and Node.js are not runtime
requirements. Experiment records persist as validated JSON files. A relational
experiment index, remote REST service and container deployment remain extensions.

Download Autopsy from its [official download page](https://www.autopsy.com/download/).
Sleuth Kit was obtained from its [official 4.15.0 release](https://github.com/sleuthkit/sleuthkit/releases/tag/sleuthkit-4.15.0).
The Windows archive was checked against the release API SHA-256:
`c2ebab8105b893d97bd8ce35b88e01985e2a106efc97f03adf95840a631b20ce`.

DBSTAT is a SQLite compile-time capability, not a Python package that `pip install`
can add to an existing `sqlite3` module. See the [SQLite DBSTAT documentation](https://www.sqlite.org/dbstat.html).
The full environment on this machine uses the base interpreter at:

```text
C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1026-487-0_26.1026.487.0_x64__3k8sg7r9htsxt\dependencies\python\python.exe
```

That is a local runtime dependency, not a portable environment. If the runtime is
moved or removed, recreate `.venv-dbstat` using an available compatible Python
whose `doctor --require-dbstat` check passes. Do not copy virtual environments
between computers or replace the system SQLite DLL.

## Start and test the prepared copy

Run PowerShell from the project folder:

```powershell
.\.venv-dbstat\Scripts\python.exe -m synthdfbench doctor --require-dbstat
powershell -ExecutionPolicy Bypass -File scripts/dashboard.ps1
```

The dashboard prints a local address containing a session token. Keep that
terminal open, and stop it with Ctrl+C. Saved WAL experiments are already under
`experiments/EXP-WAL-COMPLETION-001`, `EXP-WAL-PARTIAL-COMPLETION-001` and
`EXP-WAL-PAYLOAD-COMPLETION-001`; they have generation records, not tool scores.

To inspect the completed demonstration with recorded query outcomes and reports:

```powershell
.\.venv-dbstat\Scripts\python.exe -m synthdfbench dashboard --project-dir smoke/working-demo-20261103
```

To repeat all software checks:

```powershell
.\.venv-dbstat\Scripts\python.exe -m pytest tests src/synthdfbench/contrib/member3/test_scripts -q
.\.venv-dbstat\Scripts\python.exe scripts/smoke.py --image-builder fat16-image
```

The smoke command creates a fresh timestamped folder under `smoke/`. The script
rejects an existing destination. See [the smoke guide](smoke-test.md) for options.

For a new machine, after cloning, use:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1 -Test
```

For a full-capability interpreter, supply its actual path:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1 -PythonExe 'C:\path\to\python.exe' -Environment .venv-dbstat -RequireDbstat -Test
```

## Generate, repeat and verify evidence

```powershell
.\.venv-dbstat\Scripts\python.exe -m synthdfbench batch --config examples/chrome-fat16.toml --seeds 12345 67890 --severities 0.25 0.5
.\.venv-dbstat\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-wal.toml --image-builder fat16-image --severities 0.25 0.5
.\.venv-dbstat\Scripts\python.exe -m synthdfbench reproduce experiments/EXP-WAL-COMPLETION-001/cases/CASE-WAL-COMPLETION-001-M002
```

Batch output has a `batch.json` index and one `EXP-*` directory per seed. Point
the dashboard's `--experiments-dir` directly at that `BATCH-*` directory to see
its experiments. `report-robustness` accepts those experiment paths normally.

Regeneration checks actual clean, mutated and image bytes plus semantic truth.
IDs, timestamps and logs differ. A different Python/SQLite build can generate
different database bytes: an attempted cross-runtime reproduction correctly
failed without publication during verification. Repeating with the original
runtime succeeded. WAL evidence also reproduced exactly in `.venv-dbstat`.

To repeat the independent image check, choose a new verification directory:

```powershell
.\.venv-dbstat\Scripts\python.exe scripts/verify_tsk_image.py cases/CASE-FAT16-WAL-TSK-VERIFY --tool-dir .tools/sleuthkit-4.15.0-win32/bin --output-dir results/verification/another-tsk-check
```

## Observed verification

- The original Windows Python baseline passed **517 tests**, with 7 capability/platform skips and 218 subtests. This baseline preceded the new completion tests.
- The final framework plus contributed suite passed **634 tests**, with **6 skips** and **260 subtests** in the DBSTAT environment. New image, WAL, reproduction, smoke and provenance checks are included. Machine-readable results are in `results/verification/complete-tests.xml`.
- The unmodified contributed suite passed all **85 tests** in the DBSTAT environment. Its original generator emits a `ResourceWarning` for a one-shot hash read; the archived source was retained for provenance.
- `smoke/working-demo-20261103/summary.json`: two seeds, three cases each, six FAT16 images. Both clean controls yielded TP100, FP0, FN0, precision/recall/F1 = 1 using the actual Python SQLite active-row extractor.
- All four truncated inputs produced genuine malformed-database query failures. Their diagnostics and outputs are preserved; those attempts have no invented accuracy score.
- `results/verification/fat16-tsk/verification.json` and `fat16-tsk-wal/verification.json`: Sleuth Kit 4.15.0 recognizes the partition/filesystem, enumerates exact filenames, and extracts SQLite and WAL files with matching SHA-256 hashes.
- New multi-seed FAT16 batch saved at `batches/BATCH-WORKING-20261103`. It is generated evidence with tool status `not_run`.

## Remaining work before the research submission

1. **Perform the Autopsy experiments.** Use the same saved control/damaged images,
   record actual tool version, settings, elapsed time and outcomes, and retain raw
   exports/screenshots. Start with the clean baseline, then truncation, overwrite
   and WAL variants. Do not open original WAL pairs in SQLite; use disposable copies.
2. **Validate adapter mappings against those exports.** Existing adapters cover
   normalized CSV and a bounded English Autopsy table. Check timestamp conversion,
   quoted titles, missing fields and duplicate policy against real files.
3. **Define the research claim precisely.** Current scores compare observations
   with pre-damage committed active rows. They measure retained/recovered field
   fidelity, not a proof of physical recoverability or deleted-row recovery.
   A benchmark of recoverable-only targets needs separately justified labels.
4. **Run the planned parameter study and write the results.** Choose mutation
   types/severities/seeds, include controls, report missing coverage and execution
   failures separately, compare supported tools/versions, discuss limits, and
   preserve packages plus source revision alongside the final report.

Optional scope after that study: a second artifact family (Registry/deleted
files), E01/NTFS images, more native adapters, a relational index, REST service
and Docker deployment. These are not required to run this local SQLite MVP.
