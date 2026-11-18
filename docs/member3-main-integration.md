# Member 3 integration with current main

Member 3's mutation acceptance work is integrated on top of main commit
`89bda09cda52e15002a863e7f5813d41e9c69087`. Existing Member 5 study data,
attribution corrections, plotting/reporting, the dashboard palette and scored
WAL task are retained.

## Resolved WAL identity collision

| Workflow | Generator | Mutator | Meaning of the answer |
| --- | --- | --- | --- |
| Existing scored WAL extraction | `sqlite-chrome-wal` | `sqlite-wal-tail-truncate` | Independently declared retained-prefix state in `expected_results.json`, manifest 1.1, fixed `sqlite-wal-urls-csv` evaluator |
| Member 3 damage validation | `sqlite-chrome-wal-damage` | `member3-wal-tail-truncation`, `member3-wal-partial-frame`, `member3-wal-payload-overwrite` | Original fully committed clean-pair truth, manifest 1.0; independent physical-change and preservation audit |

Both generators are registered once. The current pipeline, models, expected
results, evaluators and validation contracts are unchanged. Mixed task recipes
remain rejected. The added damage namespace supports title updates, mixed
transactions and preserve/recompute payload checksum policies.

The dashboard retains the scored task's evaluator defaults, expected-state
display and explicit input selection. Both WAL workflows list both artifact
paths and require choosing the input actually tested when recording a run.
The built-in SQLite extraction adapter remains bounded to standalone databases.

## Use in this checkout

Use this checkout's own `.venv`, not the older desktop checkout's interpreter.
The setup guide provides reproducible installation steps after cloning; local
environments, runtimes and generated evidence are excluded from Git.

```powershell
.\.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
$root = Join-Path $env:LOCALAPPDATA 'SynthDFBench\member3-damage-experiments'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
.\.venv\Scripts\python.exe -m synthdfbench experiment `
  --config examples/chrome-wal.toml --output-dir $root `
  --experiment-id "EXP-M3-DAMAGE-$stamp" --severities 0.1 0.25 0.5 1
```

`examples/sqlite-wal.toml` remains the existing scored-prefix recipe.
`examples/chrome-wal.toml` is the Member 3 damage recipe. For standalone damage,
use the [GUI guide](member3-gui-testing.md). See the [WAL guide](wal-integration.md)
for physical units, rounding, literature and detailed instructions.

## Evidence and older cases

The older checkout and its immutable case/evidence archives are preserved.
Pre-integration damage cases used the now-reserved `sqlite-chrome-wal` name with
different options and a different truth profile. They remain associated with
their archived source/runtime; no manifests, hashes or logs are rewritten to
make them impersonate the newer scored task. Generate fresh damage cases using
the new distinct name. Existing main-branch scored cases retain their contracts.

The source change includes independent standalone/WAL auditors, negative tests
for false logs, byte reconstruction, clean-source preservation, reproduction,
packaging, dashboard creation and recording. Additional compatibility tests
exercise both WAL workflows together and preserve the original task guard.
The completed combined verification is recorded below.


## Verified combined run — 18 November 2026

- Full framework, Member 5 and contributed suite: **804 passed, 6 skipped,
  283 subtests passed**. This includes both existing scored-WAL tests and
  the imported Member 3 checks, plus five cross-workflow compatibility cases.
- Focused compatibility run: 84 tests and seven subtests passed. The recording
  follow-up passed six checks, including the unchanged legacy regression and
  a new browser behavior test for damage fixtures. All updated browser scripts
  passed syntax checks.
- Fresh public-CLI audits: **240 packaged cases**, **24 rounding-boundary cases**,
  **24 expected paired rejections**, **120 repeat fingerprints**, **96 commands**.
  All byte, checksum, original-file preservation, truth and packaging checks passed.
- Both shipped WAL examples generated and validated in this checkout's `.venv`.
  The scored recipe retained manifest 1.1 and its independent expected state;
  the additional damage recipe retained original complete truth and manifest 1.0.
- Runtime: Python 3.12.14, SQLite 3.53.1, Faker 40.40.0,
  Pydantic 2.13.5, Matplotlib 3.11.2; DBSTAT and deserialize ready.
- The older checkout's 20 changed source files and both historical evidence ZIP
  checksums were verified unchanged. The imported upstream algorithms/provenance,
  existing shared contracts and published Member 5 study data were preserved.

The first combined run found a recording-form compatibility failure. The fix
preserves both WAL file labels and explicit input selection for the existing
metadata shape, and extends those behaviors to the new damage fixtures.
The final full run above passed with that regression covered.

### Local evidence and reproduction

`results/member3-main-integration-20261118/verification.json` and the adjacent
test transcripts record this checkout's results. Raw cases, audit JSON, reports
and all CLI transcripts remain under these non-synced roots:

- `%LOCALAPPDATA%\SynthDFBench\member3-main-standalone-acceptance-20261118`
- `%LOCALAPPDATA%\SynthDFBench\member3-main-wal-acceptance-20261118`

Generated evidence is ignored by Git; hand it over separately when required.
It is not fabricated external tool recovery data. The source and docs can be
validated again using the auditors' documented commands and this full check:

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$testTemp = Join-Path $env:TEMP "synthdfbench-combined-$stamp"
.\.venv\Scripts\python.exe -B -m pytest tests src/synthdfbench/contrib/member3/test_scripts -q -p no:cacheprovider --basetemp $testTemp
```

A ready current demo is saved as `EXP-M3-DAMAGE-INTEGRATED-20261118` under
`%LOCALAPPDATA%\SynthDFBench\member3-damage-experiments`. Start the dashboard
with that experiments directory to inspect it. Old namespace cases remain with
their archived source, as explained above.
