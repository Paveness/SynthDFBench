# Member 5: tool evaluation and benchmarking

This implementation follows the project proposal's SQLite MVP: compare an external
tool's findings with independently generated semantic ground truth, retain source
hashes and scoring parameters, and measure accuracy across mutation severities.
Generation, image building, the dashboard and tool execution keep their existing
interfaces. This work adds a reusable evaluation layer and CLI commands.

## Local setup

From the repository directory in PowerShell:

```powershell
.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[dev,member3]"
.venv\Scripts\python.exe -m synthdfbench plugins
.venv\Scripts\python.exe -m pytest tests src/synthdfbench/contrib/member3/test_scripts -q
```

Use the supported Python 3.12.14 / SQLite 3.53.1 recipe in
[setup and handover](setup-and-handover.md), with Pydantic 2.13.5 and Faker 40.40.0.
A new clone needs its own virtual environment. Member 3's page-overwrite code
requires SQLite DBSTAT; ordinary Python installations may omit it. Check with:

```powershell
python -c 'import sqlite3; print(sqlite3.sqlite_version); print(sqlite3.connect(":memory:").execute("select sqlite_compileoption_used(?)", ("ENABLE_DBSTAT_VTAB",)).fetchone())'
```

Use the integrated truncation plugin if DBSTAT is unavailable. See
[Member 3 integration](member3-integration.md) for imported source and prerequisites.

## Evaluate an export

`generic-csv` reads UTF-8 CSV, including a UTF-8 BOM. With no options it requires
`record_id` and all ground-truth scalar fields, preserving exact text. For Member
3's Chrome history, `examples/generic-csv-options.json` illustrates explicit header
mapping and the teammate's implicit-UTC timestamps. Change headers to match the
actual export before use.

```powershell
python -m synthdfbench evaluate cases\CASE-YOUR-CASE --results tool-output.csv --evaluator generic-csv --evaluator-options examples/generic-csv-options.json
```

`autopsy-csv` accepts a single exported table, with limited English web-history
aliases (`URL`, `Title`, `Date Accessed`, and corresponding TSK attribute names).
It does not treat an Autopsy artifact ID as the synthetic record ID. If the export
does not contain the synthetic ID, select a unique semantic key explicitly:

```powershell
python -m synthdfbench evaluate cases\CASE-YOUR-CASE --results autopsy-history.csv --evaluator autopsy-csv --evaluator-options examples/autopsy-browser-options.json
```

