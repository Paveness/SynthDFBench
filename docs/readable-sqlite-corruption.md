# A readable SQLite corruption experiment

Use **sqlite-demo-title-bitflip** for the first Autopsy export-and-score exercise.
It changes data bytes while preserving a readable database. The earlier
sqlite-tail-truncate operator remains available for testing unreadable inputs;
its old cases are not repaired or overwritten by this update.

## Why the previous exercise failed

The truncated file has fewer pages than the database expects. On the tested
case, ordinary SQLite queries fail with `database disk image is malformed`.
Autopsy identifies the SQLite signature but cannot populate its table dropdown.
In the inspected Autopsy 4.23.1 installation, clicking Export with an empty
dropdown passes a null table name to Java's File constructor at SQLiteViewer
line 296. That produces the separate NullPointerException before CSV export.

Changing a page-count header alone does not rebuild references to removed pages.
This update does not patch Autopsy or reinterpret existing truncation experiments.
It provides a different, explicitly named fault model for a readable-input test.

## What changes, and why

1. Check that the source is a valid, closed, standalone sqlite-demo database.
   WAL/journal files, alternate schemas, extra indexes and triggers are rejected.
2. Follow the active visits table b-tree to locate each live record. A simple
   text search is unsafe because SQLite can retain stale copies in free space.
3. Shuffle record candidates using the mutation seed. Change the first
   `ceil(severity * record_count)` candidates; higher severities include the
   lower-severity selection when the source and mutation seed are the same.
4. Flip bit 0 of the first byte of each selected title: `S` (0x53) becomes
   `R` (0x52), so `Synthetic page 12` becomes `Rynthetic page 12`.
5. Write a separate file with exactly the same size. The original header,
   page pointers, row IDs, indexes and all other bytes remain unchanged.
6. Require SQLite integrity_check to pass, and query every row to verify that
   only the intended titles changed. Failed checks prevent case publication.
7. Log each byte offset, one-byte length, record ID and before/after value.
   The core keeps the original ground truth and records the file hashes.

The implementation supports the demo's UTF-8, inline records and visit counts
1 through 9. It is not a generic patcher for real browser databases or overflow
records. SQLite's [record-format specification](https://www.sqlite.org/fileformat.html#record_format)
defines the payload and integer encodings used by the checks.

## Generate the new pair

From your project directory with the virtual environment activated:

~~~cmd
python -m synthdfbench generate --config examples/sqlite-demo-title-bitflip.toml --severity 0 --case-id CASE-BITFLIP-CONTROL
python -m synthdfbench generate --config examples/sqlite-demo-title-bitflip.toml --severity 0.2 --case-id CASE-BITFLIP-020
python -m synthdfbench validate cases\CASE-BITFLIP-CONTROL
python -m synthdfbench validate cases\CASE-BITFLIP-020
~~~

If the update already generated these cases, open them as they are. Existing
case IDs are protected; choose fresh IDs for a new generation. Do not reuse an
Autopsy case that still references the old truncated file.

## Test in Autopsy

1. Create a fresh Autopsy case for the new control. Add only
   `cases/CASE-BITFLIP-CONTROL/artifacts/mutated/history.sqlite` as Logical Files.
2. Use File Type Identification and the same settings for both conditions.
3. Select history.sqlite, open Application, and select visits. Expect 200 rows.
4. Export the visits table using its CSV control. Save it in the project
   directory as `autopsy-bitflip-control.csv`.
5. Repeat in another fresh Autopsy case with
   `cases/CASE-BITFLIP-020/artifacts/mutated/history.sqlite`. Expect 200 rows,
   including 40 titles starting with Rynthetic. Save `autopsy-bitflip-020.csv`.
6. If no table is selected, capture the problem instead of pressing Export.
   The external Autopsy empty-selection bug is not changed by this update.

Autopsy's [Application viewer documentation](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/content_viewer_page.html)
covers SQLite table viewing and CSV export. A driver compatibility check is
useful supporting evidence; it does not replace the actual GUI run and export.

## Score the actual exports

~~~cmd
python -m synthdfbench evaluate cases\CASE-BITFLIP-CONTROL --results autopsy-bitflip-control.csv --output bitflip-control-evaluation.json
python -m synthdfbench evaluate cases\CASE-BITFLIP-020 --results autopsy-bitflip-020.csv --output bitflip-020-evaluation.json
~~~

If Autopsy exports all stored fields faithfully, the existing strict evaluator
will produce these results against the ORIGINAL ground truth:

| Condition | Exported rows | Exact matches | FP | FN | Precision / recall / F1 |
|---|---:|---:|---:|---:|---|
| Control | 200 | 200 | 0 | 0 | 1.0 / 1.0 / 1.0 |
| Bit-flip 0.2 | 200 | 160 | 40 | 40 | 0.8 / 0.8 / 0.8 |

The 40 incorrect titles were introduced by SynthDFBench. Exporting those stored
values accurately is not an Autopsy parsing error. These scores describe exact
field fidelity to the pre-mutation records, not a 20% record-recovery failure.
The experiment verifies the pipeline and its ability to detect known changes.
It does not show whether a forensic recovery algorithm can reconstruct missing
pages or recover the original title characters.

Keep tool errors as separate observations with scores N/A when no usable export
exists. Preserve original exports, and do not reuse the earlier CSV mistakenly
associated with the truncated case.

## Implementation checks

~~~cmd
python -m unittest tests.test_sqlite_demo_title_bitflip -v
python -m unittest discover -s tests -v
~~~

The focused checks cover exact physical changes, all queried fields, source
preservation, zero/full severity, seeded selection, rounding, small/large pages,
multi-level b-trees, rejected inputs, protected outputs, publication failure and
CLI generation/export scoring. Test CSVs are diagnostics, not Autopsy results.
