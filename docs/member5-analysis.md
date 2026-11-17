# Member 5: consolidated study analysis

`scripts/analyze_study.py` turns saved experiments and recorded tool attempts into
a reproducible descriptive analysis. It produces comparison tables, a complete
coverage matrix, repeated-attempt counts, failure analysis and standard
Matplotlib severity figures. It calls the same experiment/run validation and
report collector used by the project. It executes no forensic tools.

## Install and run

From the repository root in PowerShell:

```powershell
.venv\Scripts\python.exe -m pip install -c constraints.txt -e ".[analysis]"
.venv\Scripts\python.exe scripts/analyze_study.py --help
```

Supply each experiment directory explicitly, select a new output directory and
declare the tool names you intended to test. For example, after creating and
testing your own `EXP-STUDY-A` and `EXP-STUDY-B` experiments:

```powershell
.venv\Scripts\python.exe scripts/analyze_study.py experiments/EXP-STUDY-A experiments/EXP-STUDY-B --results-root results --expected-tool "Python sqlite3" --expected-tool "Autopsy" --output-dir results/studies/STUDY-FIRST
```

Those example IDs are placeholders, not claimed observations. The names passed
to `--expected-tool` must match the actual recorded `tool.name` values, ignoring
case. A tool with no recorded runs appears as missing coverage. The script never
creates a successful test result just because a tool was planned.

By default, run directories are `results/<experiment-ID>/runs`. For custom
locations, repeat `--runs-dir` once per experiment in the same order. `--tool`
filters the observed attempts to one exact tool name, ignoring case. If combined
with `--expected-tool`, the expected name must agree with that filter.

Without `--expected-tool`, coverage describes whether **any selected tool** has
a recorded attempt for a case; it must not be read as cross-tool completeness.
Use `--no-plots` to generate tables without installing Matplotlib. Output folders
must be new. Publication is atomic, and an existing analysis is protected.
Analysis output is rejected inside generated experiment or recorded-run trees.
Immediately before publication, the collector revalidates and compares its
sources; newly added attempts/corrections or changed payloads prevent a stale
snapshot from being published.

The prepared Member 5 matrix in this working copy uses the six explicit
experiment directories below. Once their observations have been recorded, run:

```powershell
.venv\Scripts\python.exe scripts/analyze_study.py experiments/EXP-M5-TRUNC-S01 experiments/EXP-M5-TRUNC-S02 experiments/EXP-M5-OVER-S01 experiments/EXP-M5-OVER-S02 experiments/EXP-M5-WAL-S01 experiments/EXP-M5-WAL-S02 --expected-tool "Autopsy SQLite viewer" --expected-tool "TSK + Python sqlite3 active URLs query" --output-dir results/member5-study-20261118/analysis-final
```

The two names describe the examination methods recorded for this bounded
active-row task. Their actual run records determine which cases were observed,
scored, failed or remain missing. To refresh a saved analysis after another
recording, change the output folder name and retain the previous snapshot.

## Delivered files

| File | Contents |
|---|---|
| `report.md` | Readable comparison, failure discussion, figures and limitations |
| `study.json` | Full analysis, explicit condition groups and validated source report snapshots |
| `attempts.csv` | Every selected original run ID, status, score, source hashes, notes and attribution corrections |
| `coverage.csv` | Every declared experiment/case/tool combination, including unrecorded work |
| `comparison.csv` | Scores and repeat counts grouped by compatible conditions and severity |
| `failures.csv` | Every partial or failed attempt, with its exact recorded error/limitation |
| `failure_summary.csv` | Counts grouped by condition, severity, status and recorded error |
| `figures/*.png` and `figures/*.svg` | Severity profiles suitable for inspection and report inclusion |
| `checksums.sha256` | SHA-256 inventory of all delivered analysis files |

Source snapshots retain experiment hashes, run-record hashes, evaluator details,
tool settings, the actual archived export's provenance and any attribution
correction chain. They do not copy the entire generated forensic image or
supporting attachments into the analysis folder; those source packages remain
necessary for revalidation.

## Comparability and repeat policy

Scores are pooled only within matching generator/version/options,
mutator/version/options, experiment mode, tool/version/settings, input kind,
result-processing policy and evaluator/version/parameters/matching task. The
image builder/version/options also belongs to the conditions when the recorded
input is an evidence container. Unknown tool versions or settings do not prove
that two attempts used compatible conditions, so those attempts stay separate.

Every attempt remains available. The script reports three different summaries:

- **Micro:** add TP, FP and FN across scored attempts, then calculate the metrics.
- **Attempt macro:** average the metric across every scored attempt.
- **Case macro:** average repeat attempts within each case, then average the
  resulting case means. This prevents a case with many reruns receiving extra
  weight relative to another scored case.

