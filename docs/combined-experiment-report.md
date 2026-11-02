# Combined experiment reports: each step and its purpose

You have already generated matching cases, examined them in Autopsy, exported
CSVs, evaluated the exports and recorded the attempts. The report joins those
records into one comparison you can read and include in your project write-up.

```text
experiment.json                         recorded tool attempts
(which cases and severities exist)      (settings, outcomes, exports, scores)
              \                         /
                validate and associate
                          |
                 compare with control
                          |
            report.md + report.csv + report.json
```

The report uses saved results. It does not run Autopsy, generate new evidence or
perform another forensic test. Each report is a snapshot of the records available
when the command ran.

## 1. Read and validate the experiment

**What happens:** the report service calls the existing experiment validator and
reads each case's ID, role and severity from the experiment manifest.

**Purpose:** establish the complete list of expected cases. Reading only existing
evaluation files could hide a case whose tool attempt failed or was never recorded.

The default run location is `results/<experiment-ID>/runs`. The command inspects
published run directories directly inside it. Hidden reservations/staging folders
are ignored. A published `RUN-*` folder without its record causes an error.

## 2. Validate and link the recorded attempts

**What happens:** every discovered run in that experiment's run folder is validated
against the supplied experiment, its case, its archived exports and evaluations.
The service rejects foreign experiment records, duplicate run IDs, missing files
and hash mismatches. It validates the whole folder before applying case and
tool-name output filters. A subset cannot conceal invalid excluded run data.

**Purpose:** prevent a report from silently combining unrelated or damaged results.
This checks file integrity and associations; the original operator's account of
which file Autopsy examined remains a manual observation.

There is one row per recorded attempt. Multiple attempts on the same case all stay
visible. The command does not select the latest attempt, select the best score or
average attempts together. If no runs match the requested tool, it fails clearly
instead of creating a misleading empty report.

## 3. Group runs by the conditions used

**What happens:** runs are grouped by tool name, tool version, recorded settings
and input kind (artifact or packaged evidence). Tool names match without regard to
capitalization; versions and settings retain their recorded values. A separate
group is created when one of these conditions differs.

**Purpose:** a changed Autopsy version or ingest configuration should not silently
be treated as the same test condition. Settings-object key order does not matter;
list order is preserved. Unknown metadata remains unknown.

By default every group includes every generated case. An explicit case selection
limits coverage to the chosen cases while preserving the complete experiment
manifest as provenance. If a group lacks an attempt for a selected case,
the table shows `not_recorded`. That means there is no matching record in this input
folder; it does not prove that nobody tested the case elsewhere.
Deselected cases are outside the report scope and are never labelled missing.

## 4. Present outcomes and scores separately

**What happens:** the table shows the run status plus TP, FP, FN, precision, recall
and F1 from the saved evaluation. It does not recompute scores from scratch.

**Purpose:** a failure to export and a valid export containing zero correct records
are different observations.

| Situation | Report behavior |
|---|---|
| Successful, evaluated attempt | Show its metrics, even if F1 is below 1 |
| Partial, evaluated attempt | Keep `partial` and show its available metrics |
| Failed attempt | Keep its error and show N/A for metrics |
| Export exists but was not evaluated | Keep the recorded status and show N/A for metrics |
| No attempt recorded for that case/group | Show `not_recorded` and N/A |
| Valid evaluated export with F1 zero | Show numeric 0, not N/A |

JSON uses `null` for absent values; CSV uses empty cells. Markdown uses `N/A`.
The report counts attempts and case/group combinations with no recorded attempt;
these are different units. It does not produce an overall average F1 or a tool ranking.

## 5. Calculate the change from the matching control

**What happens:** the report calculates:

```text
F1 change = this run's F1 - the matching control run's F1
```

**Purpose:** show how the scored result differs from the unchanged baseline.

A comparison requires known tool version and settings, matching input kind, and
exactly one successful scored control in that group with the same evaluator name,
version, parameters and matching policy. The control's ID is saved with the delta.
The control itself shows a change of 0 when it is the unique eligible baseline.

A failed or partial control is not used as the baseline. If multiple eligible
controls exist, no baseline is silently chosen: all runs remain visible, the delta
is N/A, and the reason is `multiple_matching_controls`. Different scoring policies
and missing controls similarly leave the comparison unavailable. Unknown tool
version/settings produce `tool_metadata_unknown`.
If CONTROL is excluded, it is never imported silently. Scored variants use
`no_matching_scored_control` with no numeric delta, and the report explains the
omission. Selecting CONTROL restores comparison only when the existing
eligibility rules are satisfied.

A partial variant can still have a numeric comparison if it has a valid evaluation;
its partial status and limitation remain visible. The difference does not turn a
partial attempt into a complete one.

## 6. Save the report in an organized folder

**What happens:** all report files are written into a temporary directory. Inputs
are checked again before the directory is published. Existing report IDs are
protected against overwriting.

**Purpose:** keep a complete report together while preserving the generated
evidence, recorded runs and older reports.

For your experiment, the first report is stored at:

