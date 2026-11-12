# Chrome visits: control and partial-page overwrite

This test compares each original **visits** row with a raw SQLite table export.
The recipe generates **100 URL rows** and a variable number of individual visits.
On the documented preparation runtime (CPython 3.12.14, SQLite 3.53.1, Faker
40.40.0), seed 12345 produces **472 expected visits**. The expected count comes
from pre-insertion truth; check your own reference for other runtimes or recipes.
If every value is exported correctly, the conditional result is TP 472, FP 0,
FN 0, precision/recall/F1 1.0 for that runtime. This is not an observed result.

The `url` column in the visits table is an integer foreign key to `urls.id`, not
the URL text. This task checks all seven visit columns. It does not establish
that overwritten values are physically recoverable, nor does it assess deleted
record recovery or general browser history interpretation.

## 1. Generate and verify matching inputs

**Purpose:** establish an unchanged control and a reproducible corrupted copy.
From the repository root, with the project's environment and DBSTAT available:

```cmd
.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/chrome-visits-overwrite.toml --severities 0.25 --experiment-id EXP-CHROME-VISITS-OVERWRITE-001
.venv\Scripts\python.exe -m synthdfbench validate-experiment experiments/EXP-CHROME-VISITS-OVERWRITE-001
```

Generate only if this ID is fresh; use another ID for a repeat and adjust the
paths below. The runner creates CONTROL and M001 with identical clean inputs and
pre-mutation truth. The chosen mutator replaces one 64-byte window on each
selected eligible table-leaf page. Severity 0.25 is a fraction of eligible
pages, rounded down, **not** a percentage of lost visits. The logged pages,
windows, and actual changed byte counts are physical facts, not an accuracy
prediction. The validation does not require the intentionally damaged database
to open successfully.

## 2. Prepare the independent reference

**Purpose:** preserve expected answers before testing the tool, and verify the
input and overwrite without creating tool results.

```cmd
.venv\Scripts\python.exe examples/prepare_chrome_visits.py experiments/EXP-CHROME-VISITS-OVERWRITE-001 --results-root results
```

This requires a fresh result ID and refuses to replace existing results. It
checks both cases and their clean/CONTROL readback against pre-insertion truth,
checks ZIP membership and bytes, and reconstructs the actual overwrite from the
logged windows. It does not read damaged rows as an acceptance condition. The
result contains `reference/expected.json`, `reference/preparation-summary.json`,
and initially empty `autopsy/csv/` and `autopsy/observations/` directories.
The reference and preparation facts are not Autopsy observations or scores.

## 3. Test CONTROL in Autopsy

**Purpose:** check the tool and export procedure on known intact input first.

1. Create a fresh Autopsy case outside the experiment, evidence, and reference
   folders. Record the version actually used (for example 4.23.1 if confirmed).
2. Add a **Logical Files** data source containing only the CONTROL case's
   `artifacts/mutated/history.sqlite`. The control's mutated-stage file is an
   unchanged copy. Do not submit ground truth, reference files or the ZIP.
3. Use the intended **File Type Identification** ingest module, record the actual
   settings and any warnings or errors, and wait for ingest. File identification
   alone does not establish that the table can be opened or exported.
4. Select the SQLite file, open the **Application** content viewer, and select
   the **visits** table. Record actual table access, any visible/total row counts,
   limitations and errors. Export the complete table to a genuine UTF-8 CSV,
   preserving these raw columns:

   ```text
   id,url,visit_time,from_visit,transition,segment_id,visit_duration
   ```

5. Save the untouched export under `results/EXP-CHROME-VISITS-OVERWRITE-001/autopsy/csv/CONTROL.csv`.
   Check the actual exported row count; do not assume all displayed rows were
   exported. Avoid opening and saving the CSV in a spreadsheet, which can alter
   large integers. Keep screenshots and logs in `autopsy/observations/`.

The official [Autopsy 4.23 content viewer guide](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html)
describes browsing SQLite tables and exporting CSV. It is an adjacent-version
reference; record any differences in the installed interface.
The [Autopsy 4.23.1 SQLite viewer source](https://github.com/sleuthkit/autopsy/blob/autopsy-4.23.1/Core/src/org/sleuthkit/autopsy/contentviewers/SQLiteViewer.java)
reads the table for CSV export and renders a SQL null as a quoted empty field.
This describes that version's source, not a recorded run; check the actual file.

## 4. Test M001 separately

**Purpose:** change the input while keeping the actual test procedure comparable.
Create a second Autopsy case and repeat the recorded settings using only M001's
`artifacts/mutated/history.sqlite`. Save a genuine export as `autopsy/csv/M001.csv`
and save actual errors or screenshots. If no usable export exists, do not create
an empty replacement CSV. Preserve retries as separate attempts and document any
changed conditions. M001 may open and export correctly, export changed or
missing values, or fail; the outcome is measured, not assigned in advance.

## 5. Record each observation and score a usable export

**Purpose:** separate what happened during execution from agreement with the
original values. In the dashboard, open this experiment, choose the correct case
and **Record tool run**. Select **Artifact file** as input; enter the actual tool
version, settings, time if known, row counts and any warnings or errors. Attach
relevant logs or screenshots. For a usable export the form selects
**chrome-visits-csv** with `{}`; review it before saving. To test the built-in
Python method separately, choose **Run SQLite extraction** in the case inspector.
Review its active visits-table outcome, choose **Review and record**, and then
explicitly **Save tool run**. The original `visits.csv` and execution provenance
are prepared for the same evaluator. This is a separate observation from Autopsy;
see the [GUI SQLite extraction walkthrough](gui-sqlite-extraction.md).

The evaluator requires all seven listed headers. It compares the ID as exact
decimal text and the other values as integers. `visit_time` is Chrome microseconds
since 1601 UTC; `visit_duration` is microseconds. The declared null spellings are
an empty field and exact uppercase `NULL`; these are evaluation rules, not a
claim about what your Autopsy version exports. No float or timezone conversion
is performed. Row order does not matter; duplicate and unknown IDs count as
extra rows. A known ID with any changed field counts as one FP and one FN.

Record a genuinely limited export as **Partial** with its limitation. Record a
failure without usable export as **Failed** and leave it unscored. A valid CSV
with a header and zero rows can be scored as zero matches; it is different from
no export. If the CSV parser rejects an available file, preserve its original
bytes and the parser message, and choose **Save without a score** while
investigating. A parser error alone does not prove the external tool failed.

## 6. Compare and plan the next tests

**Purpose:** interpret genuine attempts without assuming corruption determines
the score. Once both actual attempts are recorded, generate a dashboard report.
Investigate any CONTROL mismatch in the selected input, export and settings
before attributing M001 differences to corruption. A score shows agreement with
the original generated information; it does not prove that damaged values were
recoverable, or by itself establish a tool defect. Failed attempts have N/A
metrics. Preserve the inputs, raw exports, observations, and retries.

For a broader study, specify additional seeds and corruption conditions before
running them, and repeat the same controls and recording procedure. Do not select
seeds for an expected lower score.