`repeated_attempts` counts attempts after the first for the same case within the
displayed condition group. `cases_with_repeated_attempts` reports how many cases
have repeats. `coverage.csv` also counts repeats across all selected attempts for
each declared tool/case combination. Distinct evaluator tasks or input kinds
remain visible rather than being silently combined into one score.

A generated seed is a dataset-generation seed. Rerunning an unchanged case is
not another seed and does not provide an independent dataset. These tables do
not produce confidence intervals or statistical-significance claims.

An append-only input-attribution correction resolves to the **same original run
ID once**. The effective input kind is used for grouping; original attribution,
reason, supporting-file hashes and correction chain remain in the snapshots and
attempt table. Correction records never increase the number of observed runs.
Input labels and hashes cannot establish which source an external GUI actually
examined; the operator's supporting observation remains necessary.

## Reading missing values and severity curves

Failed attempts, valid exports without an evaluation, and cases without a run
have no numeric score. They appear in coverage/failure tables with blank score
cells. A valid, evaluated empty export may have a measured score of zero. These
states are intentionally different.

Each figure belongs to one fully specified condition group. Lines show
case-macro precision, recall and F1, and shaded regions show the minimum and
maximum **recorded attempt** values. `n` is the number of scored attempts and
`c` is the number of scored cases at that severity. Declared severity levels
without scores remain gaps. A line between observed levels is descriptive; no
intermediate tests or extrapolated results are created.

Severity has the meaning defined by that mutation operator. A 50% truncation
parameter is not a claim of 50% row loss, and equal numbers on different
operators' axes do not establish equally difficult corruption.

The evaluator's task controls the interpretation of F1. Original-value fidelity,
ordinary active-row extraction, committed-state WAL expectations and deleted-row
recovery are different questions. The current task-aware evaluator reference is
retained in each condition and attempt; the analysis does not relabel an ordinary
SQLite query as general forensic recovery.

## Reproduce and verify

Run the same command with a fresh output folder to recompute the study from its
saved source packages. Source records, selections and dependency versions
determine the numerical results. The source collector's report timestamps and
machine paths can change between snapshots; byte equality of whole analysis
folders across machines is not claimed. The analysis records Python/platform
and, when plots are made, Matplotlib versions.

```powershell
.venv\Scripts\python.exe -m pytest tests/test_study_analysis.py -q
```

The tests cover unequal numbers of reruns, case-versus-attempt weighting, real
zero scores, failed/unscored/missing outcomes, wholly unrun experiments, unknown
metadata, incompatible settings, tampered exports, append-only attribution
projection, publication protection and actual PNG/SVG generation.

## Preserve a complete source/data backup

After saving the final run records and analysis, close the Autopsy case so its
database and related files are stable. `scripts/package_member5_study.py` creates
a new verified ZIP without replacing source data or earlier backups. It can
include an Autopsy case outside this repository, plus the supplied project brief.

```powershell
.venv\Scripts\python.exe scripts/package_member5_study.py experiments/EXP-M5-TRUNC-S01 experiments/EXP-M5-TRUNC-S02 experiments/EXP-M5-OVER-S01 experiments/EXP-M5-OVER-S02 experiments/EXP-M5-WAL-S01 experiments/EXP-M5-WAL-S02 --study-dir results/member5-study-20261118 --autopsy-case-dir "../Autopsy-M5-20261118/SDFB-M5-20261118_2026_11_18_02_26_42" --include-file "../ICT3215 Digital Forensics.md" --output-dir "../SynthDFBench-Member5-Delivery-20261118"
```

Choose a fresh output folder **outside the repository and all included source
trees**. The archive preserves Git-listed working source, selected complete
experiment packages, their result/run/raw-export/verification/correction trees,
the study's reports and test evidence, and any explicitly included complete
Autopsy case. It omits virtual environments, downloaded runtime/tool caches and
Git history. A dependency/environment inventory, current Git commit/branch/status
and tracked source diff document how to recreate the working environment.
For a different native case, take its actual timestamp-suffixed directory from
`results/member5-study-20261118/autopsy-load/native-mapping.json`; the original
empty GUI case is not the populated examination case.

Every file is streamed into the ZIP with its SHA-256 recorded. The finished ZIP
is reread and all member hashes checked; source files and directory membership
are checked again before publication. Changed or missing sources abort the
snapshot. This detects concurrent writes; it does not make an open Autopsy
database a consistent application-level backup.

The new folder contains the ZIP, an external `manifest.json`, a per-source
`inventory.json` and `checksums.sha256`. The ZIP also includes its own inventory,
payload checksum list, environment information and restore instructions.
Autopsy's case metadata can contain original absolute data-source paths; preserve
those paths or relink the archived evidence images after restoring elsewhere.
The archive's coverage reports and run records determine study completeness; the
existence of a backup does not establish that an unrecorded test was performed.

Focused backup checks:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_study_packaging.py -q
```
