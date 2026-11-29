# Create matching experiments in the GUI

The creation form turns your choices into the same recipe used by the CLI
experiment runner. It works with different experiment IDs, seeds, record counts,
mutators and severity lists. Creating test inputs does not run Autopsy or create
evaluation scores.

## 1. Start the updated dashboard

If a dashboard was running before this update, stop it with Ctrl+C in its terminal
and start it again from your project folder with your environment activated:

~~~cmd
python -m synthdfbench dashboard
~~~

**Purpose:** load the new Python endpoints and browser form. Browser refresh alone
does not update an already running Python server. After launch, experiment creation
needs no terminal commands.

## 2. Choose Create experiment

The form has three sections: name and reproducibility, evidence recipe, and
corruption levels. Its preview explains how many cases will be generated and where
they will be saved.

Use **Close**, press Esc, or click or tap the shaded area outside **Create
experiment** to dismiss it. Your draft stays available when you reopen the form.

**Purpose:** review one complete experiment recipe before writing any evidence.
Closing the form before submitting does not generate anything.

## 3. Name the experiment and choose a seed

| Field | First example | Purpose |
|---|---|---|
| Experiment ID | `EXP-BITFLIP-002` | Keeps this experiment separate from EXP-BITFLIP-001. Leave blank to generate a unique ID. |
| Seed | `12345` | Gives every case the same reproducible starting dataset. A new seed gives a different dataset. |

IDs must begin with `EXP-`, followed by 1–40 uppercase letters, digits, underscores
or hyphens. If the suggested ID already exists, choose another or leave it blank.
The generator does not overwrite saved experiments. Seeds range from 0 to
9223372036854775807; the browser submits them as text to avoid rounding large integers.

Using the same seed and recipe repeats the demo evidence in the same tested
environment. A new experiment ID alone does not create a new random dataset.
Cross-version and cross-platform SQLite byte equality is not guaranteed.

## 4. Choose the evidence recipe

For another readable bitflip exercise, use:

| Field | Selection | Purpose |
|---|---|---|
| Artifact generator | Synthetic SQLite visits | Creates a database and the original ground truth. This is a demo schema, not Chrome's actual History schema. |
| Number of records | `200` | Sets the original dataset size for every case. |
| Corruption method | Readable title bitflips | Changes a seeded subset of titles while leaving rows readable. |
| Evidence package builder | ZIP bundle | Packages each case's artifacts in a ZIP container; it is not a disk image. |

The generator, mutator and builder lists come from the installed plugin registry.
Simple declared plugin options become form fields. Plugins with structured options
have a JSON options box and their schema available in the form. Registering a plugin
does not establish compatibility with every other plugin; the existing runner and
plugin checks still decide whether the selected recipe is valid.

For **WAL damage fixtures**, choose **WAL transaction truncation**, **Cut the final WAL frame short** or **Overwrite WAL page data** and keep
the database and `-wal` file together. Both appear in the case inspector and run
recording form. The [WAL guide](wal-integration.md) provides a complete recipe,
severity definitions, checksum choices and non-synced Windows output setup.
The existing **Chrome URL database + WAL** choice continues to use
`sqlite-wal-tail-truncate` and the separate committed-prefix extraction target.

Changing a plugin replaces its option fields, so options from the previous plugin
are not silently carried into the new one.

## 5. Enter corruption levels

Enter:

~~~text
0.1, 0.2, 0.4
~~~

**Purpose:** vary corruption severity while keeping starting evidence and other
settings fixed. The GUI adds severity 0 automatically, giving:

| Case suffix | Role | Severity |
|---|---|---:|
| CONTROL | Unchanged reference case | 0 |
| M001 | Corrupted variant | 0.1 |
| M002 | Corrupted variant | 0.2 |
| M003 | Corrupted variant | 0.4 |

Enter unique values greater than 0 and at most 1. Input order is sorted before
generation. The GUI accepts up to 20 corrupted levels in one experiment; this is
a GUI submission limit, not a change to the CLI's experiment schema.

For the title-bitflip plugin, these settings change 20, 40 and 80 of the 200
titles. A truncation severity means a fraction of pages after page 1, not the same
percentage of records. Truncation may make the database unreadable or prevent
export; the form displays that distinction when you choose it.

## 6. Review the preview and click Generate experiment

The preview should say **4 cases: 1 unchanged control + 3 corrupted variants**.
The destination is the experiments folder selected when the dashboard was launched.

**Purpose:** ensure the intended cases and output location are clear before starting.
The browser cannot submit an arbitrary output directory through this form.

The form disables repeat submission while generation runs. A status message shows
that the cases are being generated and verified; it does not invent a progress
percentage. One experiment can be generated at a time per dashboard server.

You may dismiss the form and continue inspecting other experiments while
generation runs. The status banner stays on the dashboard. Reloading the page
reconnects to the current job.
Keep the Python server running. Normal Ctrl+C shutdown waits for its active job;
force-killing the process may leave an unfinished reservation/staging directory.

Request IDs prevent an identical retried submission from generating a second
experiment while the server remains running. Job status and retry tracking are
held in memory; published experiments remain on disk after restarting the server.

## 7. Inspect the completed experiment

After success, the form opens the new experiment. If you closed the form during
generation, use **Open experiment** in the status banner or choose it in the sidebar.

Check:

1. There is one control and the expected number of variants.
2. Their severities match your requested levels.
3. The evidence verification message passes.
4. Ground-truth record counts match the recipe.
5. Recorded attempts and scored attempts are zero; F1 displays a dash.

**Purpose:** confirm generation worked before testing a forensic tool. Zero
recorded attempts is expected for fresh evidence. It is not an F1 score of zero.

Next, use each case's input in Autopsy and export its results. Choose **Record
tool run** in the case inspector to save the observation and optionally evaluate
the export. See the [recording walkthrough](gui-tool-run-recording.md). The
dashboard refreshes after a successful save to show the new attempt and score.
After recording the intended attempts, choose **Generate report** under **Saved
reports**. See the [report walkthrough](gui-report-generation.md) for saving and
reading the combined results without another CLI command.

## How the implementation fits together

~~~text
Create experiment form
    -> validate the visible fields and show a case-count preview
    -> submit recipe + request ID to the local Python server
    -> validate contracts and registered plugin options
    -> start one background generation job
    -> call the existing generate_experiment(...)
    -> generate control and corrupted cases, compare clean evidence/truth
    -> publish the complete verified experiment atomically
    -> show success and open it in the dashboard
~~~

| Change | Why it exists |
|---|---|
| `dashboard_assets/creation.js` | Builds the plugin option fields, previews the case count, submits the recipe and follows job status. |
| `dashboard_assets/index.html` and `style.css` | Add the form, explanations, status banner and disabled/running states. |
| `dashboard_creation.py` | Validates requests, preserves exact seeds, rejects duplicate IDs, tracks submissions and runs generation in a background worker. |
| `dashboard.py` | Exposes authenticated local options, submission and status endpoints. |
| Existing `experiments.py` | Owns generation, matching checks, reservations and publication. Its implementation is reused unchanged. |
| `tests/test_dashboard_creation.py` | Verifies real matching generation, failed plugins, retries, preserved experiments, custom roots, other plugins and HTTP access checks. |

If validation fails, correct the displayed field or plugin error. If generation
fails, read the recorded job error and edit the recipe. Do not treat a failed
generation as a successful experiment or invent tool results for it.
