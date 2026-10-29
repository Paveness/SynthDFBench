# Clean Chrome history extraction: CHROME-URLS-EXTRACTION-001

This test asks whether Autopsy's SQLite viewer can export every active row of
an intact, synthetic Chrome-style **urls** table while preserving the ID, URL,
title, visit count and last visit time. The default input has **100 URL records**.
The expected perfect score is **TP 100, FP 0, FN 0; precision, recall and F1 1.0**,
conditional on a correct complete export. These are expected values, not an
observed Autopsy result.

The existing Chrome generator also creates a visits table. Ground truth and
scoring contain one record per **urls** row, not one per visit. This procedure
tests active table extraction and CSV output. It does not establish browser
ingest, deleted-record recovery, corruption recovery or general Chrome support.
This is a project-defined experiment, not NIST CFTT certification.

## 1. Generate and prepare a fresh baseline

**Purpose:** establish an intact input and independent expected answers before
running the external tool.

From the repository root with its virtual environment activated:

~~~cmd
python -m synthdfbench experiment --config examples/chrome-extraction.toml --clean-only --experiment-id EXP-CHROME-EXTRACT-001
python -m synthdfbench validate-experiment experiments/EXP-CHROME-EXTRACT-001
python examples/prepare_chrome_extraction.py experiments/EXP-CHROME-EXTRACT-001 --results-root results
~~~

If this experiment was already prepared for you, use it without regenerating.
For another instance use a fresh valid experiment ID consistently throughout
this guide. Generation and preparation refuse to replace existing destinations.
The helper requires the entire **results/<experiment-ID>** directory to be absent;
it does not merge references into an existing result directory. Keep earlier
runs and select a fresh experiment ID instead. Generation needs the project's
optional member3 dependency; see the README installation instructions.

The recipe uses seed **12345**, generator **sqlite-chrome-history**, **100**
records, severity **0**, **noop**, and **zip-bundle**, in extraction mode. It
creates exactly one case, **CASE-CHROME-EXTRACT-001-CONTROL**. The submitted
**artifacts/mutated** database is an unchanged copy of **artifacts/clean**.
Validation checks their hashes and empty mutation changes.

Preparation validates the experiment and case, then reads expected values only
from **ground_truth.json**. It independently opens the submitted SQLite database
read-only, checks integrity and compares all five scored columns with that truth.
A mismatch stops preparation without altering the experiment. It then publishes:

~~~text
results/EXP-CHROME-EXTRACT-001/reference/expected.json
results/EXP-CHROME-EXTRACT-001/autopsy/csv/             (empty)
~~~

The JSON is explicitly reference material: it contains every expected record,
independently calculated raw Chrome timestamps, actual row count, evaluator
mapping, expected metrics and source hashes. It is not an export from Autopsy.
Preparation creates no CSV, tool run, score or report. Keep the reference outside
the evidence submitted to Autopsy.

The helper also supports other explicitly configured positive record counts.
Its reference count and expected perfect metrics follow that configured count;
all **100**-row examples here refer to the supplied recipe.

## 2. Add the submitted database to a separate Autopsy case

**Purpose:** isolate the external observation and record exactly what was tested.

1. Open Autopsy and record the installed version.
2. Create a new case, for example **SDFB-CHROME-EXTRACT-001**, storing its working
   files outside the generated experiment and reference directories.
3. Add a **Logical Files** data source containing only this submitted database:

~~~text
experiments/EXP-CHROME-EXTRACT-001/cases/CASE-CHROME-EXTRACT-001-CONTROL/artifacts/mutated/history.sqlite
~~~

Use the dashboard case inspector to locate this file. Do not add the whole
project, ground truth or the reference directory. The evidence ZIP contains the
SQLite artifact for transport; this procedure submits the database directly.
The ZIP is not a disk image.

4. Enable **File Type Identification** only; record the module selection.
5. Wait for ingest to finish and record whether SQLite is identified and whether
   any errors occurred. Identification alone is not an extraction pass.

## 3. Export the complete urls table

**Purpose:** obtain the actual tool output for the defined table task.

1. Select **history.sqlite** in the data-source file tree/list.
2. In the lower content viewer choose **Application**, then its SQLite viewer.
3. Select **urls**, not visits or a web-history results table.
4. Inspect table availability and displayed rows; record the actual observation.
5. Use the SQLite viewer's CSV export action to export the **complete table**,
   retaining its original column headers and raw integer **last_visit_time**.
6. Save the untouched export as:

~~~text
results/EXP-CHROME-EXTRACT-001/autopsy/csv/CONTROL.csv
~~~

Check whether Autopsy appended .csv automatically. Expected table headers are:

~~~text
id,url,title,visit_count,typed_count,last_visit_time,hidden
~~~

Column and row order may vary. The evaluator ignores typed_count and hidden;
all other named columns are required. Preserve case and whitespace in text.
Inspect the raw CSV with a text editor if needed. Opening and saving through a
spreadsheet can change timestamps, encoding or IDs, so keep the raw export.

