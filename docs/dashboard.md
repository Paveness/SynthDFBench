# Local experiment dashboard

The dashboard is a graphical view of your existing SynthDFBench experiments.
Its Earthy Harmony theme uses mint (`#CBDED3`), sage (`#8BA49A`), sand (`#D2C49E`),
forest (`#3B6255`) and greige (`#E2DFDA`). The CSS variables at the top of
`src/synthdfbench/dashboard_assets/style.css` define the palette and darker shades
for readable text, input borders and keyboard focus. Warning and error states
keep distinct colors and explicit status text.

EXP-BITFLIP-001 is the first real example, but its ID, four cases, severities,
tool name and scores are not built into the application. It discovers experiments
and reads their saved metadata. Future generators, mutators and tools can appear
as long as they use the current version 1.0 contracts and folder layout.

The dashboard lets you create, browse, validate and inspect experiments and
saved reports. Choose **Create experiment** to generate matching cases; follow
the [creation walkthrough](gui-experiment-creation.md) for each field and its purpose.
Choose **Record tool run** in the case inspector to save observations, upload an
export and optionally evaluate it; see the [recording walkthrough](gui-tool-run-recording.md).
Choose **Generate report** under **Saved reports** to save a combined snapshot;
see the [report walkthrough](gui-report-generation.md). External tool testing
remains manual. All three GUI forms use the same framework services as the CLI.

## 1. Start it

