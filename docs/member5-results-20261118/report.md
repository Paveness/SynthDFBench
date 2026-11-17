# Consolidated study analysis

Validated experiments: 6. Recorded attempts: 36. Scored attempts: 28.

Declared case/tool coverage: 36 combinations; 0 without a recorded attempt.

The complete observations, repeated attempts and missing combinations are preserved in attempts.csv and coverage.csv.

## Observed comparison table

Each row belongs to its full condition group in study.json. Case macro F1 weights each scored case equally after averaging its repeats. These are descriptive observations.

| Group | Tool/version | Mutator | Severity | Cases scored/recorded | Attempts scored/recorded | Repeats | Partial | Failed | Micro P | Micro R | Micro F1 | Case macro F1 |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| GROUP-13E32F01C52B | autopsy sqlite viewer 4.23.1 | sqlite-wal-tail-truncate | 0.000 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-13E32F01C52B | autopsy sqlite viewer 4.23.1 | sqlite-wal-tail-truncate | 0.250 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-13E32F01C52B | autopsy sqlite viewer 4.23.1 | sqlite-wal-tail-truncate | 0.500 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-4126E3A8DEC8 | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | member3-partial-page-overwrite | 0.000 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-4126E3A8DEC8 | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | member3-partial-page-overwrite | 0.250 | 2/2 | 2/2 | 0 | 0 | 0 | 0.995 | 0.995 | 0.995 | 0.995 |
| GROUP-4126E3A8DEC8 | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | member3-partial-page-overwrite | 0.500 | 2/2 | 2/2 | 0 | 0 | 0 | 0.985 | 0.985 | 0.985 | 0.985 |
| GROUP-4FCD7D5C04E0 | autopsy sqlite viewer 4.23.1 | member3-database-truncation | 0.250 | 0/2 | 0/2 | 0 | 0 | 2 | N/A | N/A | N/A | N/A |
| GROUP-4FCD7D5C04E0 | autopsy sqlite viewer 4.23.1 | member3-database-truncation | 0.500 | 0/2 | 0/2 | 0 | 0 | 2 | N/A | N/A | N/A | N/A |
| GROUP-5DD9FED850CC | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | member3-database-truncation | 0.000 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-753A04428DBA | autopsy sqlite viewer 4.23.1 | member3-partial-page-overwrite | 0.000 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-753A04428DBA | autopsy sqlite viewer 4.23.1 | member3-partial-page-overwrite | 0.250 | 2/2 | 2/2 | 0 | 0 | 0 | 0.995 | 0.995 | 0.995 | 0.995 |
| GROUP-753A04428DBA | autopsy sqlite viewer 4.23.1 | member3-partial-page-overwrite | 0.500 | 2/2 | 2/2 | 0 | 0 | 0 | 0.985 | 0.985 | 0.985 | 0.985 |
| GROUP-799E7FFD36FF | autopsy sqlite viewer 4.23.1 | member3-database-truncation | 0.000 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-C6F993F3045D | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | sqlite-wal-tail-truncate | 0.000 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-C6F993F3045D | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | sqlite-wal-tail-truncate | 0.250 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-C6F993F3045D | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | sqlite-wal-tail-truncate | 0.500 | 2/2 | 2/2 | 0 | 0 | 0 | 1.000 | 1.000 | 1.000 | 1.000 |
| GROUP-F52D2745F522 | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | member3-database-truncation | 0.250 | 0/2 | 0/2 | 0 | 0 | 2 | N/A | N/A | N/A | N/A |
| GROUP-F52D2745F522 | tsk + python sqlite3 active urls query The Sleuth Kit ver 4.15.0; Python 3.12.14; SQLite 3.53.1 | member3-database-truncation | 0.500 | 0/2 | 0/2 | 0 | 0 | 2 | N/A | N/A | N/A | N/A |

## Failure and limitation analysis

Exact recorded error descriptions are retained. A failed attempt has no recovery score; partial attempts retain a score only when a valid export was evaluated.

- GROUP-4FCD7D5C04E0, severity 0.250, failed: 1 attempt(s). SQLite Application viewer failed for file71: SQLITE_CORRUPT database disk image is malformed.
- GROUP-4FCD7D5C04E0, severity 0.250, failed: 1 attempt(s). SQLite Application viewer failed to display file26: SQLITE_CORRUPT database disk image is malformed; no valid urls table/export available.
- GROUP-4FCD7D5C04E0, severity 0.500, failed: 1 attempt(s). SQLite Application viewer failed for file41: SQLITE_CORRUPT database disk image is malformed.
- GROUP-4FCD7D5C04E0, severity 0.500, failed: 1 attempt(s). SQLite Application viewer failed for file86: SQLITE_CORRUPT database disk image is malformed.
- GROUP-F52D2745F522, severity 0.250, failed: 2 attempt(s). open: DatabaseError: database disk image is malformed
- GROUP-F52D2745F522, severity 0.500, failed: 2 attempt(s). open: DatabaseError: database disk image is malformed

