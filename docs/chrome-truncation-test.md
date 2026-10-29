# Chrome history: control and one truncated database

This exercise asks whether Autopsy's manual SQLite viewer can export the active
**urls** table from an intact synthetic Chrome-style database and from a copy
with physical tail pages removed. Test the control first, then the damaged case.
The generator creates **100 URL records** and a visits table; scoring uses one
record per **urls** row, not one per visit.

The control's expected correct result is **TP 100, FP 0, FN 0; precision, recall
and F1 1.0**, conditional on an actual complete, correct export. The damaged
case's readability and score must be observed. This guide contains no Autopsy
result, elapsed time, export or score from either case.

## 1. Locate or generate the paired inputs

**Purpose:** start both tool attempts with the same original evidence and known
answers, changing only the requested physical truncation.

Run commands from the repository root with its virtual environment activated:

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench
~~~

If the experiment has already been prepared, keep it and skip generation. To
create it for the first time, use the existing CLI:

~~~cmd
python -m synthdfbench experiment --config examples/chrome-truncation.toml --severities 0.1 --experiment-id EXP-CHROME-TRUNCATE-001
python -m synthdfbench validate-experiment experiments/EXP-CHROME-TRUNCATE-001
~~~

If the environment is not activated, replace **python** with
**.venv\Scripts\python.exe**. Generation requires the optional member3 dependency
described in the README. Existing IDs are protected from replacement. For a new
repeat, choose a fresh experiment ID and update every case/results path below.

The recipe uses root seed **12345**, **sqlite-chrome-history**, **records=100**,
**member3-database-truncation** and **zip-bundle**. The experiment command uses
corruption mode and automatically adds severity **0** to the requested **0.1**.
It produces these two cases:

| Label | Case ID | Severity | Submitted file relative to that case |
|---|---|---:|---|
| CONTROL | CASE-CHROME-TRUNCATE-001-CONTROL | 0 | artifacts/mutated/history.sqlite |
| M001 | CASE-CHROME-TRUNCATE-001-M001 | 0.1 | artifacts/mutated/history.sqlite |

The clean database bytes and semantic ground truth must match across both cases.
The control's mutated file is an exact copy of its clean file, with no changes.
Each case retains **ground_truth.json**, **mutation.json**, **manifest.json**,
checksums, its clean/mutated artifacts and **evidence/evidence.zip**.

The prepared destination for this exercise is:

~~~text
results/EXP-CHROME-TRUNCATE-001/reference/preparation-summary.json
results/EXP-CHROME-TRUNCATE-001/autopsy/csv/              (empty before testing)
~~~

The preparation summary describes the inputs and verified mutation; it is
reference material, not a tool observation. Preparation creates no CONTROL.csv,
M001.csv, tool-run record, evaluation or report. Those CSV names below are future
destinations for genuine exports. Keep all reference material outside Autopsy's
submitted data source.

## 2. Understand and verify the damage

**Purpose:** distinguish a documented physical change from an assumed percentage
of missing records.

This Member 3 operator removes **floor(severity × (original page count − 1))**
whole pages from the file's end. Page 1 and every retained byte stay unchanged,
including the original SQLite header. Severity **0.1** is a fraction of eligible
physical pages, rounded down; it does not mean 10 missing URL rows or 10% recall
loss. Small databases can round down to zero removed pages.

For the prepared **EXP-CHROME-TRUNCATE-001**, generation and preparation verified
the supplied fixture's geometry: **20 pages of 4096 bytes** before damage.
**floor(0.1 × 19) = 1 page** was removed, so CONTROL is **81920 bytes** and M001 is
**77824 bytes (19 physical pages)**. The removed zero-based byte range is
**[77824, 81920)**, and effective severity is **1/19** (about 0.05263). These are
input-preparation facts, not Autopsy observations. For a fresh repeat, treat
this geometry as an expectation conditional on the generated files; verify it
again. The preparation summary and **mutation.json** retain this experiment's
actual page size/count, removed range, removed-tail hash and before/after hashes.

Verification should confirm that M001 is exactly the retained prefix of its
clean database and that the logged removed-tail hash matches the original tail.
The ZIP must contain only the submitted mutated artifact, with identical bytes;
it is a transport container, not a disk image. Package validation checks the
recorded files, links, deliberate mutation and hashes. It does not certify that
the damaged SQLite database passes integrity checks or remains queryable.
The experiment runner rejects a positive severity that produces unchanged bytes.

The original 100-record truth is retained as the comparison target. That does
not assert that every destroyed value is physically recoverable. Never repair
the database/header or alter truth to make this experiment open or score better.

## 3. Test the control in Autopsy

