# SynthDFBench — Member 3 Mutation Engine

This project creates controlled damage in synthetic SQLite browser-history
artifacts. It produces mutated copies, records exactly what changed, and
compares the resulting SQLite-visible records with the original semantic ground
truth. It supports standalone databases and database-plus-WAL pairs.

The assignment includes **five mutation operators, 54 prepared cases, two WAL
fixture types, and 85 tests**. Forensic-tool recovery evaluation is performed
separately by Members 4 and 5; the included verification reports measure normal
SQLite query visibility.

## What each operator does

| Module | Mutation | Meaning of severity |
| --- | --- | --- |
| `mutations.database_truncation` | Removes complete pages from the database tail, preserving page 1 | Fraction of non-header pages removed |
| `mutations.partial_page_overwrite` | Writes 64 zero bytes on selected `urls`/`visits` table-leaf pages | Fraction of eligible data pages overwritten |
| `mutations.wal_tail_truncation` | Removes complete latest committed WAL transactions | Fraction of committed transactions removed |
| `mutations.wal_partial_frame` | Cuts bytes from the final WAL frame, leaving it incomplete | Fraction of final-frame bytes removable while leaving at least one byte |
| `mutations.wal_payload_overwrite` | Writes 64 zero bytes in selected historical table-leaf WAL frames | Fraction of eligible frames overwritten |

Severity ranges from 0 to 1 and uses rounding down. The logs record both requested
and effective severity. Zero severity is an exact control; small positive values
can round to no change. Overwrite operators use a private seeded random generator.
Tail and partial-frame operators are deterministic and only log the seed.

Each overwrite starts at a live cell and can span neighboring cells or
freeblocks. Database/page headers and cell-pointer arrays are preserved.
WAL frame ownership is established at each committed snapshot using DBSTAT,
rather than only the final database state.

## Project structure

```text
synthdfbench/
├── README.md
├── requirements.txt
├── mutations/                 Mutation operators and validation helpers
├── generators/sqlite/         Browser-history generator and WAL fixture builders
├── ground_truth/              Semantic ground-truth generation
├── verification/              Verification of valid and damaged WAL pairs
├── experiments/               Benchmark runners and case-catalog builder
├── test_scripts/              Automated tests and standalone database verifier
├── work/test_a/               Required clean baseline and its ground truth
├── work/member3/              Prepared cases, WAL fixtures, and result summaries
├── MEMBER3_CASE_INDEX.json    Case paths, hashes, parameters, and ground-truth links
├── VALIDATION.json            Test and case-validation results
└── MANIFEST.json              SHA-256 manifest for this assignment package
```

The ZIP excludes Python environments, caches, temporary files, and transfer notes.
A working `.venv-pc` environment is retained in the local project for convenience.

## Setup

Use **Python 3.12**. SQLite must support `sqlite3.deserialize` and
`SQLITE_ENABLE_DBSTAT_VTAB`. Missing DBSTAT produces a clear error.
Faker is the dependency used by the supporting browser-history generator.

Open PowerShell in the `synthdfbench` folder. If the working `.venv-pc` environment
already exists, skip the following setup commands. After extracting the ZIP on a
new machine, run:

```powershell
py -3.12 -m venv .venv-pc
.\.venv-pc\Scripts\python.exe -m pip install -r requirements.txt
```

All commands below run from the project root and use that environment directly.
Always choose **new output folders**; mutation outputs and reports are not replaced.

## Run the tests

```powershell
.\.venv-pc\Scripts\python.exe -m unittest discover -s test_scripts -p "test_*.py" -v
```

Expected: **85 tests pass**. Tests create isolated temporary fixtures and do not
regenerate the supplied case databases. They cover byte ranges and hashes,
seed reproducibility, file preservation, WAL checksums, transaction boundaries,
both checksum byte orders, and 512/4,096/65,536-byte pages.

## Create standalone database mutations

The supplied clean baseline is `work/test_a/clean.db`; its expected records are
in `work/test_a/ground_truth.json`. Standalone operators reject WAL/journal
sidecars and require a closed DELETE-mode database.

Remove tail pages:

```powershell
.\.venv-pc\Scripts\python.exe -m mutations.database_truncation `
  --input work/test_a/clean.db `
  --output work/member3/custom_truncation_020/corrupted.db `
  --severity 0.2 --seed 12345
```

Overwrite selected data pages:

```powershell
.\.venv-pc\Scripts\python.exe -m mutations.partial_page_overwrite `
  --input work/test_a/clean.db `
  --output work/member3/custom_overwrite_020/corrupted.db `
  --severity 0.2 --seed 999
```

Both commands write a new database and sibling `mutation.json`. Verify a case:

```powershell
.\.venv-pc\Scripts\python.exe -m test_scripts.verify_ground_truth `
  work/member3/custom_overwrite_020/corrupted.db `
  work/test_a/ground_truth.json `
  --json work/member3/custom_overwrite_020/verification.json
