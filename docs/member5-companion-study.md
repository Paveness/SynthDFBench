# Member 5 companion study

`scripts/run_member5_study.py` prepares six experiments, each containing a control
and severities 0.25 and 0.5. Two seeds (12345, 67890) are used for standalone
truncation, partial-page overwrite and complete-transaction WAL tail loss. Every
case has 100 URL records and a FAT16 image; WAL fixtures contain ten committed
title-update transactions.

From the repository root, with the standard capable environment and Sleuth Kit
installed, run:

```powershell
.venv\Scripts\python.exe scripts/run_member5_study.py --prepare-only
.venv\Scripts\python.exe scripts/run_member5_study.py --tool-dir .tools/sleuthkit-4.15.0-win32/bin
```

The first command makes the 18 images available for native Autopsy examination.
The second verifies and extracts each image with real `mmls`, `fsstat`, `fls` and
`icat` executions, then runs an isolated ordinary SQLite URL query on a private
copy. This companion method is recorded as **TSK + Python sqlite3 active URLs
query** with **evidence** input attribution. It does not create Autopsy results.

The worker receives only the private database/pair and output paths. It receives
no ground truth, expected results or mutation ledger. WAL files stay adjacent;
`immutable=1` is deliberately omitted because it would ignore the WAL. Read-only
SQLite, query-only mode and disabled trusted schema apply to private evidence
copies; any SHM files are confined there. Authoritative TSK extractions and case
packages are verified unchanged. The process has a 30-second timeout.

Each `results/<experiment>/verification/<case>/TSKPY-001` directory preserves TSK
commands/stdout/stderr, extracted bytes, private query inputs, CSV, row journal,
worker errors/runtime/timing, script snapshots and checksums. Failed queries have
no score; partial outputs retain their actual preceding rows and failure reason.
An unscorable export retains its parser diagnostic. No row is synthesized from
the expected answers. Standalone cases use the declared generic CSV task; WAL
cases use `sqlite-wal-urls-csv` and their independently derived retained-prefix
expectations.

For an actual worker timeout, the helper validates LF-terminated row-journal
frames rather than trusting a potentially stale state counter. Complete observed
rows are serialized to a separate `timeout-complete-rows.csv`, with an explicit
partial status and timeout error. The original worker CSV and exact journal
bytes remain preserved; an unterminated trailing frame is excluded with its byte
count recorded. No complete rows yields a failed attempt without a usable export.
Malformed complete frames and completed-worker count mismatches stop recording
as protocol errors. These changes affect future interrupted attempts; the saved
18-case study did not encounter this timeout window and remains unchanged.

Recipes and the full image/hash inventory are in `results/member5-study-20261118/
preparation.json` and `results/<experiment>/study-recipe.json`. Verified tool-run
records and report snapshots are saved in the usual results directories. The
companion summary and robustness report remain separate from native Autopsy
observations, which must come from its real SQLite-viewer exports. Re-running
verifies existing evidence and completed companion attempts; incomplete attempt
directories are preserved and cause an error rather than being overwritten.

These two seeds and three physical conditions are a bounded engineering study.
They do not establish general forensic recovery rates or independent repetitions.
For standalone overwrite, lower exact-field scores can coexist with 100 exported
rows. For WAL truncation, both cases can correctly score 1 against their separate
retained-prefix states. Failed/unscored outcomes remain unavailable, not zero.

## Loading the native Autopsy study case

`scripts/load_member5_autopsy.py` copies the prepared images to uniquely named
`results/<experiment>/autopsy/inputs/<case-id>.dd` files and verifies their hashes.
With Autopsy fully closed, it sequentially calls the installed official CLI with
`--addDataSource` and `--listAllDataSources`; it never requests `--runIngest`.
Each invocation must exit before the next begins. Native SQLite-viewer exports
are then made from the resulting case in the normal application.

The official CLI lookup expects a timestamp-suffixed case folder. For a newly
created empty GUI case, `--create-cli-case` preserves it and creates a separate
timestamp-suffixed case with the same display name through `--createCase`:

```powershell
.venv\Scripts\python.exe scripts/load_member5_autopsy.py --case-dir 'C:\path\to\Autopsy-M5-20261118\SDFB-M5-20261118' --create-cli-case --resume
```

The loader preserves invocation requests, stdout/stderr, exit statuses, native
Command Output JSON and source-object mappings under the study's `autopsy-load`
folder. It verifies backing-image hashes and native `history.sqlite`/WAL inventory
before accepting each source. A verified existing native source is reused only
with `--resume`; duplicates and changed inputs stop loading. Native case tables
are read for attribution and are never modified directly by the script. Open the
case path in `autopsy-load/native-mapping.json`, which can differ from the original
empty GUI case.

Autopsy's installed 4.23.1 bytecode and the tagged official source show that the
Application viewer detects a missing MIME type directly from file contents; a
separate File Type Identification ingest run is unnecessary for these SQLite
headers. The SQLite viewer discovers adjacent WAL companions and exports the
entire selected table. Its export appends `.csv` to the selected filename and
does not double embedded quotes. Preserve real exports and investigate any quote
issue through an explicit, archived derivative rather than editing raw files.
Source references: [official CLI guide](https://www.sleuthkit.org/autopsy/docs/user-docs/4.23.0/command_line_ingest_page.html),
[SQLite viewer](https://github.com/sleuthkit/autopsy/blob/autopsy-4.23.1/Core/src/org/sleuthkit/autopsy/contentviewers/SQLiteViewer.java),
[SQLite reader](https://github.com/sleuthkit/autopsy/blob/autopsy-4.23.1/Core/src/org/sleuthkit/autopsy/coreutils/SQLiteTableReader.java),
[Application viewer](https://github.com/sleuthkit/autopsy/blob/autopsy-4.23.1/Core/src/org/sleuthkit/autopsy/contentviewers/FileViewer.java),
and [file-type detector](https://github.com/sleuthkit/autopsy/blob/autopsy-4.23.1/Core/src/org/sleuthkit/autopsy/modules/filetypeid/FileTypeDetector.java).
