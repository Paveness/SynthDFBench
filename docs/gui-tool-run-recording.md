# Record a tool run from the dashboard

This is Member 1's GUI and orchestration work. The form collects an observation
and calls the existing recording service. That service calls the selected
evaluator when requested. The GUI contains no matching or scoring algorithm.

## 1. Open an experiment and select a case

Start the dashboard from your activated project environment:

```cmd
python -m synthdfbench dashboard
```

Restart an older dashboard process after updating the code. Choose an experiment,
select a case in **Cases & results**, then click **Record tool run** in the case
inspector. The form works with any experiment using the current framework format.

**Purpose:** identify the exact input being tested. The server validates the
experiment again before recording and rejects a case from a different experiment.

Choose **Artifact file** if you tested the generated SQLite file, or **Evidence
package** if you tested the built package. The corresponding path is displayed.
The unchanged control and corrupted variants each get their own run record.

## 2. Describe what you actually did

Enter the tool name, its version if known, and the ingest modules actually used.
For your previously documented setup these were Autopsy 4.23.1 and File Type
Identification. Use those values only when they describe the attempt being saved.

Ingest modules are stored as the existing `ingest_modules` list, so using the same
settings as your CLI-recorded attempts keeps their comparison conditions aligned.
Additional settings can be entered as a JSON object. Blank version/settings mean
"not recorded"; an explicitly entered `{}` means known empty settings.

The optional run time is interpreted in the browser's displayed timezone and
converted to a timestamp with a timezone. Leave it blank for a retrospective run
whose time was not recorded. The framework separately records when you save it.

Choose the observed outcome:

| Outcome | Export required? | Error/limitation required? | Evaluation |
| --- | --- | --- | --- |
| Completed | Yes | No; use notes for observations | Optional |
| Partial | Yes | Yes | Optional, for the available export |
| Failed | No usable export | Yes | No score |

**Purpose:** distinguish whether the tool worked from whether its results match
the truth. A completed run can score poorly. A failed run has no score, rather
than an invented zero. A valid header-only export can legitimately score zero.

## 3. Select the export and evaluator

Choose the original export from your external tool. The browser uploads a copy
to the local dashboard; the selected source file is not edited or moved.

For the documented Autopsy SQLite title-quote issue, you may explicitly select
**Create derived CSV for Autopsy SQLite title-quote issue**. The raw upload is
still the recorded tool output. The recorder creates a separately hashed derived
file, logs every quote insertion and evaluates that file. This option is never
selected automatically. A derived PASS does not make the raw file valid CSV.

| Selection | Use |
| --- | --- |
| Save without a score | Archive the attempt and export for later examination |
| `demo-csv` | Original SQLite demo / BITFLIP table exports with all expected fields |
| `generic-csv` | Explicit mappings and normalization for a supported CSV |
| `autopsy-csv` | Limited English web-history CSV support with explicit task settings |

The evaluator list comes from the registry, including future registered plugins.
Selecting a tool name does not automatically select an evaluator. For example,
an Autopsy SQLite-table export from the original demo may still use `demo-csv`.

Expand **Evaluator settings and column mapping** to enter options or load an
existing options JSON file. The original options file is not changed. Each
evaluator validates its own options; see `member5-evaluation.md` for the adapter
settings and supported timestamp formats. The example Autopsy options are for
the Chrome-style profile and must match the actual export being evaluated.

You may attach up to five screenshots or logs. All uploaded files combined must
be at most 10 MiB in this first GUI version; evaluator options files are limited
to 64 KiB. For larger files, use the existing CLI recording command.

**Purpose:** connect the external tool's output to the existing evaluation layer.
The operator still supplies the attribution: hashes cannot prove which database
was selected inside Autopsy.

## 4. Save and inspect the attempt

Leave **Run ID** blank for an automatic ID, or supply a fresh `RUN-...` ID. Click
**Save tool run**. The form displays progress while recording runs in the
background. You may close the form; the page-level status continues to track it.
Keep the dashboard process running until completion.

The core service:

1. Validates the selected case and its experiment.
2. Copies the export and supporting files into a fresh staging directory.
3. Calls the selected evaluator, if requested.
4. Records tool metadata, file hashes, case references and optional scores.
5. Validates and publishes the complete run together.

The default output is:

```text
results/<experiment ID>/runs/<run ID>/
  run.json
  run.sha256
  exports/<original file name>       # completed/partial runs
  derived/<name>.normalized.csv      # only for explicit result processing
  evaluation.json                   # only when evaluation was requested
  attachments/001-<file name>        # only when supplied
```

The form also respects a custom dashboard results directory. No arbitrary output
path is accepted from the browser. Existing runs cannot be overwritten.

After saving, the dashboard shows **What this run means** in the status banner
and under the attempt in the case inspector. It explains the observed outcome,
what the evaluation matched or found different, and the comparison with a
compatible scored control when one exists. Choose **View recorded case** to
open the exact attempt. Saved reports remain snapshots of the runs they include.

If evaluation fails, the operation publishes no run. Correct the evaluator or
options and retry, or deliberately select **Save without a score** to preserve
the observation and export. A failure to evaluate is not automatically recorded
as an external-tool failure.

Retries of the same submission ID cannot create another run during the same
dashboard process. An interrupted connection keeps the original request for
retry. Job tracking is in memory; after restarting the server, inspect saved
attempts before re-entering an uncertain submission.

Browsers do not supply the original full filesystem path of an uploaded file.
The saved `source_path` therefore identifies the temporary upload copy, which is
removed after archival. The run notes explain this; original filenames, exact
archived bytes and hashes are retained.

## Where your part ends and your teammates' parts begin

```text
recording.js: collect fields and uploaded files; show progress
       |
dashboard.py: authenticate local requests and route them
       |
dashboard_recording.py: validate request, resolve case, stage uploads, start job
       |
tool_runs.record_tool_run(): existing archival and publication service
       |
evaluation.evaluate_case(): existing service, when scoring is requested
       |
registered evaluator: teammate-owned mapping and scoring rules
```

The GUI adapter and HTTP request model now include the explicit export-normalization
choice. ToolRun contract 1.1 and the shared recording service preserve the raw
export while recording any derived CSV and its processing provenance; the
evaluation algorithms remain unchanged. Autopsy execution is still manual. After
recording, choose **Generate report** under **Saved reports**;
the [report walkthrough](gui-report-generation.md) explains each step. Attaching
an already generated evaluation JSON remains a CLI workflow in this version.

The automated GUI recording tests use synthetic SQLite exports, never invented
Autopsy observations. They cover archival, scoring delegation, failed/partial/
unscored outcomes, case selection, upload boundaries, retries, output preservation,
custom results locations, evaluator errors and local session checks.