```

## Create WAL mutations

Use the supplied offline fixture `work/member3/wal_fixture_seed12345/history.db`
with its adjacent `history.db-wal`. It contains 20 uncheckpointed title updates.
WAL operators copy the main database unchanged and mutate only the WAL.

Remove complete latest transactions:

```powershell
.\.venv-pc\Scripts\python.exe -m mutations.wal_tail_truncation `
  --input work/member3/wal_fixture_seed12345/history.db `
  --output-dir work/member3/custom_wal_tail_020 --severity 0.2
```

Leave the final frame incomplete:

```powershell
.\.venv-pc\Scripts\python.exe -m mutations.wal_partial_frame `
  --input work/member3/wal_fixture_seed12345/history.db `
  --output-dir work/member3/custom_wal_partial_020 --severity 0.2
```

Overwrite WAL payloads:

```powershell
.\.venv-pc\Scripts\python.exe -m mutations.wal_payload_overwrite `
  --input work/member3/wal_fixture_seed12345/history.db `
  --output-dir work/member3/custom_wal_payload_020 `
  --severity 0.2 --seed 999 --checksum-policy preserve
```

The payload checksum policies are:

- `preserve`: original checksum fields remain unchanged. SQLite can stop reading
  at the first invalid frame and fall back to an earlier valid commit.
- `recompute`: cumulative checksum fields are updated and logged. Altered page
  data can then be accepted by WAL validation while still damaging records.

Each WAL case contains `corrupted.db`, `corrupted.db-wal`, and `mutation.json`.
Use the damaged-WAL verifier for either policy or partial-frame cases:

```powershell
.\.venv-pc\Scripts\python.exe -m verification.wal_damage_ground_truth `
  work/member3/custom_wal_payload_020/corrupted.db `
  work/member3/wal_fixture_seed12345/ground_truth.json `
  --json work/member3/custom_wal_payload_020/verification.json
```

`verification.wal_ground_truth` is the strict alternative for fully valid WALs.
Both WAL verifiers open disposable copies and preserve the source pair.

## Create fixtures and run a benchmark

The existing mixed fixture, `work/member3/wal_mixed_fixture_seed12345/`, has
20 transactions and 336 frames. Each transaction updates two titles, deletes
one URL and its visits, and inserts a new URL with one visit. The final state
still contains 1,000 URLs. Its `fixture.json` records all operations and commit
boundaries; its own `ground_truth.json` describes the final committed state.
The builders canonicalize synthetic WAL salts and checksums for repeatability;
byte-for-byte regeneration assumes the same runtime versions as `VALIDATION.json`.
This canonicalization is not applied to mutation outputs or acquired evidence.

Create a new mixed fixture and damage matrix:

```powershell
.\.venv-pc\Scripts\python.exe -m generators.sqlite.wal_mixed_fixture `
  --input work/test_a/clean.db --ground-truth work/test_a/ground_truth.json `
  --output-dir work/member3/custom_mixed_fixture_seed999 `
  --transactions 20 --updates-per-transaction 2 --seed 999

.\.venv-pc\Scripts\python.exe -m experiments.wal_damage_benchmark `
  --fixture-dir work/member3/custom_mixed_fixture_seed999 `
  --output-dir work/member3/custom_mixed_benchmark_seed999 `
  --severities 0 0.1 0.5 1 --seeds 12345 999
```

`generators.sqlite.wal_fixture` builds the simpler title-only fixture using the
same arguments except `--updates-per-transaction`. The supporting generator is
`generators.sqlite.generator.generate(profile, records, seed, out_dir)`.

Benchmark outputs include case folders, `summary.json`, and `SUMMARY.md`.
Byte audits reconstruct mutations from their logs. For WAL-prefix loss, expected
records are independently derived from the fixture operation log. For payloads
with recomputed checksums, record outcomes are measured rather than predicted.

## Use the prepared results

| Prepared result group | Cases |
| --- | ---: |
| `truncation_000` and `truncation_010` | 2 |
| `overwrite_000` and `overwrite_010` | 2 |
| `wal_tail_benchmark_seed12345/` | 6 |
| `wal_damage_titles_seed12345/` | 22 |
| `wal_damage_mixed_seed12345/` | 22 |

All groups are under `work/member3/`. `MEMBER3_CASE_INDEX.json` associates each
case with its exact ground truth and file hashes. After adding cases under
`work/member3/`, create a new catalog:

```powershell
.\.venv-pc\Scripts\python.exe -m experiments.build_case_catalog `
  --output work/member3/case_index_updated.json
```

Verification categories are **intact**, **modified**, **missing**, and **extra**.
Verifier exit status 1 indicates differences or damage and is expected for
corrupted cases. Benchmark exit status 0 means its defined audits and applicable
expectations passed; it does not mean the database is undamaged.

Keep each database and its WAL together. Use the ground truth linked by the
catalog, preserve the original cases, and run forensic tools on working copies.
A record missing from normal SQLite queries may still be recoverable. A later
page version may also hide an earlier physical overwrite. These reports do not
claim forensic recovery rates.

The current scope is synthetic browser-history SQLite artifacts loaded into
memory. Clean WAL inputs must be offline snapshots from a single valid generation;
live acquisitions, reset histories, other artifact families, and large-file
streaming are outside this implementation.
