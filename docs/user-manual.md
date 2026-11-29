# SynthDFBench user manual

SynthDFBench generates forensic test inputs with known answers, records what a
tool produced, and compares usable exports with those answers. Start with the
12-record SQLite test below or read the [completed study](member5-results-20261118/README.md)
for recorded Autopsy SQLite-viewer and Sleuth Kit/Python results.

Jump to the [first Autopsy examination](#first-examination-in-autopsy),
[scores and coverage](#read-accuracy-and-coverage), or
[study restoration](#restore-the-completed-study).

| Term | What it describes |
| --- | --- |
| Case | One generated input, its independent ground truth, recipe, mutation log and checksums. |
| Experiment | A group of cases. An extraction test has one unchanged control. A corruption experiment adds variants with the same starting data. |
| Tool run | One actual examination attempt, with its tool, input, settings, outcome and any export or score. |
| Report | A saved snapshot of selected cases and recorded attempts, with scores where available. |

## Install on Windows

Setup uses PowerShell, Git for cloning and an existing Python interpreter.
Install Autopsy separately for the native exercise and use Sleuth Kit for
workflows that call its commands. [Sleuth Kit verification](fat16-image.md#independent-sleuth-kit-verification)

Obtain access to the private repository, clone it into a short path and run
the remaining commands from the folder containing `pyproject.toml`. Keep
this checkout for the recipes, scripts and manual, including when you
install a wheel.

~~~powershell
git clone https://github.com/Paveness/SynthDFBench.git
Set-Location SynthDFBench
~~~

The supported Windows x86-64 setup uses CPython 3.12.14 from uv for its SQLite
capabilities. Use an existing Python to bootstrap the selected base
interpreter on a fresh checkout. Keep `.runtime` in place after setup.

~~~powershell
python -m venv .runtime\bootstrap
.\.runtime\bootstrap\Scripts\python.exe -m pip install uv==0.13.7
.\.runtime\bootstrap\Scripts\uv.exe python install 3.12.14 --no-bin --no-registry --install-dir .runtime\python --cache-dir .runtime\uv-cache --no-config
$basePython = Join-Path $PWD '.runtime\python\cpython-3.12.14-windows-x86_64-none\python.exe'
~~~

### Install from the checkout

Run setup in the same checkout and PowerShell session. It creates `.venv`,
applies `constraints.txt` and installs the project with its development and
Member 3 dependencies. [Setup and handover](setup-and-handover.md)

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -PythonExe $basePython -RequireDbstat
~~~

### Install a wheel instead

Use a fresh checkout where `.venv` does not exist. Create it with the same base
interpreter.

~~~powershell
& $basePython -m venv .venv
~~~

**Use this checkout's release wheel.** The current application package and its
matching checksum are in [release/](../release/README.md). Verify that exact
wheel before installing it. The dated Member 5 delivery preserves its original
wheel and checksum as historical reproduction evidence.

~~~powershell
$wheel = (Resolve-Path -LiteralPath .\release\synthdfbench-0.1.0-py3-none-any.whl -ErrorAction Stop).Path
$checksumLines = @(Get-Content -LiteralPath .\release\SHA256SUMS -ErrorAction Stop | Where-Object {
    $_ -match '^[0-9a-fA-F]{64}\s+\*?synthdfbench-0\.1\.0-py3-none-any\.whl$'
})
if ($checksumLines.Count -ne 1) { throw 'Expected one matching release checksum' }
$expectedHash = ($checksumLines[0] -split '\s+')[0]
if ((Get-FileHash -LiteralPath $wheel -Algorithm SHA256 -ErrorAction Stop).Hash -ne $expectedHash) {
    throw 'The wheel does not match release/SHA256SUMS'
}
~~~

**Or build a wheel from this checkout.** Its digest can differ from the release
wheel digest.

~~~powershell
.\.venv\Scripts\python.exe -m pip wheel --no-deps -c .\constraints.txt --wheel-dir .\dist .
if ($LASTEXITCODE -ne 0) { throw 'Wheel build failed' }
$wheel = (Resolve-Path -LiteralPath .\dist\synthdfbench-0.1.0-py3-none-any.whl).Path
~~~

Install the chosen wheel and its dependencies. First-time setup can require
internet access to download dependencies.

~~~powershell
.\.venv\Scripts\python.exe -m pip install -c .\constraints.txt ($wheel + '[dev,member3,analysis]')
~~~

The `analysis` extra supplies Matplotlib for saved-study severity plots.

### Check the environment and open the dashboard

Use the same executable from either route for all remaining commands.

~~~powershell
.\.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
.\.venv\Scripts\python.exe -m synthdfbench dashboard
~~~

Start the dashboard after the doctor reports `ready: true`. Check
`python_executable` points to this `.venv`. For the editable install,
`framework_source` points to checkout `src/synthdfbench`. For a wheel install it
points to `.venv/Lib/site-packages/synthdfbench`. The doctor tests DBSTAT and
serialize/deserialize in the SQLite build in use. Open the printed local URL,
including the fragment after `#` if present. Keep the terminal open and press
Ctrl+C there to stop the server.

Use **Close**, Esc, or a click or tap on the shaded area to dismiss
**How this works**, a dashboard form, or a saved report. Submitted jobs
continue in the background. Follow their status banners
and use the banner buttons to open saved results.

## First examination in Autopsy

This test asks whether Autopsy's SQLite viewer exports all **12 known active
records** with every declared field intact. The [published answer key](../examples/sqlite-extraction-expected.json)
is defined independently of the tool. The exercise uses the synthetic table
`extraction_records`. [Full extraction walkthrough](sqlite-extraction-test.md)

1. Choose **Create experiment** → **SQLite active-row extraction · 12 known
   rows**. Use `EXP-SQLITE-EXTRACT-001` for this walkthrough and choose **Generate
   experiment**. For a repeat, choose a fresh ID or leave it blank for an
   automatic one. Use the actual saved ID from the sidebar throughout.
   Reopen the form to continue editing the draft.
2. Select the experiment and choose **Refresh & verify**. In **Cases & results**,
   select its sole control, `CASE-SQLITE-EXTRACT-001-CONTROL` for this example.
   Under **Artifact input**, choose **Open containing folder** to locate
   `artifacts/mutated/extraction.sqlite` within that case. The submitted copy
   for the control is identical to the clean database.
3. In your separately installed Autopsy, create a case in a working folder
   outside the SynthDFBench evidence and results directories. Add only
   `extraction.sqlite` as **Logical Files**. Enable **File Type Identification**
   only for this procedure and wait for ingest to finish. Record your version,
   actual ingest settings, file recognition and warnings.
4. Select `extraction.sqlite`, open **Application**, and choose
   `extraction_records` in the SQLite viewer. Use its CSV export action for the
   entire table. Record whether the table opened, visible rows or limits,
   whether export completed, and errors. Preserve the original CSV with
   `record_id,url,title,visit_count,visited_at`. Use a new file name on repeats.
   A text editor can inspect the file without changing identifiers or encoding.
5. Return to the same control and choose **Record tool run**. Set **Input
   used** to **Artifact file**, enter **Autopsy** and the actual version and
   ingest modules, and select **Observed outcome**. Attach the original export
   under **Exported results file** when one exists. Use **Evaluate this export**
   → `sqlite-extraction-csv` with `{}`. Add **Notes** and **Supporting screenshots
   or logs** as available. Enter the actual examination time if known. Leave
   **Run ID** blank for a fresh one and choose **Save tool run**. Read **What
   this run means** in the save banner or the case inspector. **View recorded
   case** opens the exact saved attempt.
6. Open **Saved reports** → **Generate report**, keep the control selected,
   choose **Autopsy** under **Recorded tools**, then generate the report. Use
   **Read report** to reopen and verify it. A complete, exact match yields
   **TP 12, FP 0, FN 0, precision 1, recall 1, F1 1 and PASS**. Read the saved
   run's **Evaluation diagnostics** for any disagreement with the answer key.

| What happened | What to record |
| --- | --- |
| Export completed | **Completed — export available**. Evaluate the actual export. A genuine, valid header-only export can be scored as zero recovered records. |
| Export available with limitations | **Partial — export available with limitations**. Enter the limitation and preserve the export. Score it if the evaluator can read it. |
| Extraction or export failed with no usable output | **Failed — no usable export**. Save the error and supporting files. The score is unavailable. |
| Export saved but parsing or scoring failed | Preserve the export and error. Confirm the case, table, headers and evaluator. Choose **Save without a score** while you investigate. |

For the documented title quote-escaping issue in this five-column Autopsy
export, choose **Partial**, describe the issue and select **Create derived CSV
for Autopsy SQLite title-quote issue**. The run retains and hashes the raw
export and derivative. The score describes the derived values. [Title-quote
walkthrough](sqlite-extraction-test.md#autopsy-sqlite-title-quote-export-issue)

### Read accuracy and coverage

TP counts correctly matched records, FP counts incorrect or extra output, and
FN counts expected records that were missed. The fixed extraction evaluator
counts a row with a changed value as one FP and one FN. Precision is the share
of output that matched. Recall is the share of expected records found exactly.
F1 combines precision and recall. Higher F1 means closer agreement on the
fields checked under the same scoring rules. A failed run with no usable export
has accuracy `N/A`. Include those attempts when describing coverage.

The completed study tested 18 cases and recorded 36 actual attempts. Its
analysis contains 28 scored attempts and eight failures. Read the attempt
counts alongside the scores and check the input, evaluator and tool settings
before comparing results. [Completed study report](member5-results-20261118/report.md)

### Run the same examination from the CLI

Use this generation block as an alternative to dashboard generation. For an
existing experiment, set `$experimentId` to the actual saved ID and skip the
`experiment` command. The control ID takes the experiment suffix after `EXP-`
and adds `CASE-` and `-CONTROL`.

~~~powershell
$experimentId = 'EXP-SQLITE-EXTRACT-001'
$experiment = "experiments\$experimentId"
$caseId = "CASE-$($experimentId.Substring(4))-CONTROL"
$case = "$experiment\cases\$caseId"
$studyResults = "results\$experimentId"
.\.venv\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-extraction.toml --clean-only --experiment-id $experimentId
.\.venv\Scripts\python.exe -m synthdfbench validate-experiment $experiment
New-Item -ItemType Directory -Force -Path "$studyResults\autopsy\csv" | Out-Null
Resolve-Path -LiteralPath "$case\artifacts\mutated\extraction.sqlite"
~~~

Perform the Autopsy steps above and save its original CSV as `CONTROL.csv` in
that experiment's `autopsy/csv` folder. The recording command below is for a
completed, scorable export with the specified ingest settings. Enter the actual
version. For other outcomes or settings, use the [recording guide](tool-run-recording.md).

~~~powershell
$csv = "$studyResults\autopsy\csv\CONTROL.csv"
$autopsyVersion = Read-Host 'Actual Autopsy version'
$runId = 'RUN-EXTRACT-001'
.\.venv\Scripts\python.exe -m synthdfbench record-run $case --tool Autopsy --tool-version $autopsyVersion --settings-file examples/autopsy-file-type-settings.json --input-kind artifact --status success --results $csv --evaluate --evaluator sqlite-extraction-csv --run-id $runId
.\.venv\Scripts\python.exe -m synthdfbench validate-run "$studyResults\runs\$runId"
.\.venv\Scripts\python.exe -m synthdfbench report-experiment $experiment --tool Autopsy --report-id REPORT-EXTRACT-001
~~~

Use fresh export, run and report names on subsequent attempts. Open
`results/<experiment-id>/reports/<report-id>/report.md` to read the saved report.
For an automated check, the README's `CASE-FIRST` example queries a 10-row
fixture with Python and scores its demonstration CSV. [Automated demo](../README.md#automated-10-row-demo)

## Choose an input and evaluator

For a corruption experiment, choose **Create experiment** → **Control +
corrupted variants**, select the generator, mutation and evidence builder,
and enter unique severities greater than 0 and at most 1. The matching control
is added at severity 0. Examine the control first under the same tool settings
as the variants. Read `mutation.json` for the actual affected bytes or
transactions. Each mutation defines its own severity and rounding.
[Experiment runner](experiment-runner.md)

Record **Artifact file** for the submitted files in `artifacts/mutated/`.
Select **Evidence package** when the tool opened the package itself.
**ZIP bundle** packages the submitted files for transport. The optional
`fat16-image` builder writes `evidence/evidence.dd` for **Disk Image or VM File**
in Autopsy. Keep WAL pairs adjacent and work from verified copies. Record which
input the examiner actually opened. [FAT16 disk images](fat16-image.md)

| Task | Export and scoring | Guide |
| --- | --- | --- |
| Standalone Chrome-style URLs | Export `urls`. Select `generic-csv` and load `examples/chrome-extraction-options.json` under **Evaluator settings and column mapping**. It maps `id` to `record_id` and interprets the Chrome timestamp. | [Clean URLs](chrome-extraction-test.md), [truncation](chrome-truncation-test.md), [partial-page overwrite](chrome-overwrite-test.md) |
| Individual Chrome visits | Choose **Chrome individual visits**, export `visits` with all seven columns and score with `chrome-visits-csv`. | [Visits exercise](chrome-visits-overwrite-test.md) |
| SQLite WAL committed prefix | Choose **Chrome URL database + WAL** and **Remove latest WAL transactions**. Use an external method that reads both adjacent files, export `urls` and select `sqlite-wal-urls-csv`. This scores the expected state after retained whole transactions. | [WAL exercise](sqlite-wal.md) |
| Member 3 WAL damage | Choose **WAL damage fixtures** with **WAL transaction truncation**, **Cut the final WAL frame short** or **Overwrite WAL page data**. Supports complete-transaction truncation, partial frames and payload overwrite with preserve/recompute policies. Truth remains the original fully committed state for mutation validation; this is distinct from the scored committed-prefix task above. | [Member 3 WAL guide](wal-integration.md) |
| Python SQLite query | **Run SQLite extraction** queries the supported standalone Chrome table from a copy. **Review and record** opens the form to save and optionally score that Python attempt. | [Python extraction](gui-sqlite-extraction.md) |
| Compare experiments | **Combined robustness report** retains the recorded attempts and groups compatible settings. | [Robustness reports](gui-robustness-reporting.md), [completed study](member5-results-20261118/README.md) |

## Save, verify and restore work

- Generated inputs live under `experiments/<experiment-id>/cases/` or `cases/`
  for standalone cases. Preserved export copies, runs and reports live under
  `results/<experiment-or-case-id>/`. Keep source exports and logs alongside the
  matching experiment. Each report folder contains Markdown, CSV, JSON and a
  checksum list.
- Use `validate-experiment`, `validate` and `validate-run` on the corresponding
  directories. If a run moves, use its restored case and experiment directories
  with `--case-dir` and `--experiment-dir` as needed. The dashboard can read
  restored trees with `--experiments-dir` and `--results-dir`.
- Use `reproduce` on the saved **case directory** to replay its recipe with a
  fresh case ID. It compares clean, submitted and package hashes and applicable
  expectations before publication. Use the recorded runtime and dependencies
  if byte comparison fails.
- Back up generated studies separately from the Git source. Close Autopsy
  before packaging so its files are stable. [Study packaging](member5-analysis.md#preserve-a-complete-sourcedata-backup)

With `$case` set in the CLI walkthrough, replay that control into a fresh case.

~~~powershell
.\.venv\Scripts\python.exe -m synthdfbench reproduce $case --output-dir cases --case-id CASE-SQLITE-EXTRACT-REPLAY-001
.\.venv\Scripts\python.exe -m synthdfbench validate cases/CASE-SQLITE-EXTRACT-REPLAY-001
~~~

### Restore the completed study

Use the delivery folder containing the ZIP and its external `manifest.json`.
The example verifies the archive before extracting it beside the delivery.

~~~powershell
$delivery = (Resolve-Path -LiteralPath (Read-Host 'Full path to the delivery folder') -ErrorAction Stop).Path
$manifest = Get-Content -LiteralPath (Join-Path $delivery 'manifest.json') -Raw -ErrorAction Stop | ConvertFrom-Json
$archive = Join-Path $delivery $manifest.archive
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256 -ErrorAction Stop).Hash -ne $manifest.archive_sha256) {
    throw 'The archive does not match the delivery checksum'
}
$restoreRoot = Join-Path (Split-Path -Parent $delivery) 'SynthDFBench-restored'
if (Test-Path -LiteralPath $restoreRoot) { throw 'Choose a fresh restore destination' }
Expand-Archive -LiteralPath $archive -DestinationPath $restoreRoot
~~~

Read `backup/README.txt` and `backup/checksums.sha256` in the extracted root.
The `SynthDFBench/` subfolder contains the saved source, experiments and results.
Recreate its environment with the setup above and verify the restored
experiments before reading their reports. If an `Autopsy-cases/` folder is
present, relink the saved image paths in Autopsy when they differ.

From your **current checkout** and installed environment, verify the restored
study with local path overrides supplied automatically:

~~~powershell
.\.venv\Scripts\python.exe .\scripts\verify_restored_study.py (Join-Path $restoreRoot 'SynthDFBench')
~~~

The verifier checks the 18 saved cases, 36 archived observations, hashes,
evaluations and coverage using the extracted case/experiment paths. Original
absolute paths remain provenance; records and exports are unchanged. This is
integrity/linkage verification, without rerunning an external tool. To verify
one relocated recording directly, use the existing overrides:

~~~powershell
.\.venv\Scripts\python.exe -m synthdfbench validate-run path/to/restored/run --case-dir path/to/restored/case --experiment-dir path/to/restored/experiment
~~~

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Module missing or wrong checkout loaded | Run `doctor` with the explicit `.venv\Scripts\python.exe` and check the executable and source paths. Follow the setup guide for an incompatible environment. |
| DBSTAT or deserialize missing | Use the capable base interpreter from setup and run `doctor --require-dbstat`. |
| Browser does not open or access is denied | Open the complete local URL printed in the terminal. Use `dashboard --no-browser` to print it without launching a browser. |
| Experiment ID already in use | Open that saved experiment or generate with a fresh ID. Use its case and export paths for the whole attempt. |
| CSV will not score | Check the exact table, original headers and evaluator. Load the options for standalone Chrome URLs. Preserve the export and save it unscored while investigating. |
| Validation or replay reports a hash mismatch | Restore verified copies and confirm the recipe and runtime. Use a fresh destination for replay. |

To amend a recorded input attribution, use the
[run correction procedure](run-attribution-corrections.md) with supporting
evidence for the same attempt.
