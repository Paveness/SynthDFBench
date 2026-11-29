# First SQLite extraction test: SQLITE-ACTIVE-ROWS-001

This is a defined test of active SQLite table extraction. It asks:
**Can Autopsy's SQLite viewer export all 12 supplied records, preserving every
declared value?** The supplied database is intact. Expected answers describe what
is actually in that database.

This makes the conclusion different from the earlier title-bitflip exercise:
there, changed evidence was compared with its original values. A lower score
could reflect faithfully exported changed titles. Here, a discrepancy means the
export does not match the unchanged input. Investigate the input selection,
export procedure and evaluator before attributing a discrepancy to Autopsy.

## What we built and why

1. **A small fixed fixture.** The generator declares 12 records before creating
   SQLite. It checks SQLite integrity and reads all rows back against those
   declared values. This checks that the input really contains the expected
   answers. The fixed fixture deliberately ignores the seed; generating it with
   ten seeds does not create ten independent scenarios.
2. **A clean-only experiment.** Extraction mode uses the noop mutator and contains
   one unchanged control. No damage is needed to establish an extraction baseline.
   The pipeline still records paths, plugin versions, hashes and ground truth.
   Its historical `artifacts/mutated` folder holds the submitted copy; in this
   experiment that copy is byte-identical to `artifacts/clean`.
3. **A task-specific evaluator.** `sqlite-extraction-csv` checks identity and all
   four remaining fields. It does not let scoring options silently weaken the
   test. Row order is irrelevant; missing, extra, duplicate and altered records
   prevent a pass. Required column names are listed below. Extra export columns
   are ignored. Text values are exact, with no trimming or timezone conversion;
   the SQLite integer is compared using its canonical decimal representation.
4. **A GUI route through the existing services.** Create experiment has a SQLite
   extraction preset. The overview shows the task and expected result. Record
   tool run preselects this evaluator. Generate report preserves the task outcome.
   Core services own generation, checks and scoring; forms only collect inputs.
5. **Checks of the checker.** Automated tests cover the intact fixture, reordered
   correct output, missing rows, wrong values, extra rows, duplicate IDs, empty
   exports, malformed headers and significant text. Synthetic exports used by
   these tests are not Autopsy observations.

The literal specification is in `src/synthdfbench/plugins/sqlite_extraction.py`.
A reviewable copy is in `examples/sqlite-extraction-expected.json`.
A test checks that this published copy matches the declared fixture. These
answers are kept outside the evidence ZIP and are not supplied to Autopsy.

## Scope and answer key

- Experiment for this walkthrough: **EXP-SQLITE-EXTRACT-001**
- Case: **CASE-SQLITE-EXTRACT-001-CONTROL**
- Task: **SQLITE-ACTIVE-ROWS-001**
- Table: **extraction_records**
- Columns: **record_id, url, title, visit_count, visited_at**
- Rows: **12**
- Expected result: **TP 12; FP 0; FN 0; precision 1; recall 1; F1 1; PASS**

The paths below use that example ID. If you choose another ID or leave it
blank for an automatic one, carry the saved ID through the entire examination.
Use its control from **Cases & results**. For an experiment named
`EXP-<suffix>` the control is `CASE-<suffix>-CONTROL`, and its exports go under
`results/<experiment-id>/autopsy/csv/`.

| Record ID | Feature being checked | Important value |
|---|---|---|
| 0001 | Ordinary row, leading-zero text ID | ID must stay 0001 |
| 0002 | Comma in a field | News, weather and travel |
| 0003 | Quotes inside text | He said "hello" |
| 0004 | Accented text | Café déjà vu |
| 0005 | Non-Latin text | 中文 日本語 |
| 0006 | Empty text and integer zero | Empty title; visit_count 0 |
| 0007 | Significant surrounding spaces | Title has two spaces before and after Keep these spaces |
| 0008 | Repeated URL, distinct record | First visit |
| 0009 | Same URL as 0008 | Later visit; both records must remain |
| 0010 | URL punctuation and encoded characters | https://example.test/search?q=a%2Bb&lang=en |
| 0011 | Large integer | visit_count 2147483647 |
| 0012 | Combined text features | Résumé, "quoted" 中文 |

