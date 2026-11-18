# WAL generation and mutations

WAL support is integrated into the normal plugin registry, CLI, paired experiment
runner, dashboard creation form, evidence builders, reproduction and manual
tool-run recording. The contributed algorithms remain unchanged.

## Two separate WAL tasks

| Recipe | Target and saved contract |
| --- | --- |
| `sqlite-chrome-wal` + `sqlite-wal-tail-truncate` | Existing committed-prefix extraction task. Manifest 1.1 links independently derived `expected_results.json`; `sqlite-wal-urls-csv` scores that retained state. See [the scored WAL exercise](sqlite-wal.md). |
| `sqlite-chrome-wal-damage` + `member3-wal-*` | Member 3 mutation acceptance. Manifest 1.0 retains the original fully committed `chrome-history` truth while auditing exact physical changes, including partial frames, both checksum policies and mixed transactions. |

The names are distinct so the new fixtures cannot replace the scored task's
generator, expected answers or evaluator. Existing task pairing/validation guards
remain intact. A score against a retained-prefix target answers a different
question from comparison with the original complete data; state the task used.

## Supported recipe

Use generator **`sqlite-chrome-wal-damage`** with one of these version 1.0.0 mutators:

| Plugin | Severity population and rounding | Physical change |
| --- | --- | --- |
| `member3-wal-tail-truncation` | `k = floor(s*T)`, where `T` is the number of complete committed WAL transactions | Remove the latest `k` transactions, ending after the last retained commit frame; preserve the 32-byte WAL header |
| `member3-wal-partial-frame` | `k = floor(s*(F-1))`, where `F = 24 + P` and `P` is page size | Remove exactly `k` bytes from the WAL tail; at full severity one byte of the final frame remains |
| `member3-wal-payload-overwrite` | `k = floor(s*E)`, where `E` is the eligible historical table-leaf frame population | Select `k` distinct WAL frames using the derived mutation seed, then write 64 zero bytes at one eligible live-cell start per frame |

`s` must be finite and within 0..1. Effective severity is selected units divided
by the operator's population. It is **not** a lost-record percentage. Controls
at zero copy both files exactly and need no frame-target discovery. A tiny
positive severity can round to zero: `generate` saves that unchanged case, while
paired `experiment` rejects an unchanged positive variant and publishes nothing.

All three keep the main database byte-identical. Log offsets are relative to the
WAL file, named explicitly in every typed change. Truncation records the exact
removed suffix and its SHA-256. Overwrite records before/after window hashes,
frame/page ownership, overwritten-byte counts and actual differing-byte counts.
Bytes already zero do not count as differences.

Overwrite uses table ownership at the end of each containing committed
transaction, then inspects each historical frame's own cell pointers. Eligible
frames contain non-header `urls` or `visits` rowid table-leaf pages with a live
cell whose 64-byte window fits before reserved bytes and contains a nonzero byte.
The window includes the cell header and can span neighboring cells/freeblocks.
Different frames may describe the same database page at different times; severity
counts **frames**, not unique database pages or records. Sampling is without
replacement using the saved mutator stage seed, rather than the root seed directly.

### Payload checksum policies

- **`preserve` (default):** checksum fields stay unchanged. Altered frames fail
  checksum validation, so ordinary SQLite reads the last valid committed prefix.
- **`recompute`:** recompute the cumulative checksum chain from the earliest
  changed frame onward. Only checksum fields whose eight bytes differ are also
  logged/written. `checksum_bytes_overwritten` is separate from the `64*k`
  payload bytes. Valid WAL checksums do not guarantee valid B-trees or records:
  ordinary SQLite may report errors, return invalid values, or remain readable.

The WAL header, salts, frame page numbers and commit markers stay unchanged.
Recompute is an intentional experimental control that bypasses checksum
detection; it does not represent an ordinary random device error automatically
repairing its own checksums.

## Generator and ground truth

The generator returns exactly **`history.sqlite` and `history.sqlite-wal`** in a
`sqlite-wal` artifact bundle. It starts with a generated clean baseline, disables
automatic checkpointing in a private scratch directory, commits the declared
transactions, and captures both files before closing the writer. Synthetic salts,
header sequence and checksums are canonicalized for reproducibility. This
canonicalization is never applied to acquired evidence.

| Option | Default | Meaning |
| --- | ---: | --- |
| `records` | 1000 | Initial URL rows; final URL count stays the same |
| `transactions` | 20 | Complete uncheckpointed transactions, 1..999 |
| `workload` | `mixed` | `title-updates` or `mixed` |
| `updates_per_transaction` | 2 | 1..8 title updates per mixed transaction; unused for title-updates |

Title-updates needs at least `transactions` distinct initial URLs. Mixed needs at
least `transactions*(updates_per_transaction+1)` URLs. Every mixed transaction
updates titles, deletes one URL and its visits, and inserts one new URL/visit.

