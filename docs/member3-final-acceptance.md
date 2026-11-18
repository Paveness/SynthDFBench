# Member 3 — final supported mutations and acceptance

## Final claim boundary

The final Member 3 claim is **five integrated mutation operators**, version 1.0.0:

1. `member3-database-truncation`, version 1.0.0.
2. `member3-partial-page-overwrite`, version 1.0.0.
3. `member3-wal-tail-truncation`, version 1.0.0.
4. `member3-wal-partial-frame`, version 1.0.0.
5. `member3-wal-payload-overwrite`, version 1.0.0, with `preserve` and `recompute`
   checksum policies tested separately.

All run through the registered mutator interface, ordinary case/experiment
CLI, shared pipeline, unchanged-control matching, evidence packaging and saved
validation. The dashboard calls that same experiment service. Acceptance uses
the public CLI and saved cases; it does not claim a new manual browser test.
Standalone inputs use `sqlite-chrome-history` (one scored URL record) or
`sqlite-chrome-visits` (individual visits). WAL mutations use `sqlite-chrome-wal-damage`,
which packages both files and supplies final committed URL truth.
The existing scored `sqlite-chrome-wal`/`sqlite-wal-tail-truncate` exercise uses a
separate retained-prefix target and evaluator, preserved without changing its
contracts. See [current main integration](member3-main-integration.md).

**WAL is now included through dedicated paired-file bridges and integration
tests.** See [WAL definitions, usage, literature and acceptance](wal-integration.md).
The contributed algorithms/provenance remain unchanged. Standalone input guards
still reject WAL sidecars; a WAL pair must use its dedicated recipe. The
16 November standalone evidence below remains preserved as a historical subset,
with its original two-operator scope and WAL exclusion recorded at that time.

Other registry entries are not additional Member 3 deliverables: `noop` is an
exact severity-zero control; `sqlite-tail-truncate` is a separate legacy
truncation that rounds **up**; `sqlite-demo-title-bitflip` rounds **up** the
fraction of demo titles and flips one bit per selected title. The demo's
readable field-fidelity task is not a Chrome corruption/recovery claim. Do not
substitute those names for the two standalone Member 3 plugins.

## Standalone definitions and exact physical changes

Let `s` be requested severity, `P` the database-header page size, `N` the actual
file length divided by `P`, and `E` the eligible overwrite-page population.
Both operators accept finite `0 <= s <= 1`. The mutation seed is the pipeline's
derived **mutator stage seed**, not the root seed typed into the GUI.

| Property | Database truncation | Partial-page overwrite |
| --- | --- | --- |
| Population | All `N-1` pages after page 1 | Eligible live `urls`/`visits` rowid table-leaf pages |
| Selected count | `k = floor(s * (N-1))` | `k = floor(s * E)` |
| Effective severity | `k/(N-1)`, or zero for an empty population | `k/E`, or zero for an empty population |
| Physical operation | Remove suffix `[(N-k)*P, N*P)` | One 64-zero-byte window per selected page |
| File length | `(N-k)*P` bytes | Original length unchanged |
| Retained bytes | Entire retained prefix, including page 1, unchanged | Every byte outside the logged windows unchanged |
| Randomness | None; seed recorded only | Private seeded page sampling without replacement, then cell-start choice |
| Meaning | Physical page loss | Physical eligible-page selection |

For overwrite, DBSTAT identifies table ownership and leaf type. Page 1,
schema/other tables, indexes, interior pages, overflow pages, freelist and
pointer-map pages are excluded. A page qualifies only if a live cell starts a
64-byte window fitting before its reserved region and the window contains at
least one nonzero byte. The overwrite includes the cell header and may span
neighboring cells/freeblocks; it is not a payload-only or single-record edit.
Database/page headers and cell-pointer arrays remain unchanged.

`bytes_overwritten = 64*k` counts targeted bytes; `bytes_changed` counts actual
differences and excludes bytes already zero. Truncation logs removed bytes and
their hash, rather than pretending the missing suffix is a same-length rewrite.
Neither severity denotes a percentage of lost records or a forensic recovery rate.

