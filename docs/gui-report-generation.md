# Generate an experiment report from the dashboard

This completes the GUI workflow: create matching cases, test them in an external
tool, record each attempt, then generate a combined report. The button works for
any experiment using the current framework format, not only EXP-BITFLIP-001.

## 1. Start the updated dashboard

Restart an older dashboard process after updating the code. From the activated
project environment:

```cmd
python -m synthdfbench dashboard
```

Keep its terminal open. Report creation itself requires no CLI command.

**Purpose:** load the new interface and Python handlers. Reloading a browser tab
does not update an already running Python server.

## 2. Select the experiment and review its runs

Choose **EXP-BITFLIP-001**, or another experiment, in the sidebar. Review its
verification message and recorded attempts. Finish recording the intended
control and corrupted-case attempts before making your final report.

**Purpose:** combine results that belong to matching evidence. The service
validates the experiment and run files again during generation. It cannot prove
which input you actually selected in Autopsy; accurate manual recording matters.

A report may intentionally be incomplete. One recorded attempt is sufficient,
including a failed attempt. With no attempts, the form explains that you must
record one first. Invalid evidence or run records prevent report generation.

## 3. Click Generate report under Saved reports

Choose **All recorded tools**, or select one recorded tool name. The form shows
the number of recorded and scored attempts and the destination folder.

**Purpose:** choose the report's scope explicitly. This choice is independent of
the overview's tool-condition filter. Selecting Autopsy includes all recorded
Autopsy versions and settings, which the existing report service keeps in
separate comparison groups. All attempts are retained; it does not pick a best run.

Leave **Report ID** blank to let the framework create a unique ID. Alternatively,
enter a fresh ID such as `REPORT-AUTOPSY-GUI-001`. Existing IDs cannot be overwritten.

**Purpose:** preserve earlier reports so you can trace what was known at each point.

## 4. Generate and wait for confirmation

Click **Generate report** inside the form. A background worker calls the existing
`generate_experiment_report()` function. It validates inputs, assembles the
comparison, writes the output in staging and publishes the complete report.

**Purpose:** reuse the CLI's tested reporting rules while keeping the page usable.
The GUI introduces no new scoring formula or saved report schema.

You may close the form while it runs; follow the status banner. Keep the dashboard
server running. One report job runs at a time per server. Normal shutdown waits
for active work. If a connection is interrupted, retrying the same submission
cannot create a second report within that server session. Job tracking is in
memory: after restarting the server, inspect Saved reports before resubmitting
an uncertain request.

## 5. Read and locate the report

On success, the report opens automatically if the form is still open. Otherwise,
click **Read report** in the status banner or Saved reports list. The reader shows
case, tool/conditions, status, F1 and its change from a compatible control. Expand
**Tool conditions in this report** to inspect versions, input kinds and settings.

Click **Open reports folder** to locate:

```text
results/<experiment ID>/reports/<report ID>/
  report.md          readable report
  report.csv         comparison rows for a spreadsheet
  report.json        complete structured report and source references
  checksums.sha256   hashes used to verify the three report files
```

The dashboard's configured results folder is respected. You do not create these
folders manually. Browser requests cannot supply arbitrary output paths.

**Purpose:** retain both a report you can read and data you can analyze elsewhere.
Existing evidence, CSV exports, run records and earlier reports remain unchanged.

## 6. Interpret it correctly

For the previously recorded EXP-BITFLIP-001 exercise, the existing attempts have
F1 values of 1.00, 0.90, 0.80 and 0.60. If those are the only applicable attempts,
the report should preserve those values. A changed title counts as a mismatch
under the demo evaluator; this does not establish that Autopsy failed to read or
export the row.

Failed attempts have no score; missing attempts say not recorded. A successfully
recorded export without evaluation also has no score. These differ from a real
evaluated F1 of zero. Control differences require compatible known conditions,
evaluation policy and one eligible scored control; otherwise they are unavailable.

Reports are snapshots of the recorded attempts collected during generation. A run
saved later is not silently added. The dashboard marks a report as matching the
current runs or as a saved snapshot; generate a new report after adding attempts.
Generating an incomplete report is useful for progress checks, but does not make
an unfinished experiment complete.

## What Member 1 implemented

```text
Generate report form
    -> local authenticated request
    -> validate choices and resolve experiment/results folders
    -> background job calls generate_experiment_report()
    -> saved report appears in the existing reader
```

| File | Responsibility and purpose |
| --- | --- |
| `dashboard_assets/reporting.js` | Collect choices, show counts/progress, retry safely and open the saved report. |
| `dashboard_assets/index.html` and `style.css` | Present the form, explanations and status. |
| `dashboard_reporting.py` | Validate requests, find recorded tools, resolve scoped paths and manage background jobs. |
| `dashboard.py` | Route local options, generation and job-status requests. |
| `dashboard_assets/app.js` | Add the entry button and label tool conditions in the existing report reader. |
| `tests/test_dashboard_reporting.py` | Exercise real report creation, filtering, missing/failed outcomes, preservation, retries and HTTP boundaries. |

`reports.py`, the evaluation algorithms, plugins and saved schemas are unchanged.
This form saves one experiment report. Member 5's multi-experiment robustness
report remains a separate CLI feature. External tool execution remains manual.

## Check the workflow

1. Select an experiment with recorded runs and generate a fresh report.
2. Confirm it appears under Saved reports and opens with the same recorded scores.
3. Confirm the output folder contains all four files.
4. Select one tool and confirm only that tool's attempts appear, with conditions separate.
5. Reusing the same report ID must show an error and preserve the original report.
6. An experiment with no runs must explain why generation is unavailable.

Automated tests use synthetic test-reader exports and explicitly simulated
failures. They are framework checks, not new Autopsy benchmark observations.