**Purpose:** establish whether the selected tool version and procedure can
complete the task on the intact input before interpreting the damaged result.

1. Open Autopsy and record its actual installed version. Use **4.23.1** in a run
   record only if that is the version you actually tested.
2. Create a separate Autopsy case, for example **SDFB-CHROME-TRUNCATE-CONTROL**.
   Store its working files outside the generated experiment, evidence and
   reference directories.
3. Add a **Logical Files** data source containing only this submitted file:

~~~text
experiments/EXP-CHROME-TRUNCATE-001/cases/CASE-CHROME-TRUNCATE-001-CONTROL/artifacts/mutated/history.sqlite
~~~

4. Enable **File Type Identification** only, and record that exact module
   selection. Wait for ingest to finish. Record SQLite identification and any
   warnings/errors; identifying a file alone is not a successful table export.
5. Select **history.sqlite** in the data-source tree/list. In the lower content
   viewer select **Application**, then the SQLite viewer and the **urls** table.
6. Record whether the table opens, the displayed row count, any errors and
   whether the viewer appears to limit the rows it shows or exports.
7. Use the viewer's CSV export action to export the **complete urls table** with
   original headers and raw integer **last_visit_time**. Save the untouched file:

~~~text
results/EXP-CHROME-TRUNCATE-001/autopsy/csv/CONTROL.csv
~~~

Check whether Autopsy added the .csv extension automatically. Keep the raw
export bytes. Avoid opening and saving through a spreadsheet, which can change
IDs, encoding or large timestamp integers. Expected table headers are:

~~~text
id,url,title,visit_count,typed_count,last_visit_time,hidden
~~~

Column/row order may vary; **typed_count** and **hidden** are not scored. Do not
export visits or an Autopsy web-history results table for this task. Do not add
the whole repository, clean directory, ground truth or reference directory as a
data source.

Autopsy's official [Application content-viewer documentation for 4.23.0](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html)
describes SQLite table browsing and CSV export. It is the adjacent documentation
version, not proof of the installed 4.23.1 interface; record any different labels
or behavior you encounter.

## 4. Repeat the same procedure for M001

**Purpose:** change the submitted database while keeping the test conditions
comparable.

Create a second Autopsy case, for example **SDFB-CHROME-TRUNCATE-M001**, outside
the generated inputs. Repeat the preceding steps with only this Logical File:

~~~text
experiments/EXP-CHROME-TRUNCATE-001/cases/CASE-CHROME-TRUNCATE-001-M001/artifacts/mutated/history.sqlite
~~~

Use the same actual Autopsy version, **File Type Identification** module
selection, Application SQLite viewer, **urls** table and complete raw CSV
procedure. If an export is produced, keep its original bytes at:

~~~text
results/EXP-CHROME-TRUNCATE-001/autopsy/csv/M001.csv
~~~

Record the actual table access, row count, errors and export behavior again. A
SQLite error or inability to export is a possible observation for intentional
truncation. Do not create M001.csv if no export exists. Record actual attempt
times, or leave them unknown; do not invent durations. If settings had to change,
record the change and treat that attempt separately from the direct comparison.

## 5. Load the complete evaluator options in the right order

**Purpose:** compare the same record identities, values and UTC instants for
both exports.

Start the dashboard from the repository root:

~~~cmd
python -m synthdfbench dashboard
~~~

Select **EXP-CHROME-TRUNCATE-001**, then the appropriate case under
**Cases & results**, and choose **Record tool run**. For each parseable export:

1. Select evaluator **generic-csv first**.
2. Expand **Evaluator settings and column mapping**.
3. Load **examples/chrome-extraction-options.json**, or paste its complete JSON
   below. **Changing the evaluator resets the options**, so reload this file if
   you change the selection.
4. Check that all mappings are present before saving. Keep **Create derived CSV
   for Autopsy SQLite title-quote issue** **off**; its narrow fixture repair does
   not apply to this seven-column Chrome export.

~~~json
{
  "column_map": {
    "record_id": "id",
    "url": "url",
    "title": "title",
    "visit_count": "visit_count",
    "timestamp": "last_visit_time"
  },
  "match_fields": ["record_id"],
  "compare_fields": ["url", "title", "visit_count", "timestamp"],
  "timestamp_fields": {
    "timestamp": {
      "truth_format": "iso8601",
      "result_format": "chrome_us",
      "naive_timezone": "UTC"
    }
  },
  "field_types": {"visit_count": "integer"},
  "duplicate_policy": "count-fp"
}
~~~