The JSON answer key contains every value, including all URLs and timestamps.
Empty text is not SQL NULL. Timestamps here are literal UTC text strings.
This task does not test SQL NULL, BLOBs, deleted records, damaged pages, WAL
recovery, browser-history interpretation, time conversion or automated ingest
artifact extraction. It uses a synthetic table, not a Chrome History schema.
It is a project-defined test, not a NIST CFTT dataset or certification.

## Step 1 — Generate or open the test

**Purpose:** establish an intact, validated input and its predeclared answers.

If EXP-SQLITE-EXTRACT-001 has already been generated for you, open it in the
dashboard. Do not generate over it.

For another instance:
1. Choose **Create experiment**.
2. Experiment type: **SQLite active-row extraction · 12 known rows**.
3. Use **EXP-SQLITE-EXTRACT-001** if it is available. To repeat the test, enter a
   fresh ID or leave it blank and use the ID shown after generation.
4. Choose **Generate experiment**. The seed, recipe and damage controls are
   disabled/hidden because this preset has fixed data and no corruption.
5. Open the completed experiment. Confirm one unchanged case, 12 expected records,
   and successful input validation. A score is not present yet.

The CLI can generate the same experiment. Use PowerShell from the repository
root. Set `$experimentId` to the ID you are using and skip the generation
command if the experiment already exists.

```powershell
$experimentId = 'EXP-SQLITE-EXTRACT-001'
$experiment = "experiments\$experimentId"
$caseId = "CASE-$($experimentId.Substring(4))-CONTROL"
$exportDir = "results\$experimentId\autopsy\csv"
.\.venv\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-extraction.toml --clean-only --experiment-id $experimentId
.\.venv\Scripts\python.exe -m synthdfbench validate-experiment $experiment
New-Item -ItemType Directory -Force -Path $exportDir | Out-Null
Resolve-Path -LiteralPath "$experiment\cases\$caseId\artifacts\mutated\extraction.sqlite"
```

Input validation verifies our files. It does not prove that Autopsy can export
them; that is the external test below.

## Step 2 — Create a separate Autopsy case

**Purpose:** keep this observation separate from earlier BITFLIP results.

1. Open Autopsy and record the version shown by your installation.
2. Create a new Autopsy case named for the control you will examine, for example
   **SDFB-EXP-SQLITE-EXTRACT-001-CONTROL**.
3. Store Autopsy's working case in a separate folder outside the generated
   evidence and results.
4. Add a data source of type **Logical Files**.
5. Add only this database from the SynthDFBench project:

```text
experiments/EXP-SQLITE-EXTRACT-001/cases/CASE-SQLITE-EXTRACT-001-CONTROL/artifacts/mutated/extraction.sqlite
```

Use **Artifact input** → **Open containing folder** in the selected control to
locate its exact file, including when using a fresh or automatic ID. Do not add the whole
SynthDFBench folder, its answer key, or a previous experiment. The ZIP is a
transport bundle, not a disk image; this procedure submits the database file.

## Step 3 — Run the chosen ingest settings

**Purpose:** make the test procedure reproducible.

Enable **File Type Identification** and record that exact module selection.
For this first procedure, leave other ingest modules off. Wait for ingest to
finish. Record whether the file appears and whether it is identified as SQLite
(for example application/x-sqlite3). Identification alone is not an extraction
pass.

This experiment exercises the SQLite content viewer. It does not require a
Chrome/web-history ingest result, because the table has a custom schema.

## Step 4 — Open and export the actual database table

**Purpose:** obtain output produced by Autopsy for the task being measured.

