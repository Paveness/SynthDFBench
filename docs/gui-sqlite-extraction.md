# Run SQLite extraction from the dashboard

This workflow is available for saved **sqlite-chrome-history** experiments with
the **chrome-history** truth profile, and **sqlite-chrome-visits** experiments
with the **chrome-visits-v1** profile. Both require a standalone, single-file
mutated SQLite bundle. The case metadata selects the fixed method and the
manifest's exact mutated primary artifact, including the unchanged control.

The history method calls `extract_sqlite_urls`, also used by the existing
`extract-sqlite-urls` CLI command, and queries the active ordinary **urls** table.
The visits method calls `extract_sqlite_visits` and queries the active ordinary
**visits** table. Both use Python sqlite3. Neither recovers deleted rows, carves
data, repairs a database or launches Autopsy.
The SQLite demo and the fixed 12-row `extraction_records` fixture use different
schemas and show a disabled button with an explanation.

## 1. Select the case and inspect the captured input

Start the dashboard from your project folder:

~~~cmd
python -m synthdfbench dashboard
~~~

Choose an experiment and a case, then **Run SQLite extraction** in the case
inspector. The dialog shows the experiment, case, selected mutated input,
declared SHA-256, fixed method and output location. This ties the action to the
case you chose instead of accepting an arbitrary local path or SQL query.

The server validates the saved experiment and case before execution. Eligibility
comes from saved generator/profile/bundle metadata; it does not query the damaged
database or demand a successful integrity check before allowing extraction.
Ground truth, expected rows and counts are never supplied to the extractor.

## 2. Set the bound and run

Keep the default **30 seconds**, or select a timeout greater than zero and at most
**300 seconds**. Press **Run SQLite extraction** explicitly.

The job runs in the background. Its phases describe validation, querying and
output verification; they are not percentages or an estimated completion time.
Closing the dialog leaves the job running. The persistent banner's **View
extraction** action reopens its captured case and outcome without navigating away
from the experiment you are inspecting.

The extractor checks the selected source digest, rejects unsupported sidecars,
queries a verified private copy and checks preservation before publication. Each
deliberate run receives a fresh `EXTRACT-...` ID under:

~~~text
results/<experiment-ID>/sqlite-extractions/<EXTRACT-ID>/
~~~

Existing attempts are preserved. Duplicate clicks and an uncertain connection
retry retain the same submission ID and choices within the running dashboard
session. Use **Retry same extraction request** if offered. Restarting the server
loses its in-memory retry/job state; published files remain on disk. This feature
does not resume jobs, keep a history database or cancel a running worker.

## 3. Review the observed outcome

The result shows the attempt ID, source case, complete observed rows, original
errors and **Open extraction folder**. A verified published attempt can have any
of these extraction outcomes:

| Outcome | Preserved export | Meaning |
|---|---|---|
| Success | Original `urls.csv` or `visits.csv`, including a header-only CSV for a genuinely empty table | Query completed without reported errors; accuracy is still separate. |
| Partial | Original `urls.csv` or `visits.csv` containing complete observed rows | Query or worker stopped with limitations; errors remain visible. |
| Failed | No CSV | No complete usable rows; diagnostics are retained, with no accuracy score. |

An input, service or verification error is shown separately as an unverified
dashboard failure with **N/A** rows, rather than inventing an empty export or zero
score. The adapter checks the original inventory, diagnostics, row journal, CSV
and implementation identities, and pins all original payload hashes in memory.
Rewriting an inventory later does not authorize a changed handoff.

The output folder contains the raw CSV when available, `rows.jsonl`,
`execution.json`, worker stdout/stderr, the archived runner/worker implementations
and `checksums.sha256`. These preserve the execution settings, runtime, errors,
input hashes and qualified timings. Hashes detect changes against this inventory;
they are not authenticated signatures.

## 4. Review and record separately

Choose **Review and record** after inspecting the outcome. The server rechecks the
case/source identity and every pinned original output. It opens the existing
tool-run form with the actual tool name, version, settings, status, original
timestamp and error explanation. Source-bound fields are locked. You can edit
notes, choose a fresh optional run ID and review evaluator settings.

The form holds the original `urls.csv` or `visits.csv` internally, so you do not
need to select it again. It also holds one deterministic provenance ZIP containing exactly these
seven original files with their relative names and bytes:

~~~text
execution.json
rows.jsonl
worker.stdout.txt
worker.stderr.txt
implementation/sqlite_extraction_runner.py
implementation/sqlite_extraction_worker.py
checksums.sha256
~~~

The CSV stays a separate original export. The original checksum file is copied
unchanged. Preparation writes nothing into the extraction directory and creates
no ToolRun, evaluation or report. The existing **10 MiB combined CSV + ZIP** upload
limit still applies, with one supporting attachment. If the original files exceed
that limit, extraction stays valid and the folder remains available; the handoff
reports the limitation without truncating or omitting provenance.

## 5. Review scoring and explicitly save

For success or partial history exports, the prepared form selects **generic-csv**
with the documented Chrome mapping from
[chrome-extraction-options.json](../examples/chrome-extraction-options.json):
`record_id` comes from `id`; comparison uses `url`, `title`, integer `visit_count`
and `last_visit_time` converted from Chrome microseconds to ISO UTC timestamps.
Duplicate rows use `count-fp`. `typed_count` and `hidden` stay in the raw CSV and
are not scored. No repair or normalization is enabled.

For success or partial visits exports, the prepared form selects
**chrome-visits-csv** with `{}` and the original `visits.csv`. It preserves all
seven raw columns and uses the existing visits evaluator; no normalization is
enabled. See the [Chrome visits walkthrough](chrome-visits-overwrite-test.md) for
the interpretation and evaluator rules.

Review those settings or choose **Save without a score**. Failed extraction
attempts have diagnostics only and no evaluator. Press **Save tool run** explicitly
to use the existing recording service. Immediately before the first save, the UI
rechecks the prepared identity; changed source or output files block the save.
An uncertain accepted save retries the exact cached payload and submission ID.
A busy or uncertain recording form cannot be replaced by another handoff.

The full original timestamp is preserved even though the locked local-time field
displays seconds. Notes qualify the measured attempt and worker durations: they
cover extraction and preservation checks, with publication excluded. This remains
a supervised manual observation under the existing ToolRun contract. It is not an
Autopsy run. The file checks assume cooperating local processes; they do not form
an authenticated transaction against a hostile concurrent writer.

## 6. Compare saved recordings later

After recording, use the existing **Generate report** or **Combined robustness
report** workflow. Extraction alone does not change report rows or scores. Keep
execution status, export accuracy and corruption comparisons separate; an intact
table pass is not evidence of deleted-record recovery.

For the corresponding CLI workflow and method limitations, see
[SQLite extraction comparison](sqlite-extraction-comparison.md).
