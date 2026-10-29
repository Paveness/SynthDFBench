# Repeat the Chrome truncation test with two additional seeds

This walkthrough varies the generated history while keeping the extraction task,
generator, record count, corruption rule and Autopsy procedure fixed. Each seed
gets an intact CONTROL and a physically truncated M001. The task is to export
the active **urls** table through Autopsy's SQLite viewer.

| Experiment | Root seed | URL records before damage | Requested M001 severity |
|---|---:|---:|---:|
| EXP-CHROME-TRUNCATE-001 (earlier pair) | 12345 | 100 | 0.1 |
| EXP-CHROME-TRUNCATE-002 | 23456 | 100 | 0.1 |
| EXP-CHROME-TRUNCATE-003 | 34567 | 100 | 0.1 |

**Purpose:** check whether the earlier observation persists when history contents
change. These are different dataset realizations, not reruns of identical input
or a statistically representative benchmark. Do not copy the earlier pair's
outcome into either new experiment.

## 1. Prepare and validate the two new pairs

Use this repository folder:

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench
~~~

If the two experiments are already prepared, skip generation and validate them.
The commands below document how they are produced for the first time; existing
IDs are protected and cannot be reused to overwrite evidence.

~~~cmd
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/chrome-truncation.toml --seed 23456 --severities 0.1 --experiment-id EXP-CHROME-TRUNCATE-002
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/chrome-truncation.toml --seed 34567 --severities 0.1 --experiment-id EXP-CHROME-TRUNCATE-003
~~~

~~~cmd
.venv\Scripts\python.exe -m synthdfbench validate-experiment experiments/EXP-CHROME-TRUNCATE-002
.venv\Scripts\python.exe -m synthdfbench validate-experiment experiments/EXP-CHROME-TRUNCATE-003
~~~

**Purpose:** the existing experiment runner adds the severity-zero control, gives
both cases matching original bytes and semantic truth, and checks their saved
files and links. The CLI seed override changes the recipe's root seed; no copied
recipe or new generation algorithm is needed. The root seed affects generated
history. The truncation operator itself is deterministic and uses no randomness.

Preparation verifies each intact database against its 100 independently generated
URL truth records, then checks the exact removed bytes and ZIP contents. The
input-only summaries are saved here:

~~~text
results/EXP-CHROME-TRUNCATE-002/reference/preparation-summary.json
results/EXP-CHROME-TRUNCATE-003/reference/preparation-summary.json
~~~