1. Select **extraction.sqlite** in the data-source file tree/list.
2. In the lower content viewer, choose **Application**.
3. Select **extraction_records** from its table selector.
4. Check that all 12 records are accessible and note any rendering problems.
5. Use the SQLite viewer's **Export CSV** action to export the complete table.
   Do not use an upper file-list or web-history results export.
6. Save the unedited export in the selected experiment's export folder. Use
   this path for the example:

```text
results/EXP-SQLITE-EXTRACT-001/autopsy/csv/CONTROL.csv
```

Create the folder if needed. In PowerShell use `$exportDir` from step 1 to
locate it for any chosen ID. Use a fresh filename for a repeat. Autopsy may
append `.csv` automatically.

The header should contain all five declared column names. A text editor can
inspect the export. Avoid opening and saving it through Excel: that can change
leading-zero IDs or encoding. Keep the raw export as evidence of what Autopsy
produced. CSV quoting of commas and quote characters is normal; the evaluator
compares parsed values, not raw quote punctuation.

Autopsy documents SQLite browsing and CSV export in the **Application** content
viewer: [official Content Viewer guide, version 4.23.0](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html).
This is the adjacent documented version to the user's 4.23.1 installation;
minor labels may differ.

## Step 5 — Record the attempt and score its export

**Purpose:** connect the observation, input, tool settings and actual output.

In SynthDFBench select the experiment and case, then **Record tool run**:

| Field | Enter |
|---|---|
| Case | The same control you examined, e.g. CASE-SQLITE-EXTRACT-001-CONTROL |
| Input used | Artifact file |
| Tool name | Autopsy |
| Tool version | Actual installed version, e.g. 4.23.1 |
| Enabled ingest modules | File Type Identification |
| Observed outcome | Completed if export finished, Partial if limited, Failed if there is no usable export |
| When the tool was run | Actual test time, or blank if unknown |
| Exported results file | The original CSV that Autopsy produced for this control |
| Evaluate this export | sqlite-extraction-csv (preselected) |
| Evaluator options | {} |
| Notes | SQLite identification, table availability, observed row count, displayed text, export behavior and errors |

A useful observation format is:
`SQLite identified: yes/no; table listed: yes/no; displayed rows: [observed count];
CSV exported: yes/no; visible text issues/errors: [actual observations].`
Do not fill in expected results as if observed.

Choose **Save tool run**. A completed export can still fail the extraction test:
the run status describes execution, whereas PASS/FAIL describes output accuracy.
Each new attempt should have a new run ID (or an automatically generated one).

If the tool cannot open the table or export at all, record **Failed**, the exact
error and screenshots/logs; do not manufacture a header-only CSV. No export means
no numeric score. A genuine exported header-only table is different: it has zero
recovered records and can be scored against the 12 expected records.

If CSV parsing fails (wrong table, header or encoding), preserve the original.
The form offers saving without a score while the incompatibility is investigated.
Do not edit ground truth or weaken comparisons to force a pass.

### Autopsy SQLite title-quote export issue

Autopsy 4.23.1 may write literal quotation marks inside a quoted title without
doubling them. A field such as `"He said "hello""` is therefore not strict CSV.
When this specific issue occurs, keep the original export unchanged and use the
explicit **Create derived CSV for Autopsy SQLite title-quote issue** checkbox.

**Purpose:** preserve two distinct facts. The raw Autopsy export has a CSV
serialization limitation; a separately hashed derivative can still measure
whether the exported field values match the independent answer key.

1. Set the outcome to **Partial — export available with limitations** and record
   the quote-escaping limitation.
2. Upload the original raw CSV as the export.
3. Select **sqlite-extraction-csv** and enable the title-quote derivative.
4. Save the run. The framework archives the raw bytes under `exports/`, writes
   the derivative under `derived/`, records every inserted quote and both
   hashes, then evaluates only the derivative.
5. Read the run/report qualification. A PASS means **derived CSV values passed**;
   it does not mean the raw file was valid CSV.

