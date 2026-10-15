# Your first SQLite corruption plugin

For a readable Autopsy export-and-score exercise, start with the
[title bit-flip walkthrough](readable-sqlite-corruption.md).
The truncation experiment below deliberately produces an unreadable input in
the tested Autopsy/SQLite workflow. It remains useful as an error-handling test;
lowering severity does not guarantee that the table viewer can open the file.

You already checked that the evaluator can recognize correct records, a missing
record, and a wrong field. This plugin changes the actual database bytes before
the forensic tool examines them.

The plugin is named **sqlite-tail-truncate**, version **1.0.0**. Its implementation
is in **src/synthdfbench/plugins/sqlite_tail_truncate.py**.

## What the operation means

A SQLite file is divided into equal-sized pages. This plugin cuts whole pages
off the end of a copy. Page 1 and all retained bytes remain exactly as generated.
The database header still describes the original database: the plugin does not
repair it after truncation.

The fault model is **a static evidence file whose trailing pages are missing**,
such as a controlled incomplete-copy experiment. This is a defined synthetic
fault model. It is not evidence that a normal SQLite transaction interruption
would cause the same damage, or that the severity represents real-world frequency.

SQLite's [official file-format specification](https://www.sqlite.org/fileformat.html)
describes page boundaries, the 100-byte database header, and the page-size field
at byte offset 16. Page numbers start at 1. A stored page-size value of 1 means
65536 bytes; the plugin handles that special case.

## Step 1: define severity before writing code

For a database containing N pages:

~~~text
eligible pages = N - 1
removed pages  = ceiling(severity × eligible pages)
remaining pages = N - removed pages
new file size  = remaining pages × page size
~~~

The eligible pages exclude page 1, which contains the main header.
For example, a SIX-page file has five eligible pages:

| Requested severity | Pages removed | Pages retained |
|---|---:|---:|
| 0 | 0 | 6 |
| 0.2 | 1 | 5 |
| 0.4 | 2 | 4 |
| 1.0 | 5 | 1 |

This table is an illustration, not a promise about the page count of your case.
The log records the actual count for each generated database.

The purpose is to make every setting measurable and repeatable. Severity 0.2
does not imply 20% of records disappear. Pages may contain records, indexes,
schema information, or other structures. The forensic tool's recovery is what
the experiment measures.

Rounding matters for small files. In a three-page database, severity 0.2 and 0.5
both remove one page. The plugin records the actual removed fraction. It uses
decimal arithmetic so a floating-point artifact does not accidentally round an
exact seven-page removal up to eight.

## Step 2: check the clean input

The helper inspect_standalone_sqlite:

1. Rejects adjacent WAL, SHM, or rollback-journal files.
2. Checks the SQLite signature and page size.
3. Requires rollback-mode header values and whole pages.
4. Checks a valid header page count against the physical size.
5. Runs SQLite integrity_check through a read-only, immutable connection.

The purpose is to begin with a known valid, self-contained input. Otherwise a
pre-existing error or missing sidecar could be confused with damage introduced
by this plugin. The input must be closed and static throughout generation.

This first implementation accepts exactly one file in the artifact bundle.
It deliberately rejects WAL mode even when a WAL file is currently absent.
A one-page database supports severity zero only; positive severity needs at least
two pages so the first page can be preserved.

