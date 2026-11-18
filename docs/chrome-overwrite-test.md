# Chrome history: control and one partial-page overwrite

This experiment asks whether Autopsy's manual SQLite viewer can export the
active **urls** table from an intact synthetic Chrome-style database and from a
copy with localized physical overwrite. It creates **100 URL records**, plus a
visits table. Scoring compares URL rows; it does not measure individual visits,
deleted-record recovery or general browser-history interpretation.

The control's conditional correct result is **TP 100, FP 0, FN 0; precision,
recall and F1 1.0**. Those are expected answers, not observed Autopsy results.
M001's readability, export completeness and accuracy remain unknown until tested.

## 1. Locate the pair and check the preparation environment

**Purpose:** use matching evidence and independent answers, while keeping the
generator's environment separate from the tool under test.

Work from the checkout folder containing `pyproject.toml`.

If **experiments/EXP-CHROME-OVERWRITE-001** already exists, keep it and skip
generation. In the dashboard, **Refresh & verify** discovers the saved experiment.
Its cases should be:

| Label | Case ID | Requested severity | Submitted file within the case |
|---|---|---:|---|
| CONTROL | CASE-CHROME-OVERWRITE-001-CONTROL | 0 | artifacts/mutated/history.sqlite |
| M001 | CASE-CHROME-OVERWRITE-001-M001 | 0.25 | artifacts/mutated/history.sqlite |

Both cases use **sqlite-chrome-history**, **records=100**, root seed **12345**,
**member3-partial-page-overwrite** and **zip-bundle**. The runner adds the control
automatically and checks identical clean inputs and semantic truth. The control's
submitted mutated file is an unchanged clean copy. Use the **mutated** file for
both tool attempts; the word describes its pipeline location, including control.

This plugin needs SQLite's **DBSTAT** module and Python's
**Connection.deserialize**. The standard project **.venv** is built from the
capable interpreter in **.runtime** and runs all integrated components. Follow
[Setup and handover](setup-and-handover.md) when installing on another machine.
The selected Astral CPython **3.12.14** build uses SQLite **3.53.1**; verify actual
capabilities before positive overwrite generation:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
~~~

The original Python **3.12.0** / SQLite **3.42.0** environment lacked DBSTAT.
That describes the old installation, not a permanent property of the `.venv`
folder name. Standardisation preserves recoverable environment backups and
leaves saved evidence, runtime metadata and observations unchanged. DBSTAT is a
SQLite build feature; enabling an Autopsy ingest module does not add it. See
SQLite's official [DBSTAT documentation](https://sqlite.org/dbstat.html).

The older `.pipeline/20261030-chrome-overwrite-pilot-9f8a/prep-runtime/` remains a
historical machine-local preparation environment that links the original source
and packages. It is not the handover installation and need not be copied.

Only when creating this pair for the first time, generate with:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/chrome-overwrite.toml --severities 0.25 --experiment-id EXP-CHROME-OVERWRITE-001
~~~

For a later repeat, use a fresh experiment ID and update every case/result path.
Another machine needs a DBSTAT-capable Python/SQLite build, this source and the
recorded dependencies. Do not copy or replace SQLite DLLs inside the working
environment or weaken page-discovery checks to bypass the prerequisite.

Use the same environment to validate the saved pair:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench validate-experiment experiments/EXP-CHROME-OVERWRITE-001
~~~

Validation establishes package integrity and pairing; it does not require the
intentionally damaged database to pass SQLite integrity checks.

In PowerShell, create the export and observation folders before opening Autopsy.
Use the ID of the experiment you generated.

~~~powershell
$experimentId = 'EXP-CHROME-OVERWRITE-001'
$autopsyResults = "results\$experimentId\autopsy"
New-Item -ItemType Directory -Force -Path "$autopsyResults\csv", "$autopsyResults\observations" | Out-Null
~~~

## 2. Understand what was changed

**Purpose:** distinguish physical corruption from a promised number of lost rows.

Unlike truncation, this operator keeps the database length and physical page
count unchanged. It discovers eligible nonempty **urls** and **visits** rowid-table
leaf pages from the exact clean byte snapshot. It selects
**floor(0.25 × eligible pages)** with the derived mutation seed, then replaces one
**64-byte window with zero bytes** on each selected page. Each window starts at a
live cell and can span neighboring cells/freeblocks. It preserves the first page,
page headers and cell-pointer arrays; it is not SQL record editing.