Inputs must be clean, closed, page-aligned standalone databases in rollback
format without WAL/SHM/journal sidecars. Positive overwrite needs DBSTAT and
deserialize. The bridge's zero control is an exact copy and bypasses discovery.
The current implementation is memory-based and bounded to the documented
synthetic browser-history schema; it is not a generic device-fault simulator.

### Rounding boundary in the integrated workflow

`generate` accepts small positive severities that round to `k=0`, producing an
unchanged case with an explicit zero effective severity and no changed ranges.
The paired `experiment` runner intentionally requires positive variants to
change evidence. It rejects such a request with `positive severity produced
unchanged evidence` and publishes no experiment. The unchanged control still
uses requested severity zero. Choose a positive level satisfying `k >= 1` for
paired experiments. The acceptance runner exercises and records both routes.

At full truncation only page 1 remains; the original header is not repaired to
describe the shortened file. Full overwrite targets every eligible page, not
every database page. Different generators, datasets and seeds can have different
populations and therefore different actual counts at the same requested severity.

## Reproduce the standalone acceptance evidence

Use the project's verified `.venv`, after `doctor --require-dbstat` reports ready.
From the repository root:

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$testTemp = Join-Path $env:TEMP "synthdfbench-member3-tests-$stamp"
$auditRoot = Join-Path $env:LOCALAPPDATA "SynthDFBench\member3-acceptance-$stamp"
.\.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
.\.venv\Scripts\python.exe -B -m pytest tests/test_member3_acceptance.py -q -p no:cacheprovider --basetemp $testTemp
.\.venv\Scripts\python.exe -B -m synthdfbench.member3_acceptance `
  --output-dir $auditRoot `
  --records 1000 --seeds 12345 999 --severities 0.1 0.25 0.5 1 --repeats 2