The example selects URL + timestamp for identity and URL, title and timestamp for
comparison. That is a restricted task: it does not test visit counts or synthetic
IDs. Duplicate truth keys are rejected; add more key fields if necessary.
The current [Member 5 protocol](member5-study-protocol.md) uses actual native
SQLite-viewer exports, with explicit raw table headers rather than these
web-history aliases. Preserve their native source trace with the
[recording script](member5-autopsy-recording.md). General adapter fixtures remain synthetic, and
locale-specific dates, mixed report sections, TSV/Excel files and all tool versions
are not supported automatically. Convert display dates to one of the declared
formats or add a tested adapter for an actual export. Header references:
[Autopsy table report source](https://github.com/sleuthkit/autopsy/blob/develop/Core/src/org/sleuthkit/autopsy/report/infrastructure/TableReportGenerator.java)
and [English report labels](https://github.com/sleuthkit/autopsy/blob/develop/Core/src/org/sleuthkit/autopsy/report/infrastructure/Bundle.properties).

Supported adapter options:

| Option | Meaning |
|---|---|
| `column_map` | Canonical field name to exact source CSV header |
| `match_fields` | Unique one-to-one identity; defaults to `record_id` |
| `compare_fields` | Fields checked for accuracy; defaults to every truth field |
| `timestamp_fields` | Per-field `truth_format`, `result_format`, `naive_timezone` |
| `field_types` | Explicit `integer`, `number`, or `boolean` conversions |
| `strip_fields` | Fields for which surrounding whitespace may be removed |
| `null_values` | Exact strings treated as null; defaults to empty string |
| `duplicate_policy` | `reject` (default) or `count-fp` |
| `delimiter` | One-character separator; defaults to comma |
| `diagnostic_limit` | Maximum entries per diagnostic category; default 100 |

Timestamp formats are `iso8601`, `unix_s`, `unix_ms`, and `chrome_us` (microseconds
since 1601 UTC). Naive timestamps require an explicit `UTC` or fixed offset such as
`+08:00`; the machine's timezone is never inferred. Precision finer than
microseconds is rejected. URL case, query strings, percent encoding and title
whitespace remain significant unless an applicable normalization is configured.

## Scoring policy

Each expected record contributes at most one true positive (TP). An exact key and
correct selected fields yield a TP. An unknown key or wrong field values yield a
false positive (FP). Every expected record without a correct match yields a false
negative (FN). Therefore a record with a changed title produces both one FP and
one FN. This measures record-level fidelity, rather than counting an exported row
as correct solely because its ID exists.

```text
precision = TP / (TP + FP)
recall    = TP / (TP + FN)
F1        = 2*TP / (2*TP + FP + FN)
```

Undefined denominators produce 0. Empty, valid header-only exports score zero
recall when truth is nonempty. Bad headers, invalid normalized values, malformed
rows and ambiguous identities fail evaluation. With `count-fp`, one exact duplicate
candidate may match the truth and all remaining duplicate rows count as FP;
candidate order cannot improve or worsen the score.

The saved evaluation contains the original export and truth SHA-256, effective
options, evaluator version, matching policy, counts, scores and `diagnostics`.
Diagnostics record resolved headers, selected/unscored fields, row totals, missing
keys, unexpected keys and mismatched field names. Lists are capped, with complete
category counts and a truncation flag. Raw evidence and exports remain unchanged.

The optional `diagnostics` property extends the existing version-1.0 evaluation
contract. Old reports load with `diagnostics=null`; teammates should use this
branch's regenerated schema when reading new reports, because older strict readers
will reject the new property. Existing `demo-csv` behavior remains available.

## Record an actual tool attempt

Use the same adapter options when recording, so the archived evaluation is linked
to the preserved original export:

```powershell
python -m synthdfbench record-run experiments\EXP-YOUR-TEST\cases\CASE-YOUR-CONTROL --tool Autopsy --tool-version YOUR-TESTED-VERSION --settings-file actual-settings.json --status success --results autopsy-history.csv --evaluate --evaluator autopsy-csv --evaluator-options examples/autopsy-browser-options.json
```

Create `actual-settings.json` from the ingest/export settings actually used. A
`success` status describes execution, not perfect accuracy. Record failed attempts
with `--status failed --error "Observed error"` and no results/evaluation. A partial
attempt can retain valid exported rows and a score, together with `--error`.

## Robustness and tool comparisons

Existing `report-experiment` retains every attempt for one experiment. The new
command aggregates one or more verified experiments, including different seeds:

```powershell
python -m synthdfbench report-robustness experiments\EXP-SEED42 experiments\EXP-SEED43 --tool Autopsy --report-id REPORT-AUTOPSY-ROBUSTNESS
```

Defaults read `results/<experiment-ID>/runs`. For custom locations, repeat
`--runs-dir` once per experiment in the same order. The result directory contains
`report.json`, `report.csv`, `attempts.csv`, `report.md` and `checksums.sha256`; existing snapshots
cannot be overwritten.

Compatible groups keep generator/mutator versions and options, tool version and
settings, input kind, evaluator version/options/matching policy, and severity.
Evidence-input comparisons also keep the image builder configuration. Unknown
tool metadata stays isolated. Seeds are retained, while scores can be pooled
across compatible seeds. Reports provide pooled confusion counts and micro scores,
macro scores, attempt/seed counts and eligible control changes. Failed, missing
and unscored attempts have no invented numeric score. All source snapshots remain
in JSON for audit. Repeated attempts are retained, so pooled results are descriptive
across attempts and do not imply independent samples or confidence intervals.

Severity is the requested mutation parameter, not a promised fraction of lost
records. Member 3 logs requested and effective severity; inspect `mutation.json`
when interpreting rounding and the actual byte damage. A clean-truth FN does not
establish physical recoverability after destructive damage. A future post-mutation
recoverability oracle must define a separate task rather than infer its answer
from another tool's output.

## Runnable integration examples

```powershell
python examples/member5_demo.py
python examples/member5_demo.py --member3 --output-dir demo-output/member5-member3
```

Each uses two seeds, an unchanged control, three severities, preserved exports/run
records and a robustness report. Output directories must be fresh. Exports are
read from the mutated database by SQLite `SELECT`; they are **integration smoke
tests**, not Autopsy or forensic recovery measurements. The first intentionally
demonstrates title fidelity; the second exercises Member 3's real page mutation
and records reader errors separately. Generated data is ignored by Git.

## Team interfaces and remaining work

| Owner | Shared boundary |
|---|---|
| Member 1 | Existing `evaluate_case`, `record_tool_run` and new `generate_robustness_report` can be called from an API or frontend |
| Member 2 | Framework `GroundTruth`: unique string IDs and scalar semantic fields; specify timestamp units/timezone |
| Member 3 | Standalone history/visits profiles and page mutations; integrated WAL-tail truncation has independent retained-prefix expectations |
| Member 4 | Manifest/case hashes remain authoritative; `fat16-image` supplies real MBR/FAT16 images, while `zip-bundle` remains transport |
| Member 5 | Validate actual exports and source attribution, record complete outcomes, then generate comparison tables, curves and failure analysis |

The frontend displays evaluation diagnostics and correction-qualified attempts
using the same scoring services. See [study analysis](member5-analysis.md) for
case-balanced summaries, repeated attempts, coverage and failure interpretation.
AXIOM/FTK support requires actual export examples and remains future work.