## Severity profiles

![GROUP-13E32F01C52B severity profile](figures/group-13e32f01c52b.png)

[SVG figure](figures/group-13e32f01c52b.svg). Condition group: GROUP-13E32F01C52B.

![GROUP-4126E3A8DEC8 severity profile](figures/group-4126e3a8dec8.png)

[SVG figure](figures/group-4126e3a8dec8.svg). Condition group: GROUP-4126E3A8DEC8.

![GROUP-5DD9FED850CC severity profile](figures/group-5dd9fed850cc.png)

[SVG figure](figures/group-5dd9fed850cc.svg). Condition group: GROUP-5DD9FED850CC.

![GROUP-753A04428DBA severity profile](figures/group-753a04428dba.png)

[SVG figure](figures/group-753a04428dba.svg). Condition group: GROUP-753A04428DBA.

![GROUP-799E7FFD36FF severity profile](figures/group-799e7ffd36ff.png)

[SVG figure](figures/group-799e7ffd36ff.svg). Condition group: GROUP-799E7FFD36FF.

![GROUP-C6F993F3045D severity profile](figures/group-c6f993f3045d.png)

[SVG figure](figures/group-c6f993f3045d.svg). Condition group: GROUP-C6F993F3045D.


## Interpretation and limitations

- Only validated published tool-run records are observations. Generated cases without a run are coverage gaps.
- All selected attempts are retained. Repeated attempts of one case are not independent generated datasets or new seeds.
- Micro metrics pool attempt counts; attempt-macro metrics weight each scored attempt equally. Case-macro metrics first average repeats within each case, then weight scored cases equally.
- Failed, unscored and unrecorded outcomes have no numeric score. A scored empty export can be a measured zero.
- Condition groups require matching generator/mutator options, tool version/settings, input kind, processing and evaluator/task. Unknown tool metadata never establishes compatible conditions.
- F1 measures the declared matching task. Original-value fidelity, active-row extraction, WAL committed-state expectations and deleted-data recovery are different tasks.
- Severity is specific to each mutation operator and is not the percentage of lost records. Cross-operator or cross-task scores do not establish a tool ranking.
- Saved input_kind and attribution statements describe reported provenance; integrity validation cannot prove what an external GUI examined.
- Plots show case-macro observed scores and attempt min/max ranges, not confidence intervals. Missing observations are gaps; no extrapolation is made.

## Input provenance

- EXP-M5-TRUNC-S01: experiment.json SHA-256 `7a04794682427d5dcc9a8f6a123a48a3011a3e7d78f505c95963609c8260cfd6`. Source directory: C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench\experiments\EXP-M5-TRUNC-S01.
- EXP-M5-TRUNC-S02: experiment.json SHA-256 `9be05db35272b297067894bf34d21d5babfb1442ff40ce2254738f385cf69fac`. Source directory: C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench\experiments\EXP-M5-TRUNC-S02.
- EXP-M5-OVER-S01: experiment.json SHA-256 `d96a5693387a9fa3c6c8c26ad75be2aa13e031f63d77de3de0e8438422a0df46`. Source directory: C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench\experiments\EXP-M5-OVER-S01.
- EXP-M5-OVER-S02: experiment.json SHA-256 `8458819b2a3e4bd7852d17869f79fd0dd05354e6bd77f66e799433c30c7313d1`. Source directory: C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench\experiments\EXP-M5-OVER-S02.
- EXP-M5-WAL-S01: experiment.json SHA-256 `ff4ccec842073b4e714b58a4a91f9a86dfcb93c671859856ff42af77a55d7e36`. Source directory: C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench\experiments\EXP-M5-WAL-S01.
- EXP-M5-WAL-S02: experiment.json SHA-256 `c09a9a34ed25b693eb680fba25122ab8032cc848efd7a05a34ea60df1e4db3ff`. Source directory: C:\Users\xuxiz\Documents\SIT\Digital Forensics\Project\SynthDFBench\experiments\EXP-M5-WAL-S02.
