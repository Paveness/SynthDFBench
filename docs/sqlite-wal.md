# Offline SQLite WAL experiments

The framework now builds a deterministic synthetic Chrome-style database/WAL pair,
records the final committed URL answers independently, and applies WAL corruption
to a separate copy. `sqlite-chrome-wal` first creates a seeded clean history, then
commits one distinct title update per transaction without checkpointing those
updates. Synthetic salts and checksums are canonicalized for repeatability. This
procedure is fixture generation; it must never be applied to acquired evidence.

Install the `member3` extra. `sqlite-wal-payload-overwrite` additionally requires
Python `sqlite3.deserialize` and SQLite DBSTAT. Check the actual interpreter,
because Windows Python 3.12.0's SQLite 3.42.0 lacks DBSTAT. On this machine the
completion pass created `.venv-dbstat` using the Codex bundled Python 3.12.14 /
SQLite 3.53.1, with constrained project dependencies. Its base interpreter is
inside the installed Codex runtime; it is a local development environment, not a
portable environment to copy to another machine. Recreate it using an available
DBSTAT-capable Python if that base interpreter moves.

From the repository root, use a fresh ID:

```powershell
.\.venv-dbstat\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-wal.toml --severities 0.25 0.5 1 --experiment-id EXP-WAL-001
.\.venv-dbstat\Scripts\python.exe -m synthdfbench validate-experiment experiments/EXP-WAL-001
```

The runner adds an exact zero-severity control, verifies identical clean database
and WAL hashes and matching semantic truth, then publishes the experiment. Each
case inventories `history.sqlite` and `history.sqlite-wal` together. Evidence
contains only those two files; ground truth, baseline truth and transaction logs
are excluded from forensic input. The fixture transaction log and provenance are
retained in `ground_truth.json` notes. The earlier checkpointed baseline truth is
never substituted for the final committed answers.

Change the mutator in TOML or use `--mutator`:

| Plugin | Damage and severity |
| --- | --- |
| `sqlite-wal-tail-truncate` | Removes `floor(severity × committed transactions)` complete tail transactions. Keeps the WAL header and earlier complete transactions. |
| `sqlite-wal-partial-frame` | Removes `floor(severity × (frame size − 1))` bytes from the final frame, leaving an incomplete frame. |
| `sqlite-wal-payload-overwrite` | Zeros one 64-byte live-cell window per selected table-leaf frame. Selects `floor(severity × eligible frames)` frames with the stage seed. |

Payload options are `checksum_policy = "preserve"` (default, models checksum
failure) or `"recompute"` (controlled checksum-valid structural corruption).
Recomputed checksum fields are recorded as separate exact mutation ranges.
The main database remains byte-for-byte unchanged for every WAL operator. Zero
controls validate and copy the pair without DBSTAT discovery. Positive severities
can round down to no change; physical severity is not a promised record-loss rate.

Only open disposable copies when inspecting the pair with SQLite. Opening the
original database can create SHM files or checkpoint/delete the WAL. For external
testing, supply both files with adjacent, matching names; a tool that sees only
the main file receives the earlier baseline. Preserve the original case package
and record tool name, version, settings, outcome and complete export in a normal
tool-run record. The existing single-file `extract-sqlite-urls` runner does not
support these pairs and must not be used as a WAL recovery measurement.

Scoring targets final committed active URL values (`url`, `title`, `visit_count`,
`timestamp`). Retained earlier values count as differing observations under that
declared task. These answers document what was committed before damage; they do
not assert that lost or overwritten bytes remain physically recoverable. Ordinary
SQLite visibility checks and automated fixture tests are software checks, not
Autopsy recovery results. A real external tool experiment remains necessary.
