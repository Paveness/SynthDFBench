# Read-only SQLite extraction comparison

`extract-sqlite-urls` provides one defined comparison method for the supplied
standalone synthetic Chrome-style databases: Python's `sqlite3` queries the active
`urls` table. It publishes an execution attempt and any usable CSV. Recording,
evaluation and report generation are separate supervised actions using the existing
services; the extraction command creates no ToolRun, score or report.

## 1. Select and validate the same input

Validate the saved experiment before selecting a case:

~~~cmd
python -m synthdfbench validate-experiment experiments/EXP-CHROME-TRUNCATE-001
~~~

Use the case manifest's **mutated.primary** artifact and its declared SHA-256,
including for the unchanged control. Do not submit the clean database, evidence
ZIP, ground truth or reference answers. For a comparison across
EXP-CHROME-TRUNCATE-001/002/003, use each control and M001 exactly as selected in
their manifests. Keep the existing Autopsy exports, observations and reports.

The service accepts only a database path. It does not read case manifests, ground
truth, expected-record counts or reference files. Expected answers therefore stay
independent of this method's observed output.

## 2. Run one extraction under a fresh ID

From the activated project environment, substitute the actual path and digest:

~~~cmd
python -m synthdfbench extract-sqlite-urls experiments/EXP-CHROME-TRUNCATE-001/cases/CASE-CHROME-TRUNCATE-001-CONTROL/artifacts/mutated/history.sqlite --output-dir results/EXP-CHROME-TRUNCATE-001/sqlite-extractions --attempt-id EXTRACT-CONTROL-001 --expected-sha256 ACTUAL_64_HEX_SHA256
~~~

The digest placeholder is deliberately invalid: replace it with the manifest
digest. The default worker timeout is 30 seconds; `--timeout-seconds` accepts a
finite value greater than zero and at most 300. Omit the attempt ID to generate
one using the actual UTC time and a random suffix. IDs start with EXTRACT- and
contain 1–40 uppercase letters, digits, underscores or hyphens after that prefix.
Use a fresh ID for every intentional retry and retain the earlier attempt.

The output root must be outside the database's containing directory. Existing
destinations and reservations are rejected. Linked paths, nonregular files,
adjacent `-wal`, `-shm` or `-journal` paths (even empty ones), and recognizable
WAL-mode headers are unsupported. These checks avoid silently omitting live
SQLite sidecars. A bad digest or changed input publishes no trusted attempt.

The service reserves a destination, copies the database into a private working
directory and verifies its size and hash. It executes the archived worker with
the same Python executable, `-I -B`, an argument list and a bounded timeout. The
worker opens the escaped copy URI with `mode=ro&immutable=1`, sets and verifies
`query_only=ON` and `trusted_schema=OFF`, and never enables extensions. The parent
rehashes the original and private copy and rechecks sidecars after execution.
It removes only its own temporary files; the private evidence copy is not saved.

The fixed user-data query is:

~~~sql
SELECT id, url, title, visit_count, typed_count, last_visit_time, hidden FROM urls ORDER BY id
~~~

The worker requires an ordinary table and rejects views and virtual tables. It
does not run an integrity check or a preliminary row-count test. Unicode, commas,
quotes, embedded CRLF and integer timestamps are retained through UTF-8 CSV
serialization; SQL NULL becomes an empty CSV field. BLOB and non-finite values
raise an explicit serialization error. Rows, duplicate IDs and wrong values are
preserved without consulting truth or repairing content.

## 3. Inspect the execution attempt

Stdout prints the absolute published directory. Status and error messages go to
stderr. Exit 0 means completed success, including a confirmed empty table; exit 1
means partial/failed extraction or a service error; exit 2 means command syntax
error. A published diagnostic directory can accompany exit 1.

Each attempt contains:

~~~text
EXTRACT-.../
  execution.json
  rows.jsonl
  urls.csv                         # success/partial only
  worker.stdout.txt
  worker.stderr.txt
  implementation/sqlite_extraction_runner.py
  implementation/sqlite_extraction_worker.py
  checksums.sha256
~~~

The worker flushes one complete seven-value JSON array per physical journal line;
newlines inside text are escaped. The parent builds CSV only from complete,
well-formed rows. An unterminated trailing frame is ignored and diagnosed. The
original journal and logs remain available for inspection. Malformed complete
frames prevent a success result. The process has exited or been terminated and
waited for before the journal is consumed or temporary files are removed.