Requested severity **0.25** does not mean 25 altered URL rows or 25% recall loss.
Actual affected tables, eligible/selected page counts, byte offsets, overwritten
versus actually changed bytes, effective page fraction and hashes belong in the
preparation summary and each case's **mutation.json**. If only visits pages are
selected, a complete urls export can legitimately remain correct. Do not change
the seed or severity to manufacture a worse tool result.

Preparation independently checks the clean 100 URL values against pre-tool
semantic truth, reconstructs the damaged bytes from the logged windows and checks
that all bytes outside those windows remain unchanged. It checks the evidence
ZIP contains only the submitted artifact with identical bytes. ZIP is a transport
container, not a filesystem image. The damaged file is not queried as a gate for
selecting or accepting this experiment.

The original preparation retained these additional reference files:

~~~text
results/EXP-CHROME-OVERWRITE-001/
  reference/
    preparation-summary.json
    expected.json
    chrome-extraction-options.json
~~~

The reference files are expected answers and verified preparation facts, not
Autopsy exports, observations or scores. They stay outside submitted evidence.
On a fresh checkout, use the generated case's `ground_truth.json` and
`mutation.json` to inspect expected answers and what changed. You can evaluate
the actual export using the tracked options file below.

The original 100-record truth remains the comparison target. It does not prove
that every overwritten value is physically recoverable. Never repair the input
or edit truth to make a damaged case open or score better.

## 3. Test CONTROL in Autopsy

**Purpose:** establish a baseline using the same tool and export procedure that
will be used for the corrupted case.

1. Open Autopsy and record the installed version. Enter **4.23.1** only if that is
   the version actually used. Create a new Autopsy case, for example
   **SDFB-CHROME-OVERWRITE-001-CONTROL**. Put Autopsy's case working directory
   outside the generated experiment, evidence and reference directories.
2. Add a **Logical Files** data source containing only:

~~~text
experiments/EXP-CHROME-OVERWRITE-001/cases/CASE-CHROME-OVERWRITE-001-CONTROL/artifacts/mutated/history.sqlite
~~~

3. Select **File Type Identification** only and wait for ingest to finish. Record
   the actual module selection, SQLite identification, warnings and errors.
   Identification alone does not mean table access or export succeeded.
4. Select **history.sqlite** in the data-source tree/list. In the content viewer,
   choose **Application**, the SQLite viewer and the **urls** table. Record whether
   the table opens, visible/total row counts, pagination or display limits, and
   any errors. Record unknown counts as unknown.
5. Use the SQLite viewer's **Export to CSV** action to export the complete urls
   table. Keep original headers and raw integer **last_visit_time**. Save the
   untouched export at:

~~~text
results/EXP-CHROME-OVERWRITE-001/autopsy/csv/CONTROL.csv
~~~

Check whether Autopsy appends `.csv` automatically. Expected headers are:

~~~text
id,url,title,visit_count,typed_count,last_visit_time,hidden
~~~

Column/row order may differ. **typed_count** and **hidden** remain in the raw file
but are not scored. Export **urls**, not visits or an Autopsy web-history results
table. Do not submit the whole repository, clean copy, ground truth, expected
answers or evidence ZIP for this artifact-input procedure. Avoid opening and
saving CSV through a spreadsheet, which can change large timestamp integers or
text values.

