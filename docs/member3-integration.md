# Member 3 source integration

The reviewed teammate generator and mutation engine are isolated under
`src/synthdfbench/contrib/member3/`. The framework bridges are in
`src/synthdfbench/plugins/member3.py`.

| Framework plugin | Role | Severity |
| --- | --- | --- |
| `sqlite-chrome-history` | Generate a synthetic Chrome-style `urls`/`visits` database | Generator option: `records`, default 1,000 |
| `member3-database-truncation` | Remove whole tail pages while retaining page 1 | Fraction of non-header pages, rounded down |
| `member3-partial-page-overwrite` | Zero one 64-byte live-cell window on each selected data leaf page | Fraction of eligible `urls`/`visits` pages, rounded down |
| `sqlite-chrome-wal` | Generate an offline database/WAL pair with committed title updates | Options: `records`, `transactions` |
| `sqlite-wal-tail-truncate` | Remove complete latest committed WAL transactions | Fraction of committed transactions, rounded down |
| `sqlite-wal-partial-frame` | Leave an incomplete final WAL frame | Fraction of removable final-frame bytes, rounded down |
| `sqlite-wal-payload-overwrite` | Zero selected table-leaf frame payload windows | Fraction of eligible frames, rounded down; preserve/recompute checksums |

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
file. These are hashes of exact bytes, including line endings. The original
integration record reports that all 264 supplied archive-manifest entries, all
212 case artifact files and all 54 ground-truth associations matched during the
archive audit. That historical audit does not establish that every recorded
source file is present in the current checkout.

The only source transformations are internal absolute import paths and the one
unittest mock target, prefixed with `synthdfbench.contrib.member3`, plus package
`__init__.py` files. Algorithms and validation rules are preserved. Both archives
contain identical copies of the shared generator, semantic-truth and standalone
verification source. No duplicate copy of those modules was imported.

### Preserve the recorded verifier bytes

The source check on 1 November 2026 found that Git's default LF conversion had
normalized `test_scripts/verify_ground_truth.py`. Restoring CRLF line endings,
with no final newline, reproduces its recorded imported SHA-256 exactly:
`b5e314952f3afe55a0b69ec13db38f8e47c6f109755644f5e606f9dd3e374963`.
Removing the documented package prefix from that restored file also reproduces
the recorded original-source SHA-256. The discrepancy was line-ending
normalization; the Python algorithm was unchanged.

The exact verifier path has a `-text !eol` exception in `.gitattributes` so its
recorded bytes survive Git staging, checkout and source archives. The default LF
policy remains in place for other text files. The provenance hashes and source
assertions are unchanged.

### Restored contributed utilities

Four source files listed in `PROVENANCE.json` were present locally but untracked
after the earlier generated-output ignore rule excluded their directory:

- `experiments/__init__.py`
- `experiments/build_case_catalog.py`
- `experiments/wal_benchmark.py`
- `experiments/wal_damage_benchmark.py`

These paths are relative to `src/synthdfbench/contrib/member3/`. The 3 November
2026 completion pass verified every file against its recorded imported SHA-256.
All 27 imported sources match, including these four utilities. They are included
in the working copy as source; their algorithms and provenance hashes are unchanged.

The root-generated-output rules in `.gitignore` are anchored to `/cases/`,
`/experiments/`, `/demo-output/` and `/results/`, allowing nested source packages
to be tracked. This prevents that exclusion from recurring. Exact byte validation
establishes the restored contents; it does not establish how their historical
omission occurred.

Prepared databases, WAL files, generated reports, catalogs, virtual environments
and caches were excluded. No license file was supplied; the integration asserts
no additional license. The teammate's original README is retained verbatim as
[member3-handoff.md](member3-handoff.md); its example `work/` paths refer to the
original ZIP and are not prepopulated by this integration.

## WAL scope

The WAL parsers, mutation operators and two fixture builders remain unchanged as
contributed source. The benchmark utilities listed above are restored. Framework
bridges now register one title-update fixture generator and three WAL mutations;
see [the WAL workflow](sqlite-wal.md). The mixed-transaction fixture remains a
contributed module entry point under the `synthdfbench.contrib.member3` prefix.

The WAL bridges inventory the main database and WAL together, preserve
offline input pairs, and choose the final committed ground truth.
`baseline_ground_truth.json` describes the earlier checkpointed state and must not
be substituted for final committed truth. Original fixture regeneration was
validated with Python 3.12.14, SQLite 3.53.1 and Faker 40.40.0; byte hashes may
differ under other versions.

Member 3 verification reports measure normal SQLite query visibility. Missing
SQLite rows can still be recoverable by forensic tools. They are not forensic
recovery rates and should not be used as tool observations for scoring.

## Verification

The original integration record reports checks with Python 3.12.14, SQLite
3.53.1 (DBSTAT enabled) and Faker 40.40.0:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_member3_integration -q
.\.venv\Scripts\python.exe -m unittest discover `
  -s src/synthdfbench/contrib/member3/test_scripts -p 'test_*.py' -q
```

That record reports seven integration tests and all 85 contributed tests passing.
The completion pass reruns these checks against the current working copy using
the local DBSTAT-capable runtime; see the delivery verification record for the
current results. The previously missing-source provenance checks pass. The tests
cover clean semantic truth, deterministic bytes, exact change reconstruction,
zero controls without DBSTAT discovery, evidence separation, source preservation,
provenance hashes and pipeline scoring using explicitly synthetic CSV
observations. Those synthetic CSV checks validate software integration; they do
not demonstrate forensic tool recovery. The unchanged upstream generator emits a
Python `ResourceWarning` for its one-shot database hash read when resource warnings
are enabled.