Framework truth describes the **final committed state of the clean pair**, not
the earlier checkpointed database. It scores `record_id`, `url`, `title`,
`visit_count` and the converted `last_visit_time` timestamp under `chrome-history`.
The fixture/transaction provenance is saved in `ground_truth.json` notes, outside
the evidence bundle. Truth stays fixed after mutation. Physical damage to visits
frames can coexist with intact URL exports; no per-visit recovery claim is made.

Clean inputs must be an offline, matching, single-generation database/WAL pair
with valid headers/checksums, matching page sizes and a complete committed tail.
Unexpected SHM/journal files, malformed/stale/uncommitted tails, missing pair
members and standalone inputs are rejected. Absence of SHM alone does not prove
an externally supplied pair is quiescent. The integrated generator captures its
own isolated synthetic writer, so no live user database is acquired.

## Use from the project's .venv

Run from the repository root in PowerShell. Activation is optional:

```powershell
.\.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$walRoot = Join-Path $env:LOCALAPPDATA 'SynthDFBench\member3-damage-experiments'
.\.venv\Scripts\python.exe -m synthdfbench experiment `
  --config examples/chrome-wal.toml --output-dir $walRoot `
  --experiment-id "EXP-WAL-$stamp" --severities 0.1 0.25 0.5 1
.\.venv\Scripts\python.exe -m synthdfbench validate-experiment "$walRoot\EXP-WAL-$stamp"
```

The example uses 200 initial URLs, 20 mixed transactions and checksum-preserving
payload overwrite. To choose tail truncation or partial-frame damage, add
`--mutator member3-wal-tail-truncation` or `--mutator member3-wal-partial-frame`
and use a new experiment ID. Switching mutator names clears incompatible options.
To test checksum-valid payload damage, set `checksum_policy = "recompute"` in a
copy of the example recipe. Saved manifests retain normalized options and stage
seeds. Use `generate --config ... --severity ...` for a single case, or
`reproduce CASE_DIRECTORY --output-dir NEW_ROOT` to verify the saved recipe.
Byte equality is checked in the tested SQLite/Faker environment. Different
runtime versions can change generated page/frame bytes; reproduction refuses
to publish evidence that differs from the saved case.

Use local, non-synced output folders while generating and testing on Windows.
OneDrive has denied staged-directory renames on this machine. Completed closed
cases/archives can be copied into the project for handover. Positive payload
overwrite needs DBSTAT and deserialize; use the verified full-feature `.venv`.
Independent acceptance tests also require both capabilities and report skips on
limited SQLite builds; the Linux CI job requires the full capabilities explicitly.
The fixtures are in memory/scratch storage and are not a large-device simulator.

## Use in the dashboard

Restart the project's dashboard after installing this update. A browser refresh
alone does not reload a running Python server. To use non-synced output:

```powershell
$walRoot = Join-Path $env:LOCALAPPDATA 'SynthDFBench\member3-damage-experiments'
$walResults = Join-Path $env:LOCALAPPDATA 'SynthDFBench\member3-damage-results'
.\.venv\Scripts\python.exe -m synthdfbench dashboard `
  --experiments-dir $walRoot --results-dir $walResults
```

Choose **Create experiment**, then **Member 3 WAL mutation fixtures**, 200 initial URL
rows, 20 transactions, mixed workload, two updates per transaction, one of the
three WAL methods, ZIP bundle and severities `0.1, 0.25, 0.5, 1`.
The case inspector and recording form list **both** artifact paths. Copy the
complete mutated pair into a disposable tool-work folder, preserving adjacent
names. The ZIP contains only that pair. `fat16-image` also preserves both exact
filenames and bytes; ZIP itself is a container rather than a raw disk image.

Run a tool that supports database/WAL pairs, then use normal **Record tool run**
and reporting. `artifact` input inventories both mutated files; `evidence` input
inventories the chosen package. The built-in **Run SQLite extraction** adapter
remains restricted to standalone inputs and explains this boundary for WAL cases.
The independent audit below reads WAL pairs on disposable copies; it does not
silently turn those checks into external tool-run observations or recovery scores.

## Reproduce independent acceptance

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$auditRoot = Join-Path $env:LOCALAPPDATA "SynthDFBench\member3-damage-acceptance-$stamp"
$testTemp = Join-Path $env:TEMP "synthdfbench-wal-tests-$stamp"
.\.venv\Scripts\python.exe -B -m pytest tests/test_wal_integration.py -q -p no:cacheprovider --basetemp $testTemp
.\.venv\Scripts\python.exe -B -m synthdfbench.wal_acceptance --output-dir $auditRoot
```

Defaults cover two workloads, two root seeds, all three operators, both payload
checksum policies, four positive levels and zero controls, with two repetitions:
**32 CLI experiments, 160 packaged cases, 16 tiny-severity cases and 16 expected
paired rejections**. All 64 commands retain stdout/stderr and exit status.

