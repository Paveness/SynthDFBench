# Member 5 results — 18 November 2026

The bounded study is complete: **18 saved cases × two examination methods = 36
recorded outcomes**, with no missing case/method combinations. Each method has
14 successful, scored attempts and four documented failures. Across both methods,
28 attempts have scores and eight failures retain no numeric score. No repeated
execution of a case was recorded.

| Method | Recorded | Successful/scored | Failed | Missing |
|---|---:|---:|---:|---:|
| Autopsy SQLite viewer 4.23.1 | 18 | 14 | 4 | 0 |
| TSK 4.15.0 + Python 3.12.14 / SQLite 3.53.1 active URLs query | 18 | 14 | 4 | 0 |

The two methods produced matching statuses and metrics for each paired case.
All six controls per method scored TP100/FP0/FN0, with precision, recall and F1
equal to 1. The methods share Sleuth Kit filesystem lineage and use related
SQLite implementations; these findings establish no general tool ranking.

## Observed conditions

- **Standalone database truncation:** both nonzero levels, 0.25 and 0.5, failed
  for both seeds and both methods. Autopsy recorded `SQLITE_CORRUPT`; the companion
  query recorded a malformed-database error. The eight failed attempts have no
  valid evaluated export and no numeric recovery score. Stale viewer rows from
  the preceding control were not used as a damaged-case export.
- **Partial-page overwrite:** both methods exported the active table. The four
  corrupted-case results below apply separately to each method. A wrong scored
  field contributes one FP and leaves one FN; that does not imply an absent
  exported row. Requested severity describes physical page damage.
- **WAL tail loss:** all cases scored TP100/FP0/FN0 and precision/recall/F1=1
  against `SQLITE-WAL-URLS-001`. At severity 0.25 the expected state retains eight
  of ten commits; at 0.5 it retains five. This measures the retained complete
  commit-prefix state, without claiming recovery of removed transactions.

| Overwrite seed | Severity | TP | FP | FN | Precision | Recall | F1 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 12345 | 0.25 | 100 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| 12345 | 0.50 | 99 | 1 | 1 | 0.99 | 0.99 | 0.99 |
| 67890 | 0.25 | 99 | 1 | 1 | 0.99 | 0.99 | 0.99 |
| 67890 | 0.50 | 98 | 2 | 2 | 0.98 | 0.98 | 0.98 |

All new observations use the verified FAT16 evidence image as their recorded
input. Actual native GUI exports/source traces/screenshots and companion
extraction/query logs are preserved. All scored exports in this matrix are raw;
no quote-normalized derivative was needed. Historical records remain unchanged.

## Evidence and verification

The [tracked findings snapshot](member5-results-20261118/README.md) contains the
final report, all 36 attempt/coverage rows, condition-specific comparisons, six
PNG/SVG severity profiles, complete study metadata and checksums. The complete
raw cases/results remain outside Git under the machine-local `experiments/` and
`results/` directories. The snapshot manifest identifies their exact paths and
hashes. The separate delivery target is
`../SynthDFBench-Member5-Delivery-20261118/`; its own manifest/checksums establish
the delivered archive's integrity. Teammates need that archive for raw-data
revalidation and may need to relink Autopsy image paths after restoring elsewhere.

Framework checks passed: 699 tests, 280 subtests and six Windows symlink-privilege
skips in the full recorded run; supplementary checks passed (34 tests), followed
by 14 analysis-finalization checks and one concurrent-correction check. Repeated
checks overlap and should not be added as unique test counts. JUnit files and
logs are preserved under `results/member5-study-20261118/verification/`.

The refreshed wheel was installed non-editably in a new environment and checked
from outside the checkout. Doctor/DBSTAT/deserialize and dependency checks passed;
96 package files match the current source. Both selected overwrite/WAL cases
reproduced eight artifact/image files exactly, with matching semantic truth and
WAL expectations. This is an independent clean installation on the same host;
human teammate and cross-host reproduction remain separate validation work.
The wheel hash and raw comparisons are in
`results/member5-study-20261118/handover-release/`; earlier handover folders remain
preserved historical snapshots.

## Limits and further hardening

This is an ordinary active-URLs table extraction/field-fidelity task with two
deterministic seeds and three physical mutation conditions. Standalone controls
reuse the same seed data across truncation and overwrite; they are not
independent datasets. No confidence intervals, representativeness, deleted-row
recovery, carving, repair or general forensic robustness claim follows. Actual
GUI execution duration was not measured, so no runtime ranking is made.

The companion helper now recovers only validated, complete row-journal frames
after an actual timeout, even when its state counter has not caught up. It keeps
the original CSV and journal unchanged, explicitly excludes any unterminated
trailing frame, and labels recovered output as a separate partial-result CSV.
No complete rows produces a failed, unscored attempt. Completed-worker count
inconsistencies remain protocol errors. Focused interruption tests cover this
behavior; the 18 recorded companion runs did not encounter that timeout window,
and their saved results and historical implementation snapshots remain unchanged.

Future work includes cross-host teammate validation, dashboard creation of
attribution corrections beyond its current read-only display, and separately
scoped Recent Activity/recovery-tool experiments.
