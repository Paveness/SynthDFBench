# Member 5 bounded SQLite study

The bounded study authorized for this completion pass on 18 November 2026 uses two deterministic
seeds and three selected mutations. Its purpose is to finish a traceable engineering
evaluation, including failure outcomes and complete exports, before drawing the
project's conclusions. Two seeds do not establish statistical representativeness.

## Matrix and methods

| Family | Generator | Mutator | Seeds | Requested levels |
| --- | --- | --- | --- | --- |
| Standalone truncation | sqlite-chrome-history, 100 URLs | member3-database-truncation | 12345, 67890 | 0, 0.25, 0.5 |
| Standalone overwrite | sqlite-chrome-history, 100 URLs | member3-partial-page-overwrite | 12345, 67890 | 0, 0.25, 0.5 |
| WAL committed-prefix extraction | sqlite-chrome-wal, 100 URLs, ten committed title updates | sqlite-wal-tail-truncate | 12345, 67890 | 0, 0.25, 0.5 |

There are six matching experiments and 18 cases. Every case uses `fat16-image`
with a 32 MiB FAT16 partition after an MBR gap. Each image contains only its
mutated artifact bundle; the WAL pair retains adjacent matching names. Ground
truth and mutation ledgers are outside the submitted image.

Both declared methods receive the same saved image bytes:

1. **Autopsy SQLite viewer 4.23.1.** Import the image as a disk image without
   ingest modules, select its `history.sqlite`, open Application/SQLite, select
   `urls`, and export the entire table. This is an active-table viewer task.
2. **TSK + Python sqlite3 active URLs query.** Sleuth Kit 4.15.0 enumerates and
   extracts the image's files; a bounded Python 3.12.14 / SQLite 3.53.1 process
   queries a disposable database/pair copy. The process receives no answer key.

These methods share the Sleuth Kit filesystem lineage. Their SQLite query paths
and versions differ; they are not independent filesystem implementations. The
study does not enable Recent Activity, deleted-row carving or repair modules.

## Ground truth and scoring

The standalone task compares generated active URL IDs and `url`, `title`,
`visit_count`, and `last_visit_time`. IDs must match exactly; URL/title whitespace,
case and query strings remain significant. Visit counts are explicit integers.
The raw last-visit value is Chrome microseconds since 1601-01-01 UTC, converted
only by the configured evaluator. The generator's truth timestamp is implicit
UTC at whole-second precision. Extra raw table columns remain archived but unscored.

An exact record contributes one TP. A wrong field contributes one FP and leaves
one FN; an unknown extra row is FP, and an expected row without a correct match
is FN. Matching is one-to-one. Repeated output candidates count as FP after at
most one correct candidate matches. Precision is TP/(TP+FP), recall TP/(TP+FN),
and F1 is 2TP/(2TP+FP+FN). Undefined denominators use the evaluator's documented
zero convention for a valid evaluated export.

For WAL, the primary task is `SQLITE-WAL-URLS-001`. Independent baseline records
and a declared transaction ledger are replayed only through the retained complete
commit prefix. Physical WAL hashes/boundaries and disposable SQLite checks verify
that expected state. The original fully committed truth is separately preserved.
Severity 0.25 removes floor(10×0.25)=2 commits, retaining eight; severity 0.5
removes five, retaining five. Correct extraction can therefore score F1=1 at
both levels. That establishes correct retained-state handling and does not show
recovery of the removed transactions.

Whole-database truncation removes a rounded-down fraction of non-header pages.
Page overwrite selects a rounded-down fraction of eligible leaf pages and writes
one 64-zero-byte window per selected page. Requested severity is physical damage,
not a promised row-loss rate. Preserve the exact offsets and measured changes in
each case's `mutation.json` when interpreting the curves.

## Source attribution and preservation

Each native Autopsy input has a readable named image copy whose hash must equal
the original generated image. Supported CLI imports retain their commands and
native Command Output. The native case database maps each image object ID to its
exact path and `history.sqlite` object. The recording service archives a consistent
read-only database snapshot and the explicit GUI observation, alongside untouched
CSV exports and supporting screenshots/logs. New image tests use **Evidence package**.

The initial audit found no historical Autopsy exports on this machine. Existing
Python smoke attempts correctly used **Artifact**, even where a FAT16 image had
also been generated; those originals remain unchanged. A future proven mistaken
input label can use the append-only correction service. Its overlay changes the
effective attribution of the same original attempt and never creates another run.

Failed viewer/export attempts retain their actual diagnostic and no accuracy
score. An export that exists but fails strict parsing remains archived and
unscored, with an explicit limitation. A valid evaluated empty export is a
different measured result. No expected values fill missing output cells.

## Analysis and completion rule

Record one actual attempt per declared case and method. Additional genuine
executions receive distinct run IDs and are counted as repeats; no best/latest
attempt is silently selected. The final coverage denominator is 36 case/method
combinations. Every combination must have a completed observed outcome, including
documented failures, before describing this matrix as complete.

Keep compatible generator/mutator/tool/input/evaluator conditions together.
Publish all attempts, micro and attempt-macro metrics, case-macro metrics that
average reruns within a case first, severity curves, and exact failure reasons.
Missing or failed scores remain gaps. Known tool execution time was not measured
for the GUI method, so no comparative runtime claim is made.

Use `scripts/run_member5_study.py`, `scripts/load_member5_autopsy.py`,
`scripts/record_member5_autopsy.py` and `scripts/analyze_study.py` for the recorded
workflow. Generated studies stay in durable `experiments/` and `results/`
directories and are backed up separately from the source repository.