From the checkout folder containing `pyproject.toml`, start the dashboard with
the environment selected in the [user manual](user-manual.md#install-on-windows).

~~~cmd
.venv\Scripts\python.exe -m synthdfbench dashboard
~~~

**Purpose:** start a small local Python server and open its interface in your
browser. Keep the terminal running. Press Ctrl+C in that terminal when finished.
Closing a browser tab alone does not stop the server or cancel generation.
A normal server shutdown waits for active generation, recording and reporting to finish.

To launch from another directory, set `$project` to your checkout's actual path
in this PowerShell example.

~~~powershell
$project = 'C:\path\to\SynthDFBench'
& "$project\.venv\Scripts\python.exe" -m synthdfbench dashboard --project-dir $project
~~~

The default port is chosen automatically. `--port 8765` requests a fixed port;
`--no-browser` prints the address without opening a browser. Use the complete
printed address, including the part after `#`, when opening a new browser session.
The address is local to this computer; teammates run their own local copy.

## 2. Create or choose an experiment

A fresh checkout starts with an empty sidebar. Choose **Create experiment**
and follow the [12-row extraction walkthrough](sqlite-extraction-test.md) for a
first test, or open an existing experiment in the sidebar. The overview shows
its recipe and cases.

**Purpose:** select the complete experiment instead of opening unrelated JSON
files individually. Changing experiments changes the case list and results.
Experiments with no recorded tool runs still appear, with unavailable scores.

The default layout is:

~~~text
project/
  experiments/
    <experiment-id>/
      experiment.json
      experiment.sha256
      cases/...
  results/
    <experiment-id>/
      runs/RUN-.../run.json
      reports/REPORT-.../report.json
~~~

Custom locations are supported through `--experiments-dir` and `--results-dir`.
These options select parent folders; each experiment's runs and reports must
remain under `results-parent/<experiment-id>/runs` and `reports`.
Relative command-line paths are resolved from the terminal's current directory.
Standalone cases outside an experiment and loose CSV files are not listed.

## 3. Read the verification message

Opening an experiment or pressing **Refresh & verify** uses the existing
experiment validator. It checks linked cases, saved file hashes and matching
starting evidence. Recorded runs are validated before their scores are displayed.

**Purpose:** avoid displaying an apparently valid score beside evidence that has
changed since it was generated or recorded. A validation failure is an error state,
not a score of zero. Refresh after creating cases or recording another attempt.

The check is a snapshot at the displayed time. It cannot prove what you selected
inside Autopsy. Tool observations remain manually recorded provenance.

## 4. Select a case

Click a case in **Cases & results**. The inspector shows its role, mutation
severity, number of ground-truth records and the actual artifact/package paths.
**Open containing folder** opens the corresponding folder in your file manager.

**Purpose:** make the correct input easier to locate before testing it externally.
For the existing bitflip exercise, use the mutated SQLite artifact associated
with that case. The current ZIP builder creates a container, not a disk image.

Severity always means what the selected mutator defines. The title bitflip
plugin's 0.2 affects 20% of these demo titles; a truncation severity of 0.2 means
something different. The GUI therefore displays the saved numeric severity.

## 5. Inspect recorded attempts

Each attempt shows the recorded tool/version, execution status, precision,
recall, F1, true positives, false positives and false negatives when available.
Expand **Settings, dates & source files** to see the saved settings, notes,
export hash and matching policy. An unknown test date remains **Not recorded**.

**Purpose:** connect a score to the conditions and export that produced it.
Tool conditions separate tool version, settings and artifact/package input.
Multiple attempts are all retained; the dashboard does not select the best
attempt or average different conditions.

An earlier 200-record bitflip experiment had the following recorded scores.
Newly generated cases have scores only after you evaluate an export.

| Case | Severity | TP | FP | FN | F1 |
|---|---:|---:|---:|---:|---:|
| CONTROL | 0 | 200 | 0 | 0 | 1.00 |
| M001 | 0.1 | 180 | 20 | 20 | 0.90 |
| M002 | 0.2 | 160 | 40 | 40 | 0.80 |
| M003 | 0.4 | 120 | 80 | 80 | 0.60 |

All rows remain readable in this mutation. A changed title gives one
false positive and one false negative under the exact-record matching policy.
The F1 decline does not mean Autopsy failed to export those rows.

Execution outcome and scoring are separate:

| Display | Meaning |
|---|---|
| Success, F1 0.80 | A successful recorded export with imperfect matches to original truth. |
| Failed, no score | The recorded attempt failed; no numerical score is invented. |
| Success, no score | A usable export was recorded without an evaluation. |
| No recorded attempt | No run record exists for that case and selected conditions. |
| F1 0.00 | An actual evaluated export produced zero F1. |
| Validation failed | Saved inputs or records cannot be trusted by the validator; scores are withheld. |

## 6. Generate and read a saved report

After recording the attempts you want included, click **Generate report** under
**Saved reports**. Include all recorded tools or choose one tool name. Leave the
report ID blank for an automatic ID, then generate. The saved report opens in the
reader; its folder contains Markdown, CSV, JSON and checksums.

**Purpose:** keep a verified snapshot of this experiment's recorded results.
Missing, failed and unscored attempts remain explicit. The form also supports
incomplete experiments, so finish recording first when you want a final report.

Choose **Read report** under **Saved reports**. The dashboard verifies the saved
report files before displaying their rows and interpretation. **Matches current
runs** means its recorded run IDs/hashes match the current applicable run set.
Otherwise it is labeled as a saved snapshot. Invalid snapshots cannot be opened.

**Purpose:** distinguish a previously saved report from the current overview,
which may include newer attempts. Reading or refreshing does not save a new
report or change your original evidence. Generate another report with a fresh ID
after adding runs. Earlier reports remain available as historical snapshots.

## What we built and why

~~~text
Browser interface
       |
       | local requests
       v
dashboard.py                 serves the GUI and scoped folder actions
       |
       v
dashboard_data.py            discovers experiments and prepares display data
       |
       +--> validate_experiment()       existing integrity checks
       +--> collect_experiment_report() existing validated runs and scoring policy
       +--> read saved report snapshots
~~~

1. **Data layer (`dashboard_data.py`).** Reads saved contracts and reuses existing
   validators. This gives the CLI and GUI the same interpretation of evidence.
2. **Local server (`dashboard.py`).** Connects the browser to Python. It binds to
   loopback, restricts requests to a local session and only opens registered
   directories. Its creation endpoint submits a validated recipe to a background
   worker. Its recording endpoint accepts bounded local uploads and delegates to
   the existing tool-run service. Its reporting endpoint delegates to the existing
   report service; it has no editing or deletion endpoints.
3. **Browser assets (`dashboard_assets/`).** HTML defines the screen, CSS controls
   its appearance and JavaScript updates it from real saved data. User-supplied
   names and notes are rendered as text, never executable markup.
4. **CLI entry (`dashboard`).** Provides one repeatable way to launch the GUI.
   No new third-party Python dependency, FastAPI layer or database is needed.
5. **Tests (`tests/test_dashboard.py`).** Exercise different experiment IDs,
   mutators and case counts; missing, failed and zero-score results; multiple
   attempts; tampered files; saved snapshots; path boundaries and local HTTP access.
6. **Creation (`dashboard_creation.py` and `creation.js`).** Populate the form from
   registered plugins, validate the recipe and run the existing experiment generator
   in a background thread. Additional tests cover actual generation, duplicate IDs,
   retries, failed plugins and exact seed values.
7. **Recording (`dashboard_recording.py` and `recording.js`).** Collect observations,
   accept local exports and supporting files, and call the existing recording and
   evaluation services in a background thread. Tests cover actual archival and
   scoring, failures without scores, partial outcomes, retries and scoped outputs.
8. **Reporting (`dashboard_reporting.py` and `reporting.js`).** Discover recorded
   tools, collect report choices, and call `generate_experiment_report()` in a
   background thread. Tests cover actual saved reports, grouping, missing/failed
   attempts, retries, preserved inputs, custom roots and local HTTP access.

The server uses Python's [HTTP server](https://docs.python.org/3/library/http.server.html)
and [browser launcher](https://docs.python.org/3/library/webbrowser.html).
It is a local development interface, not a shared hosted service.

A new artifact profile or tool adapter still needs its own implementation; the dashboard does not provide
forensic support just by displaying its metadata.
