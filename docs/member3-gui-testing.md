# Test Member 3's work in the GUI

This exercise covers Member 3's standalone database operators
**member3-database-truncation** and **member3-partial-page-overwrite**. Use the
standard **.venv** for both. For the registered database/WAL generator,
complete-transaction truncation and `sqlite-wal-urls-csv` evaluator, follow the
[WAL walkthrough](sqlite-wal.md).
For all three WAL damage operators, both checksum policies and mixed fixtures,
choose **Member 3 WAL mutation fixtures** (`sqlite-chrome-wal-damage`) and follow
the [Member 3 WAL guide](wal-integration.md). That audit keeps the original full
truth; the existing scored WAL exercise uses its declared retained-prefix target.

Member 3's job is to make documented physical damage, preserve the original and
log what changed. The Python extractor then supplies a separate observation of
how an ordinary SQLite reader handles that input. Neither operation launches
Autopsy or establishes deleted-record recovery.

## 1. Open the normal project dashboard

From the repository folder, run:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench dashboard
~~~

Or use **scripts/dashboard.ps1** from [the setup guide](setup-and-handover.md).
If an old dashboard is running, stop that project terminal normally with Ctrl+C
and start the updated one. Keep the new terminal open.

**Purpose:** run all integrated components from the same environment. With the
default project folders, your existing studies appear in the sidebar and new
studies go into **experiments/**. Saved observations go into **results/**.

## 2. Create one truncation pair

Choose **Create experiment**. The initial form uses the demo recipe, so explicitly
change the generator and corruption method to these values:

| Field | Value | Purpose |
|---|---|---|
| Experiment type | Control + corrupted variants | Create a matching baseline and damaged variant |
| Experiment ID | EXP-M3-GUI-TRUNCATE-001 | Keep this study separate from earlier studies |
| Seed | 12345 | Reproduce the same starting data within the supported runtime |
| Artifact generator | sqlite-chrome-history | Generate Chrome-style urls and visits tables |
| Number of records | 100 | Generate 100 original URL records |
| Corruption method | member3-database-truncation | Remove complete physical tail pages |
| Evidence package builder | ZIP bundle | Keep this exercise focused on database mutation |
| Severities | 0.1 | Remove a fraction of eligible pages, rounded down |

Member 3 entries use their raw plugin names in the dropdowns. If the suggested
experiment ID already exists, inspect that study or choose another fresh ID;
existing experiments cannot be replaced.

The preview should show **two cases: one unchanged control and one corrupted
variant**. Click **Generate experiment**, wait for completion, then use
**Refresh & verify** if needed.

**Purpose:** hold the clean evidence and semantic truth constant while applying
one mutation. The runner adds CONTROL at severity 0 automatically. The M001
variant uses severity 0.1.

## 3. Check the generated inputs before extracting

Select CONTROL, then M001 in **Cases & results**. Confirm:

- Verification succeeds.
- Both cases have 100 ground-truth records.
- Their roles and severity values match the recipe.
- The **Artifact input** path belongs to the selected case's mutated bundle.

Use the mutated artifact for CONTROL too: its bytes are unchanged even though
its pipeline folder is called **artifacts/mutated/**.

Choose **Open experiment folder**, then open the selected case under **cases/**
and inspect **mutation.json**. CONTROL should have no changes. The truncated
case records a truncate operation, removed byte range and before/after hashes.

**Purpose:** understand the input before attributing an outcome to a forensic
tool. Member 3 removes **floor(severity × (original page count − 1))** whole tail
pages. The retained prefix and first page stay unchanged. Severity 0.1 does not
mean 10 missing rows or a promised 10% recall loss. Read actual page counts and
ranges from the saved log.

The original ground truth stays at 100 records after damage. Do not edit it or
repair the submitted database to obtain a preferred result. The GUI verification
checks package integrity and matching inputs; exact mutation-byte acceptance
also relies on the operator checks and recorded range/hash audit.

## 4. Test CONTROL with the Python extractor

Select CONTROL and click **Run SQLite extraction**. The dialog identifies the
selected case, exact input and SHA-256. Keep **Execution timeout (seconds)** at
30 and click **Run SQLite extraction** inside the dialog.

Wait for its observed outcome. An intact 100-record control should return
**Success** and **100 complete rows**.

**Purpose:** establish that the generated clean input and reader work together.
The extractor receives the selected database, not ground truth. It queries only
the active urls table on a verified private copy.

Extraction alone creates preserved execution output, not a saved ToolRun or an
accuracy score. After inspecting it, choose **Review and record**.

## 5. Save the actual CONTROL observation

The existing recording form is prefilled with the actual Python extractor,
runtime, input, timestamp, export and provenance. Keep that identity. Review
the notes and the prepared **generic-csv** evaluator mapping, then press
**Save tool run** explicitly.

The mapping uses **record_id ← id** and compares URL, title, integer visit_count
and the Chrome last_visit_time converted to UTC. A complete correct control
should score **TP 100, FP 0, FN 0; precision, recall and F1 1.0**.

**Purpose:** save a traceable observation before including it in a report.
This is a Python extraction run, not an Autopsy run. Read the
[full extraction/recording guide](gui-sqlite-extraction.md) for the preserved files
and the boundary between execution and scoring.

## 6. Test and record M001

Select M001 and repeat **Run SQLite extraction**, review, and recording.

| Actual outcome | What to save |
|---|---|
| Success | Preserve the actual CSV and optionally score it |
| Partial | Preserve complete exported rows and the reported limitation |
| Failed with no usable CSV | Preserve diagnostics; save without an evaluator or score |

**Purpose:** observe the reader's response to documented damage. Truncation may
make the table unreadable. A failed extraction has **N/A**, not a fabricated
zero-row export or F1 of zero. A successful export still needs comparison before
claiming correct values. Keep repeated attempts separately.

## 7. Generate the experiment report

After saving the intended attempts, click **Generate report** under **Saved
reports**. Keep CONTROL and M001 checked, select the actual Python extractor
(or all recorded tools), and leave the report ID blank for a fresh snapshot.
Generate and read it.

**Purpose:** compare the recorded attempts under documented conditions. The
report retains failures/unscored outcomes and requires a compatible scored
control for an F1 change. Generation metadata may still say tool_status:
not_run; that describes input preparation, while observations live separately.

## 8. Repeat with partial-page overwrite

Create a second experiment with the same common fields and these changes:

| Field | Value |
|---|---|
| Experiment ID | EXP-M3-GUI-OVERWRITE-001 |
| Corruption method | member3-partial-page-overwrite |
| Severities | 0.25 |

Again confirm two cases, generate, verify, test CONTROL first, then M001, record
actual observations and generate a report.

**Purpose:** test localized overwriting while keeping the database length fixed.
This operator selects **floor(severity × eligible urls/visits leaf pages)** and
writes a **64-zero-byte window** on each selected page. Bytes already zero do
not count as actual changed bytes. Requested severity is a page-selection
parameter, not a promised lost-record fraction.

Inspect M001's mutation log for the affected table, page and window. Damage
confined to **visits** can leave the scored **urls** export perfectly correct.
This recipe has previously selected a visits page; use the current log and actual
outcome, not an assumed lower score. A perfect urls score describes that limited
task and does not prove recovery of the damaged visits.

## 9. Keep the two testing questions separate

For Member 3 acceptance, check preservation, control equality, documented
severity/rounding, exact logged changes and repeatability in the recorded runtime.

For a reader/tool experiment, record which input was tested, the actual tool and
settings, export status, preserved output and matching policy. Testing Autopsy
requires its separate examination and genuine exports; the GUI's Python query
cannot substitute for that observation.

The separate **smoke/FRIEND-CHECK-001** automatic check remains preserved. Normal
GUI studies above use the root experiments/results folders, alongside earlier
studies. Each component remains modular source inside one application; folders
and saved studies are not separate Python environments.