The SQLite connection uses mode=ro and immutable=1. See SQLite's
[URI filename documentation](https://www.sqlite.org/uri.html) for these options.
The immutable assumption is suitable for the generated, closed input required here.

## Step 3: copy before changing bytes

The mutate method creates the destination file exclusively, copies the source,
flushes the copy, and calls truncate(new_size) on that destination handle.

The purpose is to preserve the original evidence. The plugin rejects an output
path equal to the source and refuses to overwrite any existing output file.
The orchestrator also hashes the clean input before and after mutation.

No SQL DELETE operation is used. The physical file becomes shorter while its
retained bytes stay unchanged.

## Step 4: record exactly what happened

The returned MutationChange has:

| Field | Interpretation |
|---|---|
| operation | truncate |
| file | Path to the affected artifact within its stage |
| offset | Zero-based byte position where deletion starts in the original file |
| length | Number of original bytes removed |
| details.page_size_bytes | Size of one SQLite page |
| details.first_removed_page / last_removed_page | Inclusive, one-based deleted page range |
| details.original_page_count / remaining_page_count | Physical page counts |
| details.actual_fraction_of_eligible_pages | Actual removed fraction after rounding |
| details.header_updated | false: the original header was retained |

The purpose is to connect a result to a precise physical change.
The core then places this description into mutation.json and adds the before
and after SHA-256 hashes itself. The plugin does not create its own manifest
or overwrite the semantic ground truth.

Severity zero produces an identical copy and an empty changes list.
The truncation location is always the tail, so the mutation seed does not choose
the location. The root seed still controls the generated data.

## Step 5: register the component

default_registry() in **src/synthdfbench/plugins/registry.py** imports the class
and registers it under the mutator category.

The purpose is to let the existing CLI select it by name. The CLI, pipeline,
manifest schema, and evaluator do not need a new special-case branch.
You can inspect registration with:

~~~cmd
python -m synthdfbench plugins
~~~

## Step 6: check the implementation

With your existing virtual environment active, from the project directory:

~~~cmd
python -m unittest tests.test_sqlite_tail_truncate -v
python -m unittest discover -s tests -v
~~~

The first command runs 16 focused tests. The second runs all 49 tests: the original
33 plus the new 16. Tests use temporary synthetic databases.

They check the physical output against the original bytes, preserve the clean
hash and page 1, verify zero and maximum severity, exercise rounding and 65536-byte
pages, reject unsupported/corrupt inputs, and run the plugin through the CLI.
The CLI test checks that the ZIP contains the mutated copy and that both the
control and damaged case still pass framework case validation.

The purpose is to catch implementation errors before interpreting any tool result.
An intentionally corrupted SQLite file can pass SynthDFBench validation:
that command verifies its saved package, provenance, and expected hashes.
It does not require the deliberately damaged database to pass SQLite integrity_check.

## Step 7: generate a matched control and damaged case

The example recipe contains 200 records so there are more pages to work with.
Both commands use the same recipe and root seed; only severity and the run ID differ.
Run these commands in Windows Command Prompt with (.venv) active:

~~~cmd
python -m synthdfbench generate --config examples/sqlite-tail-truncate.toml --severity 0 --case-id CASE-TRUNCATE-CONTROL
python -m synthdfbench generate --config examples/sqlite-tail-truncate.toml --severity 0.2 --case-id CASE-TRUNCATE-020
python -m synthdfbench validate cases\CASE-TRUNCATE-CONTROL
python -m synthdfbench validate cases\CASE-TRUNCATE-020
type cases\CASE-TRUNCATE-020\mutation.json
~~~

Existing case IDs are protected. Choose a new ID if you repeat the experiment.
Do not compare this 200-record case to your earlier 10-record baseline.

The purpose is a fair comparison: the same original records, with a documented
change to the test copy. Expect different case IDs and timestamps in the metadata.
For severity zero, clean and mutated hashes should match. For positive severity,
they should differ, and the mutated file should be shorter by the logged length.

## Step 8: examine each case in Autopsy

Use a separate Autopsy case for each condition. Import only its
**artifacts/mutated** directory as Logical Files. Keep the framework's clean
copies, ground truth, and mutation log outside the tool's evidence input.

For the undamaged control, inspect the visits table and export its actual records.
For the damaged case, record whether the same procedure succeeds, returns partial
results, or reports an error. A viewer that relies on ordinary SQLite queries may
reject the shortened database completely.

If an actual export contains the expected columns and matching field formats:

~~~cmd
python -m synthdfbench evaluate cases\CASE-TRUNCATE-CONTROL --results autopsy-truncate-control.csv --output truncate-control-evaluation.json
python -m synthdfbench evaluate cases\CASE-TRUNCATE-020 --results autopsy-truncate-020.csv --output truncate-020-evaluation.json
~~~

Use only exports actually produced by the tool. If it cannot open the database
or produce an export, record a failed/error tool run, its message, version, settings,
and screenshot. Do not manufacture an empty CSV and present that as a successful
analysis with zero recovery. The current evaluation schema does not model failed
tool runs; keep that status in your experiment notes.

Do not change the exported rows for this experiment. Your previous edited-CSV
tests remain evaluator tests; here the deliberate change occurs in the database
before Autopsy examines it.

Autopsy's official documentation covers
[logical-file data sources](https://www.sleuthkit.org/autopsy/docs/user-docs/4.22.1/ds_page.html)
and [SQLite table viewing/export](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html).

## What you can claim after this experiment

You can describe the measured behaviour of the tested tool version and procedure
on the documented tail-truncation cases. The original database may be only partly
recoverable; the original ground truth does not assert all records remain present.
This plugin does not identify which logical records occupy the deleted pages.

The fault is page-aligned, but page contents are not classified before truncation.
It is an initial structural corruption operator, not yet a model of selected
browser-history records, a WAL-specific failure, or observed real-world failure
frequencies. The generator still uses the custom demo visits schema.