| Observed execution | Status | CSV and scoring decision |
|---|---|---|
| Normal exit, confirmed cursor exhaustion, matching positive row count | success | All observed rows; may be scored separately |
| Normal exit, confirmed exhaustion with zero rows | success | Genuine header-only CSV; may be scored separately |
| Error, interruption or timeout after complete rows | partial | Exactly the usable complete rows; retain the error |
| Error, interruption or timeout without complete rows | failed | No CSV and no score; report N/A |
| Bad request, unsafe input, collision or unexpected input/copy change | Service error | No trusted attempt published |

`execution.json` records the method, original path and pre/post size/hashes,
expected digest, copy verification, header/sidecar checks, measured Python and
SQLite runtime/source identity, fixed query and controls, UTC times, monotonic
durations, worker exit/timeout/completion/count, journal framing and error
stage/type/message/SQLite codes. Attempt timing runs through extraction and
preservation checks, excluding final directory publication. Individual and
combined implementation hashes identify the source snapshots. Output hashes are
included, and checksums cover every final payload except the checksum file itself.

The `tool` object contains a name, method version and stable `settings` suitable
for the subsequent supervised observation. Settings contain the actual runtime,
SQL, headers, read-only controls, serialization/protocol, timeout and implementation
identity. They exclude input hashes/paths, case/attempt IDs, counts and times so
matching controls and variants can group. This object is metadata, not a ToolRun.

## 4. Record and score the observed attempt separately

After inspecting the real diagnostic output, use **Record tool run** in the
dashboard, or the existing `record_tool_run` service. Record the actual tool name,
method version and the complete `tool.settings` object from `execution.json`.
Set **Input** to **Artifact**, use the observed status and actual worker/test UTC
time, and retain any partial/failed error. Supply a fresh run ID.

For success/partial, select that attempt's original `urls.csv`. Use **generic-csv**
with the complete JSON from **examples/chrome-extraction-options.json**. Keep the
Autopsy title-quote derivative option off. The mapping compares `id` to record_id,
and URL, title, integer visit_count and last_visit_time to their independent truth
fields. Timestamps use the declared chrome_us to ISO UTC conversion. typed_count
and hidden are exported but not scored; surplus duplicate IDs count as FP.

Attach `execution.json`, `rows.jsonl`, stdout/stderr, both implementation source
files and the checksum inventory to retain the execution evidence. The recording
service makes protected-by-checksum copies. For a failed extraction, supply no
results or evaluation and record an error with diagnostics as attachments. A
failed query without usable output is unscored, not an invented zero-row CSV.
If a success/partial CSV cannot be parsed by the evaluator, retain the observed
status and original file as an unscored run with the parser limitation in notes.
Do not alter the export, truth or mapping to force a score.

The current ToolRun contract records supervised/manual observations. This new
executor deliberately does not call it automatically or change that contract.

## 5. Save fresh comparison reports

Use **Generate report** for a fresh report in each experiment, retaining both tool
names. Use **Combined robustness report** to select all three experiments and
retain all compatible recordings. The equivalent existing commands are:

~~~cmd
python -m synthdfbench report-experiment experiments/EXP-CHROME-TRUNCATE-001
python -m synthdfbench report-robustness experiments/EXP-CHROME-TRUNCATE-001 experiments/EXP-CHROME-TRUNCATE-002 experiments/EXP-CHROME-TRUNCATE-003
~~~

Omitting IDs creates fresh snapshots. Earlier reports do not change when a new
attempt is recorded. A complete correct 100-row control is expected to have
TP100/FP0/FN0/F1=1, but this is an observed result only after execution and scoring.
Repeated controls are not independent samples. Retain failures and unscored
attempts alongside successful outputs.

## Interpretation limits

This is ordinary active-table querying on the supplied standalone synthetic
databases. It establishes no deleted-row recovery, carving, repair, native browser
ingest, universal Chrome support, NIST CFTT compliance or cross-platform
reproducibility. A failed query does not show that all database content is
unrecoverable. These workflows can share SQLite engine lineage; differing results
do not isolate an internal Autopsy cause.

Process isolation limits worker duration and avoids passing answer files; it is
not an operating-system guarantee against hostile code. Publication uses the
existing local cooperating-process staging/reservation mechanism, without crash
durability, network-filesystem locking or an atomic transaction with recording.
SHA-256 detects changes against the saved inventory but is not an authenticated
signature if both payloads and inventories can be replaced.