The auditor independently parses headers/frames, calculates checksums and commit
boundaries, replays committed snapshots, discovers ownership with DBSTAT and
reproduces seeded windows without calling contributed discovery/parsing helpers.
It reconstructs every output byte, verifies typed/raw logs and ZIP members, and
replays the registered bridge against the saved clean pair. Full original case
inventories are saved before/after all reads and replay. Clean committed truth is
checked both against independent replay and actual SQLite on disposable copies.
The earlier checkpointed baseline must differ, so the test cannot pass by ignoring
the WAL. Negative tests reseal false logs with internally consistent checksums and
require rejection. Reproduction, dashboard creation, two-file recording and FAT16
contents also have integrated regression coverage.

`report.md` gives actual counts, written/differing bytes and ordinary-query
outcomes. `acceptance.json` retains full details. A `query-error` or `invalid-values`
outcome describes that bounded SQLite read, not physical unrecoverability.
`readable` means the URL query returned normalizable rows; inspect the separate
integrity and final-truth comparison fields rather than assuming the pair is intact.

## Historical standalone-checkout run — 18 November 2026

This run preceded integration into the latest main branch. Its original source
snapshot used the older checkout's `sqlite-chrome-wal` name; the additional damage
generator is now named `sqlite-chrome-wal-damage`. Current combined validation is
recorded in [the main integration record](member3-main-integration.md).

The installed project `.venv` passed the full core and contributed suite:
**728 passed, six skipped, 271 subtests passed**, including **57 new WAL
regression cases**. Python 3.12.14, SQLite 3.53.1, Faker 40.40.0 and Pydantic
2.13.5 were used. All three updated browser scripts passed syntax checks.
Dashboard creation/loading was exercised through its real Python services;
no additional manual browser or external forensic-tool test is claimed.

The complete public-CLI acceptance run passed **160 packaged cases, 16
rounding-boundary cases and 16 expected paired rejections**. All **80 repeated
cases** matched clean-pair, mutated-pair, evidence and semantic-truth hashes.
Per-case original inventories remained identical through audit and registered
bridge replay. The recorded normal SQLite outcomes were 132 readable queries
and 28 invalid-value outcomes; those are observations, not recovery rates.

At root seed 12345, 200 URL rows and 20 mixed transactions, requested severity
0.25 produced the following actual changes:

| Mutation | Eligible / selected | Removed bytes | Payload bytes written | Checksum bytes written | Actual differing bytes |
| --- | --- | ---: | ---: | ---: | ---: |
| Tail transactions | 20 / 5 transactions | 280160 | 0 | 0 | 280160 |
| Partial final frame | 4119 / 1029 bytes | 1029 | 0 | 0 | 1029 |
| Payload, preserve | 108 / 27 frames | 0 | 1728 | 0 | 1580 |
| Payload, recompute | 108 / 27 frames | 0 | 1728 | 2144 | 3720 |

The same requested severity therefore has different physical units across
operators. Recomputing a cumulative chain can change checksum fields in later
frames that were not selected for payload overwrite; every such range is logged.

The historical `member3-wal-evidence-20261118.zip` and its raw audit remain in
`results/` of the older desktop checkout. They retain their original source,
identities, transcripts and SHA-256 inventory. Generated evidence is ignored by
Git and must be shared separately; the earlier standalone evidence is preserved.

The old example under `wal-experiments/EXP-WAL-START-20261118` belongs to that
historical checkout. It is not rewritten or silently relabeled: its saved
generator identity differs from this main-branch integration. Keep it with its
archived source and regenerate current demos from `examples/chrome-wal.toml` in
the new `member3-damage-experiments` folder. Current scored WAL cases and their
manifest 1.1 expectations retain their original compatibility.

## Literature and interpretation

SQLite explains that committed state can remain in the WAL and that separating
it from the database can lose transactions or cause corruption. This supports
studying incomplete acquisition of the pair. Our complete-transaction tail cuts
are a controlled boundary choice, not a claim about the usual size or frequency
of real acquisition errors. [SQLite WAL, sections 2 and 4](https://www.sqlite.org/wal.html)

SQLite specifies frame sizes, commit markers, cumulative checksums and selection
of the last valid committed page version. These rules justify the expected
reader-visible prefix for partial frames and checksum-preserving damage. The
precise byte fraction, fixed 64-byte zero windows and uniform sampling remain our
experimental choices. Recomputing checksums separates checksum detection from
page/record damage and is an explicit synthetic control.
[SQLite file format, sections 4.1–4.5](https://www.sqlite.org/fileformat.html#walformat)

SQLite documents corruption through rogue writes and incorrect copying or
mispairing of journal files, while describing normal crash recovery as automatic.
These scenarios therefore represent offline acquisition/overwrite fault injection,
not a claim that ordinary properly journaled crashes routinely destroy committed
data. Hardware prevalence, live concurrency, stale WAL generations and forensic
salvage performance are outside the tested scope.
[SQLite corruption causes, overview and sections 1–1.4](https://www.sqlite.org/howtocorrupt.html)

Sources accessed 18 November 2026. See the [Member 3 acceptance record](member3-final-acceptance.md)
for the complete standalone-plus-WAL claim boundary and the earlier standalone evidence.