The profile accepts only this test's exact five-column, fully quoted, one-record-
per-line shape. It rejects ambiguous delimiters, mixed quote escaping, malformed
other fields, invalid UTF-8 and an already valid CSV. It never reads ground truth
to decide what to insert. Run validation replays the transformation from the
archived raw bytes.

## Step 6 — Interpret the observed result

**Purpose:** distinguish extraction accuracy from tool execution and input checks.

A pass on the raw CSV or its normalized derivative requires all 12 unique
records with all declared values correct. That means TP=12, FP=0, FN=0 and
precision=recall=F1=1. Row order does not matter.

- Missing one row: TP11, FP0, FN1.
- One changed field in one record: TP11, FP1, FN1 under this exact-record policy.
- An extra copy of a correct row: TP12, FP1, FN0.
- Export exception: failed attempt, no numeric score.
- Export succeeded but some text is changed: execution success, extraction FAIL.

Open **Evaluation diagnostics** to inspect missing, extra and mismatched records.
Check input path, selected table, raw file encoding and export process before
describing a failure as a tool defect. Do not silently replace an earlier attempt.

`sqlite-extraction-csv` 1.0.1 checks CSV quoting before comparing fields. Quotation
marks inside a value must appear as doubled quotes within a quoted field. The
same check applies when attaching a precomputed fixed-task evaluation to a new
run. A saved 1.0.0 pass establishes field agreement under the older CSV parser.

A raw strict-CSV pass supports only this claim: *this Autopsy version, settings
and manual SQLite-viewer procedure produced a valid export preserving these 12
known active records*. If the quote profile was used, narrow the claim to:
*after the recorded quote-only CSV derivation, the exported values matched these
12 known active records*. It does not establish universal SQLite support or
deleted-data recovery.

## Step 7 — Generate and keep the report

**Purpose:** preserve an auditable result suitable for the project write-up.

Open **Saved reports** → **Generate report** for that same experiment. Keep its
control selected, choose Autopsy (or all recorded tools) and save a new
snapshot. The dashboard shows the task outcome with the scores. Markdown and JSON
retain the test details; CSV contains the standard metric rows. F1 change from
control is blank because this is a clean extraction test, not a damage comparison.
Use **Read report** to reopen and verify the snapshot. Its files are under
`results/<experiment-id>/reports/<report-id>/`.

Keep:
- Generated experiment and case metadata, hashes and ground truth.
- Raw Autopsy CSV.
- Recorded tool attempt, including version, settings, time, notes and errors.
- Screenshot of the selected table and any error.
- Saved combined report.

Do not claim an Autopsy result until you have actually performed and recorded
these steps. Framework automated tests establish that the test machinery behaves
as specified; the external attempt establishes Autopsy's observed behavior.

## Implementation map and compatibility

| File | Responsibility |
|---|---|
| plugins/sqlite_extraction.py | Fixed data, input readback, task definition and exact extraction evaluator |
| experiment_models.py / experiments.py | Explicit extraction/corruption modes and validated publication |
| evaluation.py | Require this fixture and unchanged input before scoring |
| dashboard_creation.py / dashboard_assets/creation.js | Preset routed through the existing experiment runner |
| dashboard_data.py / dashboard_assets/app.js | Verified task metadata, expected values and recorded outcome |
| dashboard_assets/recording.js | Preselect the appropriate evaluator |
| reports.py / report_models.py | Preserve the extraction result without a damage comparison |
| tests/test_sqlite_extraction.py | Positive, negative and workflow regression checks |

Existing corruption manifests without a mode still load as corruption. New
extraction manifests contain `mode: extraction` and exactly one control; new
corruption manifests explicitly contain `mode: corruption`. This code retains
the existing schema_version 1.0 convention, but older strict readers cannot read
these new fields/modes. Team members must update the core and checked-in schemas
together. Existing saved data is not rewritten.