The preparation also creates empty **autopsy/csv/** and **autopsy/attachments/**
folders for each new experiment. It creates no Autopsy export, recorded attempt,
evaluation or report. Testing and observation are still your next steps.

## 2. Understand what was damaged

**Purpose:** know the actual input change before interpreting a tool result.

Both experiments use **sqlite-chrome-history**, **records=100**,
**member3-database-truncation**, and **zip-bundle**. Within each pair, both clean
databases and their semantic truth must match. Across seeds, the history contents
must differ. CONTROL's submitted file is an unchanged copy of its clean file.

For M001 the operator removes:

~~~text
floor(0.1 × (original physical page count − 1)) whole tail pages
~~~

It preserves every retained byte, including page 1 and the original header. Read
each preparation summary and **mutation.json** for measured page size/count,
actual removed range, effective severity and hashes. The physical layout can
vary with seed; do not assume the earlier pair's page count or which table was
affected. Positive severity must remove actual bytes for these paired cases.

Preparation measured these actual inputs; each page is **4096 bytes**, and each
M001 has exactly **one tail page removed**:

| Experiment | CONTROL bytes / physical pages | M001 bytes / physical pages | Removed byte interval | Effective severity |
|---|---:|---:|---|---|
| EXP-CHROME-TRUNCATE-002 | 73728 / 18 | 69632 / 17 | [69632, 73728) | 1/17 (about 0.05882) |
| EXP-CHROME-TRUNCATE-003 | 69632 / 17 | 65536 / 16 | [65536, 69632) | 1/16 (0.0625) |

The intervals use zero-based offsets with an exclusive end. These are verified
input-preparation facts, not Autopsy observations. All 100 original URL records
remain in each case's truth file. Different physical layouts mean that identical
requested severity does not establish equivalent record damage.

Severity **0.1** does not predict ten missing URL rows or a score of 0.9. Original
truth remains the comparison target and does not guarantee that destroyed values
remain recoverable. Package validation confirms the documented inputs and hashes;
it does not require a deliberately damaged SQLite file to remain readable. The
ZIP is a transport container, not a forensic disk image.

## 3. Test the four submitted files in order

**Purpose:** establish a clean baseline for each new dataset before examining
its damaged counterpart, under matching test conditions.

Use four separate Autopsy cases. Suggested order and names:

| Order | Experiment | Case suffix | Suggested Autopsy case name |
|---:|---|---|---|
| 1 | EXP-CHROME-TRUNCATE-002 | CONTROL | SDFB-CHROME-TRUNCATE-002-CONTROL |
| 2 | EXP-CHROME-TRUNCATE-002 | M001 | SDFB-CHROME-TRUNCATE-002-M001 |
| 3 | EXP-CHROME-TRUNCATE-003 | CONTROL | SDFB-CHROME-TRUNCATE-003-CONTROL |
| 4 | EXP-CHROME-TRUNCATE-003 | M001 | SDFB-CHROME-TRUNCATE-003-M001 |

Keep Autopsy working directories outside the generated experiment, results and
reference folders. For each case, add **Logical Files**, containing only its
one submitted database below. Always choose **artifacts/mutated/history.sqlite**;
choosing M001's clean copy would submit an undamaged database by mistake.

**1 — EXP-CHROME-TRUNCATE-002 CONTROL input:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\experiments\EXP-CHROME-TRUNCATE-002\cases\CASE-CHROME-TRUNCATE-002-CONTROL\artifacts\mutated\history.sqlite
~~~

**2 — EXP-CHROME-TRUNCATE-002 M001 input:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\experiments\EXP-CHROME-TRUNCATE-002\cases\CASE-CHROME-TRUNCATE-002-M001\artifacts\mutated\history.sqlite
~~~

**3 — EXP-CHROME-TRUNCATE-003 CONTROL input:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\experiments\EXP-CHROME-TRUNCATE-003\cases\CASE-CHROME-TRUNCATE-003-CONTROL\artifacts\mutated\history.sqlite
~~~

**4 — EXP-CHROME-TRUNCATE-003 M001 input:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\experiments\EXP-CHROME-TRUNCATE-003\cases\CASE-CHROME-TRUNCATE-003-M001\artifacts\mutated\history.sqlite
~~~

Repeat these steps for each input:

1. Record the actual Autopsy version. Continue with **4.23.1** only if that is
   still the version installed and used.
2. Enable **File Type Identification only**, matching the earlier procedure.
   Record the settings actually used; if they differ, keep the changed attempt
   separate from the direct comparison.
3. Finish ingest. Record whether the input is identified as SQLite, plus any
   warnings. File identification alone does not establish successful extraction.
4. Select **history.sqlite**, open the lower **Application** content viewer,
   then choose the **urls** table in the SQLite viewer.
5. Record whether the table opens, rows shown and any pagination, blank table
   selector, warnings or exact errors. A visible page is not proof that the
   whole table can be exported.
6. Use **Export to CSV** for the complete **urls** table. Keep original headers
   and the raw integer **last_visit_time**. Do not export **visits** or an
   Autopsy web-history results table for this task.
7. Save any genuine export to that case's destination below. Record whether
   export completed and the actual exported row count if it can be established.
   Keep screenshots or logs in that experiment's **autopsy/attachments/** folder.

Autopsy's [4.23.0 Application content-viewer documentation](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html)
describes SQLite table browsing and CSV export. This is adjacent documentation,
not verification of your installed 4.23.1 interface; record differing behavior.

## 4. Keep each genuine export with its experiment

**Purpose:** prevent mixing the four results and preserve raw evidence for scoring.

These folders are prepared for you. The CSV files should appear only when Autopsy
actually exports them. Check whether Autopsy adds the extension automatically.

**EXP-CHROME-TRUNCATE-002 CONTROL destination:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\results\EXP-CHROME-TRUNCATE-002\autopsy\csv\CONTROL.csv
~~~

**EXP-CHROME-TRUNCATE-002 M001 destination, if exported:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\results\EXP-CHROME-TRUNCATE-002\autopsy\csv\M001.csv
~~~

**EXP-CHROME-TRUNCATE-003 CONTROL destination:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\results\EXP-CHROME-TRUNCATE-003\autopsy\csv\CONTROL.csv
~~~

**EXP-CHROME-TRUNCATE-003 M001 destination, if exported:**

~~~text
D:\SIT\Year 3\ICT3215(DFIR)\Assignment\SynthDFBench-starter\synthdfbench\results\EXP-CHROME-TRUNCATE-003\autopsy\csv\M001.csv
~~~

Do not open and save the raw CSV through a spreadsheet. This can alter encoding,
IDs or large timestamp integers. Expected table headers are:

~~~text
id,url,title,visit_count,typed_count,last_visit_time,hidden
~~~

Column order can vary. Scoring checks **id**, **url**, **title**, **visit_count**
and **last_visit_time**; **typed_count** and **hidden** are not scored. Do not
edit headers, values, the database or ground truth to force a passing result.
If no export exists, do not make an empty replacement CSV.

## 5. Record each run in the dashboard

**Purpose:** preserve what the external tool actually did separately from whether
the resulting values match the known answers.

Start from the repository root:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench dashboard
~~~

For each tested case:

1. Select **EXP-CHROME-TRUNCATE-002** or **EXP-CHROME-TRUNCATE-003**, then select
   the correct CONTROL or M001 under **Cases & results**.
2. Choose **Record tool run**. Enter **Autopsy**, its actual known version,
   **File Type Identification** as the ingest module when used, and
   **Artifact file** as the input kind.
3. Enter the actual test time if known, or leave **Performed at** blank. Record
   identification, table access, displayed/exported row counts, errors, export
   behavior and any settings changes in notes. Attach the relevant screenshot
   or log, especially when an operation fails.
4. Choose the observed outcome using the table below. Select the correct genuine
   CSV when an export exists. Leave **Run ID** blank for an automatic fresh ID.
5. For evaluation, select **generic-csv first**, then expand **Evaluator settings
   and column mapping** and load **examples/chrome-extraction-options.json**.
   If you change the evaluator afterward, its options reset; reload the file.
6. Confirm the full mapping is present: **record_id → id**, **url → url**,
   **title → title**, **visit_count → visit_count**, and
   **timestamp → last_visit_time**, with **iso8601** truth and **chrome_us**
   result timestamp formats. This prevents the earlier missing-record_id error.
   Keep **Create derived CSV for Autopsy SQLite title-quote issue** **off**;
   that narrow five-column repair does not apply to this seven-column export.
7. Click **Save tool run**, wait for success, and inspect the saved attempt.

| What actually happened | What to save |
|---|---|
| Complete usable export | **Completed**, with the genuine CSV and evaluation. A completed export can still contain incorrect results. |
| Genuine limited export | **Partial**, with the genuine CSV and limitation/error; evaluate it when parseable under the complete declared mapping. |
| No usable export | **Failed**, with the actual error and any diagnostic attachments, no results CSV and no numeric score. Some visible rows can coexist with a failed export task. |
| Export exists but evaluation rejects it | Preserve its original bytes and the parser message. Choose **Save without a score** and save the actual Completed/Partial observation while investigating. A parser error alone does not establish an Autopsy execution failure. |

Failed and Partial outcomes require an error/limitation description. If evaluation
fails during saving, that submission publishes no run. Correct a genuine mapping
mistake and retry, or save without a score. Do not reduce compared fields or enable
unrelated normalization to force a score.

Both controls conditionally expect **TP 100, FP 0, FN 0; precision, recall and
F1 1.0** for complete correct exports. Investigate a control mismatch before
attributing a damaged-case difference to truncation. M001 has no predetermined
score or required failure. It may export correct rows, incomplete/changed rows,
or no usable file. A failed export is **N/A**, not an invented F1 of zero.

## 6. Save one report for each new experiment

**Purpose:** retain each paired observation as a verified, reviewable snapshot.

After recording both actual attempts for **EXP-CHROME-TRUNCATE-002**:

1. Open that experiment and inspect both recorded cases.
2. Under **Saved reports**, choose **Generate report** and select **Autopsy**.
3. Leave **Report ID** blank, click **Generate report inside the form**, then
   wait for confirmation and the saved report entry.
4. Check that both case attempts appear. A failed M001 must retain its error and
   show no numeric accuracy score. A control score is expected only if evaluated.

Repeat for **EXP-CHROME-TRUNCATE-003** after recording its two attempts. The
dashboard report is per experiment; these steps save two separate reports.
Matching F1 differences need an eligible scored control and compatible known
version, settings, input kind and evaluation policy. Reports can explain why
such a comparison is unavailable. New attempts require a new report snapshot.

After testing, compare all three seed pairs: whether each control completed
correctly, actual pages removed, whether each damaged table opened, whether CSV
export completed, and any scores that genuinely exist. State observations by
seed; three inputs do not establish a universal corruption threshold. This task
does not test browser-history ingest, deleted-record recovery or general Chrome
support, and does not establish NIST CFTT compliance. An export failure does not
prove all data is unrecoverable.