```

Use a fresh output folder outside OneDrive/cloud-synced storage while generating
cases and running tests. On this Windows machine, staged-folder renames were
denied under the synced test directory; the same affected test file passed in
local temporary storage. Completed, closed evidence can be copied or archived
into the project for handover. This is an observed environment constraint, not
evidence of a mutation-byte mismatch.

Defaults exercise both supported generators and both
claimed operators: **16 CLI experiments, 80 packaged cases, eight single-case
rounding boundaries and eight expected paired-experiment rejections**. Each
experiment has an unchanged control and four positive variants. A second run
with new IDs must match actual clean/mutated/evidence hashes and semantic truth.

`report.md` gives actual populations/counts and byte changes; `acceptance.json`
contains per-range hashes, checks, runtime versions, seeds, case links and CLI
arguments. `commands/` preserves stdout, stderr and exit codes, including the
expected boundary failures. Full experiments and case payloads are retained
beside the report, so the audit can be reviewed against the actual bytes.
Generated evidence is ignored by Git and must be handed over separately.

The auditor independently:

- Reads clean SQLite rows and compares them with the existing semantic truth.
- Derives page size, tail range and floor rounding from physical input bytes.
- Determines overwrite ownership/population with DBSTAT, parses live-cell
  pointers, and reproduces seeded target selection without the upstream
  discovery function.
- Checks typed and raw log agreement, window/page hashes, exact removed suffix,
  overwritten/changed-byte counts and every byte outside reported ranges.
- Opens the ZIP and confirms it contains only the declared mutated artifact.
- Re-invokes the registered bridge against the published clean input, using the
  saved stage seed, and requires identical output bytes and upstream log.
- Hashes **all original case files before and after** inspection and replay,
  including clean inputs, truth, mutation log, evidence, manifest and checksums.

Ground-truth file bytes must be unchanged within each case. Across different
case IDs, compare semantic truth excluding only `case_id`; the file bytes may
legitimately differ. Acceptance does not rewrite truth to match damaged data.
Regression tests also construct checksum-consistent false ownership/count logs
and require the independent byte auditor to reject them.

## Verified standalone run — 16 November 2026

This historical local handover is retained as
`results/member3-final-evidence-20261116.zip` in the older desktop checkout,
alongside its uncompressed report and audit. These generated files are excluded
from Git; share the ZIP separately with the assignment. The current clone can
regenerate the standalone audit with the commands above, and its combined test
results are recorded in [the main integration record](member3-main-integration.md).

- Runtime: Python 3.12.14, SQLite 3.53.1, Faker 40.40.0, Pydantic 2.13.5;
  DBSTAT and deserialize are available in the project's `.venv`.
- **80 integrated packaged cases and eight rounding-boundary cases passed**
  independent byte, log, truth and preservation checks. All 40 repeated cases
  matched their first run's clean/mutated/evidence and semantic-truth hashes.
- **Eight tiny positive paired requests were rejected as expected**, with no
  published experiment. All 32 CLI commands have saved transcripts/exit codes.
- Full core plus contributed test run: **671 passed, six skipped, 271 subtests
  passed**, including the 15 new acceptance regression cases. The successful
  run used a non-synced local temporary directory. The earlier OneDrive rename
  failures and the successful rerun are both retained in the evidence package.
- Registered mutation implementations and contributed source were not changed
  to achieve acceptance; this work adds the independent auditor, tests and final
  documentation. No external forensic recovery measurement is claimed.

For a concrete rounding example, seed 12345 with 1,000 requested URL records
produced a 112-page database and 59 eligible overwrite pages in this runtime.
At requested severity 0.25, truncation removed `floor(0.25*111) = 27` pages
(110,592 bytes), while overwrite selected `floor(0.25*59) = 14` pages and wrote
896 bytes. Only 796 overwrite bytes differed from the original because some
targeted bytes were already zero. The report records this distinction for every
case rather than inferring record-loss percentages from severity.

## Historical WAL acceptance — 18 November 2026

The added paired-file workflow passed **160 packaged experiment cases, 16 tiny
rounding cases and 16 expected paired rejections**, with 80 matching repeated
fingerprints. All three WAL operators and both payload checksum policies were
audited through the public CLI, independent byte/checksum reconstruction and
registered bridge replay. Main files, clean pairs, saved truth and case payloads
remained preserved. Both files appear in the dashboard and recording inventories.
The full suite passed **728 tests and 271 subtests, with six skips**, including
57 new WAL regressions. See the [WAL acceptance record](wal-integration.md#verified-run--18-november-2026)
and the older checkout's `results/member3-wal-evidence-20261118.zip` for definitions,
actual physical counts, transcripts and checksums. Ordinary SQLite visibility is
reported separately from mutation correctness and is not forensic recovery.
This record precedes the distinct `sqlite-chrome-wal-damage` namespace used by
the current main-branch integration; old case manifests and evidence are kept
unchanged. See [the combined verification](member3-main-integration.md) for the
current recipe and integration checks.

## Literature-backed scenario justification

The sources establish plausible *classes of fault*. The precise tail selection,
64-byte zero pattern and sampling policy below are controlled experimental
choices. They have not been calibrated to incident prevalence or real hardware
error distributions.

### Truncation: an incomplete artifact copy

SQLite's backup documentation states that copying a database can leave a corrupt
backup if copying is interrupted by power or operating-system failure [1]. This
supports studying incomplete artifact copies. **Our inference/model choice** is
to retain a page-aligned prefix and omit a complete-page tail, giving an exact,
auditable boundary. The source does not establish that interrupted copies always
end at page boundaries, preserve page 1, or lose precisely the requested fraction.

SQLite's format defines the file as numbered fixed-size pages and locates the
page size and database-size metadata in its header [2]. Removing a tail while
retaining the old header deliberately creates a structural inconsistency. This
is not an ordinary SQL deletion and does not identify particular destroyed rows.

### Local overwrite: corruption outside normal SQLite writes

SQLite documents real cases where unrelated process/file-descriptor writes
overwrite database bytes [3]. Localized overwriting therefore has a direct
software-fault rationale. Our fixed 64-byte zero window is a bounded,
reproducible perturbation of this fault class, not a literal reproduction of a
reported incident. Cell-start targeting makes the experiment exercise live
artifact structures instead of only unused file space.

Bairavasundaram et al. studied production storage corruption and found spatial
and temporal locality in checksum mismatches [4]. This supports including
localized corruption in a benchmark. Their enterprise-storage observations do
**not** justify interpreting our uniformly sampled eligible pages, zero pattern
or 64-byte length as representative device-error statistics. The experiment
does not model correlated clusters, firmware mechanisms or error frequencies.

### Why these are not ordinary crash simulations

SQLite describes automatic rollback after typical crashes/power failures and
separately explains how it handles torn pages [3,5]. Consequently, this work
does not claim that a normal crash routinely leaves the modeled tail loss or
zero windows in an otherwise correctly journaled database. These are offline
incomplete-copy/overwrite fault-injection scenarios applied after clean generation.
Live transaction acquisition/concurrency is outside the claim. The additional
integrated WAL scenarios use isolated captured synthetic pairs as described in
the [WAL guide](wal-integration.md).

### Interpretation of verification and recovery

DBSTAT provides table/page ownership, not a record-recoverability oracle [6].
SQLite's recovery documentation treats recovery as salvage whose output may
omit, alter or reintroduce content [7]. A failed ordinary query is therefore not
proof that all records are physically unrecoverable. Conversely, intact URL
exports can coexist with overwritten visits pages. Member 3 acceptance proves
the intended input mutation and preservation; external tool outcomes, field
matching and forensic recovery measurements remain separate observations.

### Primary sources

1. SQLite, *SQLite Backup API*, section 1: [backup.html](https://www.sqlite.org/backup.html).
2. SQLite, *Database File Format*, pages, header and B-tree layouts: [fileformat.html](https://www.sqlite.org/fileformat.html).
3. SQLite, *How To Corrupt An SQLite Database File*, overview and sections 1–1.4: [howtocorrupt.html](https://www.sqlite.org/howtocorrupt.html).
4. L. N. Bairavasundaram, G. R. Goodson, B. Schroeder, A. C. Arpaci-Dusseau and R. H. Arpaci-Dusseau, *An Analysis of Data Corruption in the Storage Stack*, FAST 2008, abstract and sections 1–2: [USENIX full text](https://static.usenix.org/events/fast08/tech/full_papers/bairavasundaram/bairavasundaram_html/index.html).
5. SQLite, *Powersafe Overwrite*, Torn Pages: [psow.html](https://www.sqlite.org/psow.html).
6. SQLite, *The DBSTAT Virtual Table*: [dbstat.html](https://www.sqlite.org/dbstat.html).
7. SQLite, *Recovering Data From A Corrupt SQLite Database*, limitations: [recovery.html](https://www.sqlite.org/recovery.html).

Accessed 16 November 2026. No direct source quotation is needed for the above
interpretation; experimental design choices and limitations are stated separately.

## Done criteria

| Requirement | Evidence |
| --- | --- |
| Final mutation list is unambiguous | Five named/versioned plugins above; paired WAL recipes have explicit checksum policies |
| Each selected operator runs through integration | Public CLI experiment transcripts, case validation and registered-bridge replay |
| Severity/rounding are defined and exercised | Independent populations, endpoint/zero/tiny boundaries and actual count table |
| Originals and truth remain preserved | Before/after full-case inventories during operator replay |
| Logs describe actual physical changes | Whole-output reconstruction, exact suffix/window/page hashes and negative log tests |
| Scenarios have justified interpretation | Primary literature, explicit model choices, and limits above |
| No unsupported recovery claim | No external forensic execution/score is fabricated; WAL has dedicated framework acceptance beyond contributed component tests |
