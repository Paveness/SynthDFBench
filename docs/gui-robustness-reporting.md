# Combined robustness reports in the dashboard

The **Combined robustness report** action saves one overview across selected
experiments. It uses the existing `generate_robustness_report` service, also used
by the CLI's `report-robustness` command. It reads already recorded tool attempts;
it does not generate evidence or run Autopsy.

## 1. Restart the dashboard after updating the code

**Purpose:** load the new server routes and browser controls.

From the repository folder, stop an older dashboard with Ctrl+C and run:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench dashboard
~~~

Open the complete local address printed by that command. Use the new toolbar
button **Combined robustness report**. This feature is reusable for other saved
experiments; it is not tied to the Chrome truncation study.

## 2. Select the experiments and tool

**Purpose:** declare which observed results belong in this snapshot.

For the three-seed Chrome truncation study, select exactly:

- EXP-CHROME-TRUNCATE-001
- EXP-CHROME-TRUNCATE-002
- EXP-CHROME-TRUNCATE-003

Choose **Autopsy** under **Recorded tools**. Selecting **All recorded tools**
instead retains each recorded tool, with incompatible conditions kept separate.
The tool selector does not invent missing tool attempts: a named tool must have
at least one recorded attempt in every selected experiment.

The form supports between 2 and 50 distinct experiments. Experiments without
recorded attempts, or whose saved inputs/runs fail validation, show a reason and
cannot be selected. Failed-only experiments remain eligible because failure is
an observed outcome. Missing cases within a recorded experiment remain visible
under the existing reporting policy.

The preview should show these counts for the currently recorded Chrome study:

| Item | Expected saved-data count |
|---|---:|
| Experiments | 3 |
| Seed values | 12345, 23456, 34567 |
| Unique cases | 6 |
| Recordings | 7 |
| Scored recordings | 3 |

There are seven recordings because 002 CONTROL was saved once without a score
and again with a score using the same CSV. Both remain in the history. They do
not create a seventh case or establish another independent tool execution.
Counts are checked again when the report is generated.

## 3. Generate the combined snapshot

**Purpose:** save validated results without replacing earlier observations.

Leave **Report ID** blank for an automatic name, or enter a fresh `REPORT-...`
identifier. Click **Generate robustness report** inside the form and wait for
the saved confirmation. Existing IDs refuse replacement. Close the form while
generation runs if needed; the status banner continues to show the job.

If a connection is interrupted, the page checks the same submission. The
**Retry same report request** action reuses its submission ID rather than
creating another job. A new choice after a completed/failed submission starts
a new submission. Finish recording work already in progress before generating;
the core rechecks source contents before publishing the report.

With the default workspace configuration, output is saved here:

~~~text
results/robustness/reports/<report-ID>/
  report.md
  report.csv
  attempts.csv
  report.json
  checksums.sha256
~~~

`report.csv` contains the existing service's aggregate rows. `attempts.csv`
retains the individual recordings and missing case/condition entries.
`report.json` preserves the source experiment/run/evaluation snapshots. The
checksum file covers all four report payloads. Custom dashboard result roots
use the same `robustness/reports/` subfolder under the configured root.

## 4. Read the report and interpret the three aggregate rows

**Purpose:** separate extraction accuracy from whether the export task completed.

The saved report opens in the dashboard. It shows source experiments, seed
values, overall case/recording counts, compatible-condition summaries, and all
individual attempts with their error descriptions. Tool settings, evaluators
and processing details are available in expandable sections.

For the current Chrome study, the existing grouping policy produces:

| Aggregate row | Cases | Recordings | Scored | Failed | Accuracy |
|---|---:|---:|---:|---:|---|
| Scored controls | 3 | 3 | 3 | 0 | Pooled TP300, FP0, FN0; micro/macro F1 1.0 |
| Earlier unscored control | 1 | 1 | 0 | 0 | N/A |
| Truncated cases | 3 | 3 | 0 | 3 | N/A |

The per-row case counts overlap: 002 CONTROL appears in both scored and
unscored rows. The overall count is therefore **six unique cases**, calculated
from source experiment/case identities, not the sum of those row counts.

The earlier unscored control and failed cases have no evaluator identity. The
core keeps these separate from scored controls rather than guessing an
evaluation policy. Distinct tool versions/settings, input types, generator
options, mutation rules and evaluation policies also stay separate when the
service considers them incompatible.

**N/A** means no accuracy score exists. It is distinct from an actual evaluated
zero score, displayed as **0.00**. A failed export receives no invented empty
CSV, F1 zero or numeric drop from its control. Pooled accuracy describes only
scored attempts; it does not summarize the three failed exports as successes.

## 5. Reopen and verify saved snapshots

**Purpose:** preserve a reviewable record when more testing is added later.

Open **Combined robustness report** again and use **Saved combined reports**.
Choose **Refresh saved reports**, **Read combined report** or **Open combined
reports folder**.

- **Matches current sources:** selected experiment manifests and selected
  recording hashes still match the verified live data.
- **Saved snapshot:** recordings/inputs changed, or current sources cannot be
  verified. The saved report remains readable if its own files are intact.
- **Validation failed:** a saved report file, checksum or document cannot be
  verified. Reading is disabled and the error is shown.

Reading, listing and refreshing do not rewrite reports or original data. To
include newly recorded attempts, generate a new snapshot. The reader resolves
live source identities inside the configured workspace; absolute source paths
stored in report JSON are never treated as instructions to read another folder.

## What changed in your Framework Core & Orchestration component

1. **Experiment-selection form:** `dashboard_assets/robustness.js` and
   `index.html` provide workspace choices, count preview and job feedback.
   Purpose: let a user declare a study without composing a CLI command.
2. **Validated application boundary:** `dashboard_robustness.py` resolves chosen
   experiments and result locations, rejects repeated choices and runs one
   background report job per new submission. Purpose: keep GUI inputs bounded
   and preserve existing data.
3. **Existing reporting service:** the adapter calls
   `generate_robustness_report` with aligned experiment/run directories.
   Purpose: keep CLI and GUI scoring/grouping behavior in the same service.
4. **Saved-report reader:** the adapter checks the report checksum inventory and
   compares source identities/hashes with current recordings. Purpose: make old
   snapshots reviewable and distinguish them from current results.
5. **GUI readout:** the browser displays saved aggregate values and every
   attempt, preserving N/A, real zero scores, repeat recordings and condition
   groups. Purpose: communicate what was observed without changing its meaning.

This interface change adds no forensic recovery algorithm. The study remains a
manual active-URL-table export task over three synthetic datasets. It supports
the recorded observation that all three controls exported correctly and all
three tail-truncated inputs failed to provide usable exports under the recorded
Autopsy procedure. Recoverability by other methods remains untested.