**record_id** matches **urls.id**, not visits.id or an Autopsy artifact ID. The
comparison then checks URL and title text exactly, visit_count as an integer,
and last_visit_time as a UTC instant. Chromium defines its time representation
as [microseconds since 1601-01-01 00:00:00 UTC](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/base/time/time.h).
The declared mapping converts that raw **chrome_us** value to the semantic
truth's **iso8601** time and explicitly interprets its timezone as UTC. Do not
replace the raw integer with a displayed local-time string.

Every expected ID contributes at most one TP. With **count-fp**, surplus rows
count as FP; a known ID with a wrong compared field contributes one FP and one
FN. An absent expected ID contributes FN. A genuine valid header-only export
can be evaluated as an empty result; it is different from having no export.

## 6. Record each actual outcome

**Purpose:** preserve external execution evidence separately from accuracy.

In each case's recording form, enter the actual **Tool name** (Autopsy), known
**version**, **Enabled ingest modules** (File Type Identification), and choose
**Artifact file** as the input. Use the same known version, module list and any
additional settings for both cases when those are the conditions you used.
Unknown version/settings remain unknown; copying invented values prevents a
meaningful comparison.

Select CONTROL.csv for the control and M001.csv for M001 only if those genuine
exports exist. Enter the actual test time, or leave **Performed at** blank if
unknown. Put table access, displayed/exported row counts, warnings, errors and
export behavior in notes. Attach screenshots/logs as available. Leave **Run ID**
blank for a fresh automatic ID, then save and inspect the recorded attempt.

| Actual observation | Outcome and recording action |
|---|---|
| Complete usable export | **Completed** (stored as **success**). Select generic-csv, load the full mapping and evaluate. Completion does not imply correct values. |
| A genuine limited export | **Partial**, with the actual limitation/error. Preserve it and evaluate only if parseable under the declared mapping. |
| No usable export | **Failed**, with the actual error and diagnostic attachments. Supply no results CSV and assign no numeric score. |
| Export exists but parsing/evaluation fails | Retain the original bytes and parser message. Select **Save without a score** and save the actual Completed/Partial attempt while investigating. A parser error alone does not establish an Autopsy execution failure. |

If evaluation fails during saving, no run is published by that submission.
Select **Save without a score** to preserve the export and observation, or fix a
genuine selection/options mistake and retry. Partial/Failed outcomes require a
limitation/error description. Do not edit raw CSV or ground truth, reduce the
compared fields, change timestamps or enable quote repair to force a score.

For optional CLI evaluation of a real export, use the same mapping:

~~~cmd
python -m synthdfbench evaluate experiments/EXP-CHROME-TRUNCATE-001/cases/CASE-CHROME-TRUNCATE-001-CONTROL --results results/EXP-CHROME-TRUNCATE-001/autopsy/csv/CONTROL.csv --evaluator generic-csv --evaluator-options examples/chrome-extraction-options.json
python -m synthdfbench evaluate experiments/EXP-CHROME-TRUNCATE-001/cases/CASE-CHROME-TRUNCATE-001-M001 --results results/EXP-CHROME-TRUNCATE-001/autopsy/csv/M001.csv --evaluator generic-csv --evaluator-options examples/chrome-extraction-options.json
~~~

Run a command only after the corresponding genuine export exists. These commands
save evaluations; use **Record tool run** to capture tool version, settings,
outcome and observations.

## 7. Generate and interpret a report after testing

**Purpose:** retain the two actual attempts and their comparison in a reviewable
snapshot.

After recording the attempts, choose **Generate report**, select Autopsy and
save a fresh report. The CLI equivalent is:

~~~cmd
python -m synthdfbench report-experiment experiments/EXP-CHROME-TRUNCATE-001 --tool Autopsy
~~~

Keep the experiment, preparation summary, raw exports that actually exist,
recorded attempts, screenshots/logs and saved report. For an F1 change from the
control, the report requires exactly one successful scored control and known
matching tool version, settings, input kind, evaluator version/options and
matching policy. Otherwise it explains why no comparable F1 change is available.

Investigate a control result below its conditional **100/0/0; F1=1** expectation
before attributing a damaged-case difference to truncation. M001 could export
all scored rows correctly, some rows, changed values, or nothing usable. An
observed F1 of 1 would show that this particular urls-table task survived this
particular damage under the recorded conditions. A failed export is a robustness
observation with no numeric accuracy score, not an invented zero-row CSV.

This is one synthetic active-row table/export experiment. It does not establish
deleted-record recovery, browser ingest performance, universal Chrome support,
cross-platform reproducibility or NIST CFTT compliance. Preserving the full
original truth does not prove recoverability of removed data.

To repeat this paired test with two additional dataset seeds, follow the
[Chrome truncation repeat walkthrough](chrome-truncation-repeats.md).