```text
results/EXP-BITFLIP-001/reports/REPORT-AUTOPSY-001/
  report.md          <- readable comparison, explanation and source details
  report.csv         <- comparison table for spreadsheet software
  report.json        <- full experiment/run/evaluation snapshots and hashes
  checksums.sha256   <- checksums covering all three report files
```

The folders are created automatically. CSV text cells that look like spreadsheet
formulas are prefixed with an apostrophe; JSON retains the exact original text.
Checksums can detect file changes but are not signatures or proof of authenticity.
Keep the original experiment and run archives for later verification: the report
contains snapshots of their metadata, not copies of all database/CSV payloads.

## Use the command

From the repository folder with `(.venv)` activated, in Windows Command Prompt:

```cmd
python -m synthdfbench report-experiment experiments\EXP-BITFLIP-001 --tool Autopsy --report-id REPORT-AUTOPSY-001
```

To select cases, repeat **--case-id**. This retains all matching attempts of each
chosen case, including repeated, failed, partial and unscored attempts:

```cmd
python -m synthdfbench report-experiment experiments\EXP-BITFLIP-001 --tool Autopsy --case-id CASE-BITFLIP-001-CONTROL --case-id CASE-BITFLIP-001-M002
```

Omitting the option means all cases. An explicit selection must be nonempty,
unique and belong to that experiment. At least one selected case must have a
matching recorded attempt. No generated evidence or stored run is changed.

New experiment reports use schema **1.2** and record **case_filter** (null means
all). Versions **1.0/1.1** remain readable as all-case reports, without migration
or checksum changes. Markdown, CSV and the GUI reader state selected IDs/counts;
CSV repeats **case_filter_json**, **selected_case_count** and **total_case_count**
on every row so a detached file retains its scope. Full experiment metadata in
JSON is provenance, not a claim that excluded cases were measured. The combined
robustness report remains all-case; its new 1.2 schema embeds this report contract.

Saved report freshness follows the saved case/tool scope. Adding a matching
selected-case attempt makes it a snapshot; an excluded-case/tool addition does
not. All published-run integrity checks remain in force.

If that report already exists, inspect it rather than running the same ID again:

```cmd
type results\EXP-BITFLIP-001\reports\REPORT-AUTOPSY-001\report.md
```

After recording additional attempts, generate a new snapshot by omitting the ID:

```cmd
python -m synthdfbench report-experiment experiments\EXP-BITFLIP-001 --tool Autopsy
```

The command prints the new report folder. Alternatively, supply a fresh report ID.
Use `--runs-dir` for a different run-record location and `--output-dir` for a different
report parent folder. These paths are relative to your current directory. Reports
cannot be written inside the generated experiment or the supplied runs folder.

If you move the project, supply the new experiment/run folder paths. The service
validates cases at their new location; saved absolute source paths are retained in
the original records for provenance.

The run records determine current tool outcomes. The `tool_status: not_run` values
inside the experiment snapshot describe the earlier generation step and are not
used as current execution outcomes.

## Read your EXP-BITFLIP-001 results

Your recorded Autopsy 4.23.1 attempts, using File Type Identification, contain:

| Case | Severity | Status | TP | FP | FN | Precision | Recall | F1 | F1 change |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| CONTROL | 0.0 | success | 200 | 0 | 0 | 1.0 | 1.0 | 1.0 | 0.0 |
| M001 | 0.1 | success | 180 | 20 | 20 | 0.9 | 0.9 | 0.9 | -0.1 |
| M002 | 0.2 | success | 160 | 40 | 40 | 0.8 | 0.8 | 0.8 | -0.2 |
| M003 | 0.4 | success | 120 | 80 | 80 | 0.6 | 0.6 | 0.6 | -0.4 |

The F1 differences are score units: -0.2 is a decrease from 1.0 to 0.8.
Your actual Autopsy execution times were not recorded; report-generation time and
run-recording time are separate timestamps and are not substituted for them.

The bitflip plugin deliberately changes title values while preserving database
readability. Your 200-row exports therefore contain changed fields. Under the
current exact-match evaluator, a changed record counts as one FP and one FN.
The 40 FN in M002 do **not** establish that 40 rows disappeared from the export.
This initial exercise demonstrates the working comparison workflow and field
fidelity against original truth. One seed, one demo schema and one tool do not
establish general forensic recovery performance.

## Implementation map and verification

| File | Responsibility |
|---|---|
| `src/synthdfbench/report_models.py` | Defines the report, group and row contracts |
| `src/synthdfbench/reports.py` | Validates inputs, groups attempts, matches controls and writes all formats |
| `src/synthdfbench/cli.py` | Exposes `report-experiment` |
| `schemas/experiment_report.schema.json` | Publishes the JSON structure for integrations |
| `tests/test_reports.py` | Tests comparisons, failures, missing data, repeated attempts and file protection |

```cmd
python -m unittest discover -s tests -v
```

The tests use temporary generated cases and fixture exports, not Autopsy itself.
For the research project, the next substantive step is to choose a realistic
artifact profile and testable recovery question, then add repeated seeds and
other tool configurations using the same recording/reporting workflow.
