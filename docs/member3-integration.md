# Member 3 source integration

The reviewed teammate generator and mutation engine are isolated under
`src/synthdfbench/contrib/member3/`. The framework bridges are in
`src/synthdfbench/plugins/member3.py`.

| Framework plugin | Role | Severity |
| --- | --- | --- |
| `sqlite-chrome-history` | Generate a synthetic Chrome-style `urls`/`visits` database | Generator option: `records`, default 1,000 |
| `member3-database-truncation` | Remove whole tail pages while retaining page 1 | Fraction of non-header pages, rounded down |
| `member3-partial-page-overwrite` | Zero one 64-byte live-cell window on each selected data leaf page | Fraction of eligible `urls`/`visits` pages, rounded down |

These names keep Member 3's truncation behavior separate from the existing
`sqlite-tail-truncate`, which rounds upward. Small positive Member 3 severities
can produce no change. Severity describes physical damage, not an expected
record-loss percentage.

## Setup and a first case

Install the optional generator dependency from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[member3]'
```

The dependency is pinned to `faker==40.40.0`. Partial-page overwrite additionally
requires `sqlite3.deserialize` and a SQLite build with `SQLITE_ENABLE_DBSTAT_VTAB`.
The same prerequisites apply to the contributed WAL fixture and damage code.
Python's version number alone does not establish DBSTAT availability. Check the
actual interpreter used for the project:

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect(':memory:'); print(sqlite3.sqlite_version, hasattr(c, 'deserialize')); c.execute('CREATE VIRTUAL TABLE temp.check_pages USING dbstat(main)'); print('DBSTAT available'); c.close()"
```

Generate a case into a fresh output directory:

```powershell
.\.venv\Scripts\python.exe -m synthdfbench generate `
  --generator sqlite-chrome-history --records 1000 `
  --mutator member3-database-truncation --severity 0.25 `
  --seed 12345 --case-id CASE-CHROME-TRUNCATED --output-dir cases

.\.venv\Scripts\python.exe -m synthdfbench validate cases/CASE-CHROME-TRUNCATED
```

For overwrite, choose `--mutator member3-partial-page-overwrite`. Both bridges
support severity zero as an exact byte copy without DBSTAT discovery. Positive
overwrite fails clearly if DBSTAT is unavailable; it never guesses page ownership.

## Semantic contract and audit data

The framework scores one logical URL record per `urls` row. `record_id` is the
string form of the teammate's integer URL ID. Fields are `url`, `title`,
`visit_count`, and `timestamp`. The timestamp is the URL's last visit, converted
from Chrome microseconds since 1601 to implicit UTC in
`YYYY-MM-DDTHH:MM:SS` format. The generator uses the fixed UTC anchor
`2026-01-01T00:00:00+00:00`; its effective Faker version is recorded in ground-truth
notes. Ground truth is built from generated semantic records before mutation.

The teammate's `visit_ids` list is omitted from scored fields. A tool exporting
individual visits needs an adapter that deliberately aggregates or selects the
corresponding URL observations. These bridges do not claim per-visit coverage or
coverage of all Chrome History tables. The clean artifact retains the visits table.

The evidence bundle contains only `history.sqlite`. Raw generator truth and
upstream mutation sidecar JSON are created in fresh scratch directories, then
discarded after conversion. They are not included in tool input. The framework
owns the case-level `ground_truth.json`, `mutation.json`, manifests and hashes.

Each actual byte range becomes a typed `MutationChange`, including all original
per-range metadata in `details`. The complete upstream mutation report is retained
in a JSON envelope in `MutationLog.notes`:

```python
upstream_report = json.loads(mutation.notes)["member3_report"]
```

This preserves requested/effective severity, eligible-page inventory, hashes,
rounding definitions and random-selection details, including cases with no changed
ranges. Zero controls record `bridge_control_bypass: true` and exact before/after
hashes; they do not claim that upstream page discovery ran. Source databases and
their ground truth are preserved, and existing output files are never replaced by
the bridge.

## Included source and provenance

`PROVENANCE.json` beside the contributed source records the SHA-256 hashes of
both original ZIP archives and original/imported hashes for every imported Python
file. All 264 entries in Member 3's supplied archive manifest were independently
checked before import. All 212 case artifact files and all 54 ground-truth
associations also matched their catalog hashes during the archive audit.

The only source transformations are internal absolute import paths and the one
unittest mock target, prefixed with `synthdfbench.contrib.member3`, plus package
`__init__.py` files. Algorithms and validation rules are preserved. Both archives
contain identical copies of the shared generator, semantic-truth and standalone
verification source. No duplicate copy of those modules was imported.

Prepared databases, WAL files, generated reports, catalogs, virtual environments
and caches were excluded. No license file was supplied; the integration asserts
no additional license. The teammate's original README is retained verbatim as
[member3-handoff.md](member3-handoff.md); its example `work/` paths refer to the
original ZIP and are not prepopulated by this integration.

## WAL scope

The WAL parsers, five mutation operators, two fixture builders and benchmark
utilities are retained as contributed source. WAL generation and mutation are not
registered framework plugins yet. Their original module entry points can be
invoked using the `synthdfbench.contrib.member3` prefix, following the preserved
handoff documentation and fresh output directories.

Future WAL bridges must inventory the main database and WAL together, preserve
offline input pairs, and choose the catalog-linked final committed ground truth.
`baseline_ground_truth.json` describes the earlier checkpointed state and must not
be substituted for final committed truth. Original fixture regeneration was
validated with Python 3.12.14, SQLite 3.53.1 and Faker 40.40.0; byte hashes may
differ under other versions.

Member 3 verification reports measure normal SQLite query visibility. Missing
SQLite rows can still be recoverable by forensic tools. They are not forensic
recovery rates and should not be used as tool observations for scoring.

## Verification

The integration was checked with Python 3.12.14, SQLite 3.53.1 (DBSTAT enabled) and
Faker 40.40.0:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_member3_integration -q
.\.venv\Scripts\python.exe -m unittest discover `
  -s src/synthdfbench/contrib/member3/test_scripts -p 'test_*.py' -q
```

Seven integration tests and all 85 contributed tests passed. The integration tests
cover clean semantic truth, deterministic bytes, exact change reconstruction,
zero controls without DBSTAT discovery, evidence separation, source preservation,
provenance hashes and pipeline scoring using explicitly synthetic CSV observations.
Those synthetic CSV checks validate software integration; they do not demonstrate
forensic tool recovery. The unchanged upstream generator emits a Python
`ResourceWarning` for its one-shot database hash read when resource warnings are
enabled.