Autopsy's official [4.23.0 Application content-viewer documentation](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html)
describes SQLite table browsing and CSV export. Its [File Type Identification
documentation](https://sleuthkit.org/autopsy/docs/user-docs/4.23.0/file_type_identification_page.html)
describes signature-based identification. These are adjacent-version references,
not proof of exact installed 4.23.1 labels; record any interface differences.

## 4. Repeat for M001

**Purpose:** change the submitted database while holding the test procedure
constant.

Create a second Autopsy case, for example **SDFB-CHROME-OVERWRITE-001-M001**,
with a separate working directory outside generated inputs. Repeat the same
Logical Files, actual version, ingest selection, SQLite viewer and urls-table
export procedure, using only:

~~~text
experiments/EXP-CHROME-OVERWRITE-001/cases/CASE-CHROME-OVERWRITE-001-M001/artifacts/mutated/history.sqlite
~~~

If a genuine export exists, preserve its original bytes at:

~~~text
results/EXP-CHROME-OVERWRITE-001/autopsy/csv/M001.csv
~~~

If it cannot be exported, do not create an empty substitute CSV. Save screenshots
and actual logs/error text under **autopsy/observations/**. Do not call a few
visible rows a complete export. Any success, partial export or failure is a
possible observation; none is guaranteed by this guide. Keep retries as separate
attempts, with changed settings documented rather than silently replacing results.

## 5. Record what happened for each case

**Purpose:** preserve the observed execution separately from output accuracy.

In the dashboard, choose **EXP-CHROME-OVERWRITE-001**, select the correct case and
click **Record tool run**. Use **Artifact file** for **Input used**, enter the
actual Autopsy name/version and **Ingest modules used**. Enter the real attempt
time under **When the tool was run**, or leave it blank if unknown. Keep known
version/settings the same for both cases when those were the conditions used.
Do not guess unknown settings or durations.

Record these observations in notes and attach supporting screenshots/logs:

| Observation | What to record |
|---|---|
| Input | Exact case/file and known checksum; control or corrupted role. |
| File recognition | SQLite classification or actual unexpected type. |
| Table access | Whether urls is listed and opens; visible/total row counts and limits. |
| Export | Complete, limited, failed, or unknown; actual exported row count if known. |
| Diagnostics | Exact warnings/errors and relevant stage; screenshot/log names. |
| Conditions | Actual version, ingest modules, settings and known time; any deviations/retry. |

Choose the recording action from the actual observation:

| Actual observation | Form action |
|---|---|
| Complete usable export | **Completed — export available** (stored as success); select the genuine CSV and optionally score it. Success does not imply correct values. |
| Genuine limited export | **Partial — export available with limitations**; enter the limitation/error, preserve the export and score if parseable. |
| No usable export | **Failed — no usable export**; enter the actual error, attach diagnostics, supply no results CSV or evaluator. The score is unavailable, not zero. |
| Export exists but CSV parsing/evaluation fails | Preserve original bytes and the parser message. Choose **Save without a score** while investigating. A parser error alone is not evidence that Autopsy failed to execute. |

For a usable export, choose **generic-csv** under **Evaluate this export**. Expand
**Evaluator settings and column mapping** and use **Load an options JSON file**
to load the tracked [chrome-extraction-options.json](../examples/chrome-extraction-options.json)
from the checkout's `examples/` folder.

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

The **record_id ← id** mapping avoids the missing-record_id-column error: Autopsy's
urls export uses **id**, while semantic truth calls its identity **record_id**.
The remaining mapping compares URL/title text, integer visit count and the raw
Chrome timestamp as a UTC instant. It does not score individual visits. Leave
the derived title-quote CSV option unchecked for this seven-column task; that
documented profile targets a different five-column fixture.

Every expected ID contributes at most one TP. Surplus output rows count as FP.
A wrong compared field on a known ID contributes one FP and one FN; an absent
expected ID contributes FN. A genuine valid header-only export can be evaluated
as empty, which differs from having no export at all. Do not edit raw CSV/truth,
reduce compared fields or change times to force a score.

Review the form, leave **Run ID** blank for a fresh ID if desired, then press
**Save tool run**. If scoring fails, that submission publishes no run; correct a
genuine selection/options mistake or choose **Save without a score** to preserve
the original observation. Inspect each saved attempt before reporting.

## 6. Generate and interpret the experiment report

**Purpose:** compare both observed attempts with their provenance and limitations.

After recording CONTROL and M001, choose **Generate report** under **Saved
reports**. Select **Autopsy**, leave **Report ID** blank or choose a fresh ID,
then generate and read the snapshot. A report does not execute Autopsy.

- A fully correct CONTROL export should produce **TP100/FP0/FN0**, with
  precision/recall/F1 **1.0**. If it does not, investigate the input, export and
  mapping before attributing M001's result to corruption.
- M001 may export correctly, export altered/missing rows, produce a limited
  export or fail. Report the observed result and actual physical damage rather
  than assuming severity predicts recall.
- A failed attempt has **N/A** metrics. It must not become a fabricated F1=0 or
  a zero-row export. The report retains all recordings and their conditions.
- The score measures agreement with original information. It does not establish
  that overwritten values remain recoverable or that the method supports
  deleted-record recovery. This pilot is not a general forensic-tool ranking.

Keep this overwrite experiment distinct from the earlier truncation study.
Different corruption methods represent different conditions; an unchanged urls
score after visits-page damage can be a useful, correctly qualified finding.
