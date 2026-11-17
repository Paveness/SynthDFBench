# SQLite WAL committed-prefix extraction

This synthetic exercise tests active Chrome-style `urls` rows when some latest
committed write-ahead-log (WAL) transactions are absent. A WAL is a companion
file that may contain committed changes not yet checkpointed into the main
SQLite database. The two adjacent files must be handled together. This is not
deleted-record carving, WAL-remnant carving or a general recovery benchmark.

The contributed Member 3 fixture starts with 20 known URL records and makes 10
separate title updates to distinct records. The tail operator removes complete
latest transactions: severity 0.5 removes 5, so the variant still has 20 active
rows, 5 retained updates and 5 titles reverted relative to the control; the other 10 rows were never updated. At severity 1 only the valid
32-byte WAL header remains. Severity is rounded down by whole transactions;
positive values too small to remove one are rejected. The unchanged control
retains all 10. The generator requires at least as many records as transactions,
with 1–999 transactions.

Member 1's integration registers the contributed components, makes their
database/WAL pair travel together, derives and checks expected answers, validates
contracts and connects the same services to CLI and GUI. Member 3's fixture,
parser and mutation algorithms remain the contributed implementations. The
existing Member 5 matcher performs the fixed CSV comparison.

## Generate and inspect

Install the optional Member 3 dependencies as described in setup. In Windows
Command Prompt, from the repository, choose a fresh experiment ID:

```cmd
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-wal.toml --experiment-id EXP-WAL-EXAMPLE --severities 0.5
.venv\Scripts\python.exe -m synthdfbench validate-experiment experiments\EXP-WAL-EXAMPLE
.venv\Scripts\python.exe -m synthdfbench validate experiments\EXP-WAL-EXAMPLE\cases\CASE-WAL-EXAMPLE-M001
```

The control is `cases\CASE-WAL-EXAMPLE-CONTROL` and the variant is
`cases\CASE-WAL-EXAMPLE-M001` under that experiment. Each contains
`artifacts\mutated\history.sqlite` **and** `history.sqlite-wal` in the same
folder. Their corresponding clean pair is in `artifacts\clean`. The ZIP
contains exactly the mutated pair; FAT16 packaging is also available. Neither
contains the answer, transaction ledger or ground truth. Keep both files adjacent
and work from copies when examining them: opening a live WAL pair in SQLite can
create an SHM file or checkpoint changes.

On the dashboard choose **Create experiment**, the **Chrome URL database + WAL**
generator and **Remove latest WAL transactions** mutation. Set records to 20,
transactions to 10, severity to 0.5, and generate. The inspector lists both
artifact paths, retained and total commits, expected row count and task digest.
The built-in standalone SQLite extractor does not support WAL pairs: use an
external tool. The unchanged Member 3 fixture uses SQLite file URIs internally;
choose an output path without `#`, `?` or `%` for its owned temporary folder.

## Define the answer before observing a tool

`ground_truth.json` describes the original fully committed state, before damage.
`expected_results.json` separately records the generated baseline, the validated
transaction ledger and the expected state after the actual retained WAL prefix.
The framework parses and compares the clean and changed bytes, replays the
retained transactions, and checks that prediction using SQLite on disposable
copies. It checks the original truth, byte ranges and hashes as well. These
expectations are written before any external export is supplied. Manifest 1.1
checksums the expectation; legacy manifest 1.0 cases remain readable. Hashes
detect accidental changes but are not signatures against an attacker able to
replace all documents.

## Test, score and record

In the external tool, explicitly test whether its method reads both the main
database and adjacent WAL. Do not assume that Autopsy or another application
does so automatically. Export the **`urls`**, not `visits`, table as UTF-8 CSV
with these raw columns: `id,url,title,visit_count,last_visit_time`. The last
column is the raw Chrome timestamp in microseconds since 1601-01-01 UTC. The
fixed evaluator matches ID and compares all four other fields, normalizing that
timestamp exactly to UTC. A wrong row counts as one false positive and one false
negative; an extra duplicate counts as a false positive. Output row order does
not matter. Correct exports of both the control and variant should each score
TP 20, FP 0, FN 0 and F1 1.0 against their own predeclared states. Those are
predictions, not observed tool results.

After producing a real export, substitute its actual path and tool details:

```cmd
.venv\Scripts\python.exe -m synthdfbench evaluate experiments\EXP-WAL-EXAMPLE\cases\CASE-WAL-EXAMPLE-M001 --results C:\path\to\variant-urls.csv --evaluator sqlite-wal-urls-csv
.venv\Scripts\python.exe -m synthdfbench record-run experiments\EXP-WAL-EXAMPLE\cases\CASE-WAL-EXAMPLE-M001 --tool "Your tool" --tool-version "actual version" --status success --results C:\path\to\variant-urls.csv --evaluate --evaluator sqlite-wal-urls-csv --input-kind artifact
.venv\Scripts\python.exe -m synthdfbench report-experiment experiments\EXP-WAL-EXAMPLE --tool "Your tool"
```

Use `--input-kind evidence` only if the packaged evidence was actually used;
otherwise `artifact` denotes the recorded database/WAL artifact bundle. Record
the control separately using its own case and export. The report shows the task,
expected-results digest, observations and scores. Its ground-truth digest still
identifies the original pre-damage truth. A failed attempt without an export is
recorded with `--status failed --error "actual reason"` and no score.

A database-only negative control can score lower because it may omit retained
WAL updates. If you test it, explicitly describe the omission in the actual tool
settings and notes, and recognize that the artifact inventory still identifies
the saved pair; recording cannot prove which files the tool read. Distinct test
settings prevent grouping that attempt with one that used the complete pair.
Never describe a synthetic export or predicted score as an actual Autopsy run.

To reproduce an existing case in the same runtime, use `python -m synthdfbench
reproduce <case-directory> --output-dir <fresh-output-directory>`. Reproduction
checks the artifact and package bytes and the semantic expected state; it does not
promise byte identity across different SQLite or dependency versions.