Autopsy documents SQLite table browsing and CSV export in the
[Application content viewer, user guide 4.23.0](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html).
That is adjacent to 4.23.1; record your actual version and any differing UI labels.
The procedure is for the SQLite viewer, rather than browser-history ingest.

## 4. Understand the mapping before scoring

**Purpose:** compare the same identities, fields and time instants on both sides.

Select **generic-csv** and load the complete JSON from
**examples/chrome-extraction-options.json** into the evaluator options:

| Semantic truth field | Raw urls column | Comparison |
|---|---|---|
| record_id | id | Exact text identity |
| url | url | Exact text, including case and whitespace |
| title | title | Exact text, including case and whitespace |
| visit_count | visit_count | Integer value |
| timestamp | last_visit_time | UTC instant after declared conversion |

The synthetic record ID corresponds to **urls.id**. It is not an Autopsy artifact
ID or visits.id. Matching uses record_id and compares all four remaining fields.
No URL-only partial comparison is used.

Chrome time represents microseconds since **1601-01-01 00:00:00 UTC**; see
[Chromium's time definition](https://chromium.googlesource.com/chromium/src/+/refs/heads/main/base/time/time.h).
Semantic truth stores ISO text with implicit UTC. The mapping explicitly sets
truth_format=iso8601, result_format=chrome_us and naive_timezone=UTC.
The helper's independent integer conversion checks this relationship before the
test. The evaluator applies the already existing timestamp normalization when
scoring the actual CSV. Do not substitute a displayed local-time string for the
raw integer column.

With duplicate_policy=count-fp, each expected ID contributes at most one TP.
Every surplus output row counts as FP. A known ID with any wrong compared field
counts as one FP and one FN. For the default 100 records:

| Actual export | TP | FP | FN |
|---|---:|---:|---:|
| Complete and correct, any row order | 100 | 0 | 0 |
| One expected row missing | 99 | 0 | 1 |
| One title, count or timestamp wrong | 99 | 1 | 1 |
| One extra duplicate or unknown row | 100 | 1 | 0 |

Missing/duplicate headers or malformed timestamps are parsing/input errors.
Investigate input selection, table selection, raw export and mapping before
attributing a discrepancy to Autopsy.

## 5. Record the real attempt in the dashboard

**Purpose:** preserve actual tool settings, execution outcome and exported bytes
separately from accuracy.

Open the dashboard, select this experiment and control, and choose
**Record tool run**:

| Field | Enter |
|---|---|
| Input | Artifact |
| Tool name/version | Autopsy and the actual installed version |
| Enabled ingest modules | File Type Identification |
| Outcome | The actual success, partial or failed outcome |
| Performed at | Actual test time, or blank if unknown |
| Export | The untouched CONTROL.csv just produced |
| Evaluator | generic-csv |
| Evaluator options | Load/paste examples/chrome-extraction-options.json |
| Notes | SQLite identification, selected urls table, observed row count, errors and export behavior |

Keep **Create derived CSV for Autopsy SQLite title-quote issue** **off**. That
existing repair supports a different fixed fixture and is not applicable to this
Chrome table's seven-column export.

Save the run under a fresh or automatically generated run ID. Execution success
means the action completed; the score measures whether the output values match.
If export fails completely, record the failure and error without a CSV or numeric
score. Do not create a placeholder file. A genuine header-only export can be
scored as an empty result; that differs from having no export.

If the raw export cannot be parsed, retain it and save the attempt without a
score using the form's offered path. Record the parser/export incompatibility.
Do not edit the raw file or ground truth, or weaken the mapping to force a pass.
Screenshots and logs can preserve additional observations.

For CLI evaluation of an actual export, the equivalent existing service is:

~~~cmd
python -m synthdfbench evaluate experiments/EXP-CHROME-EXTRACT-001/cases/CASE-CHROME-EXTRACT-001-CONTROL --results results/EXP-CHROME-EXTRACT-001/autopsy/csv/CONTROL.csv --evaluator generic-csv --evaluator-options examples/chrome-extraction-options.json
~~~

This saves an evaluation, not a tool-run observation; use the recording form to
capture the version, settings and outcome.

## 6. Save and interpret the report

**Purpose:** retain a reviewable snapshot linked to the actual attempt.

Choose **Generate report**, select Autopsy and save a new snapshot. Keep the
generated experiment, reference JSON, raw CSV, tool-run record, screenshots/logs,
and saved report. The normal report services retain the scores and execution
outcomes; this example adds no special GUI task preset or PASS/FAIL contract.
F1 change from control is absent for this single-control extraction experiment.

A perfect observed score supports only the tested version, settings, input and
manual SQLite-viewer procedure preserving these active URL rows. Automated
synthetic CSV tests verify the benchmark machinery; they do not constitute an
Autopsy run. No cross-platform reproducibility or wider recovery claim follows.
