# Record actual native Autopsy observations

`scripts/record_member5_autopsy.py` records a supplied native Autopsy 4.23.1
SQLite-viewer export or a supplied viewer failure. It does not launch Autopsy,
create an observation, create a CSV or infer that a GUI examination happened.
The caller must explicitly confirm the observation using `--observed-gui`.

Choose a case from `results/member5-study-20261118/preparation.json`. Create a
provenance JSON document identifying its actual native data source:

```json
{
  "autopsy_db": "C:/path/to/native-case/autopsy.db",
  "data_source_obj_id": 123,
  "image_path": "C:/path/to/CASE-M5-TRUNC-S01-CONTROL.dd",
  "file_obj_id": 456
}
```

The numbers and paths above are illustrative. Use the observed native case's
actual object IDs and paths. `file_obj_id` is optional: the identified source
must contain exactly one `history.sqlite` for this bounded task. Relative paths
are resolved against the provenance JSON's folder.

The script opens the native case database read-only and uses SQLite's backup API
to preserve a consistent snapshot, including committed native WAL state. It
checks `tsk_image_names` for the supplied source ID and exact path, and checks
`tsk_files` for the database on that same source. A readable named image copy is
accepted only when its SHA-256 equals the original prepared evidence image.
Both image paths, source IDs and hashes remain in the preserved trace. The
original case evidence package remains the preserved input. This trace shows
what was registered in the native case; the viewer action and exported-file
attribution remain the caller's explicit observation.

From the repository root, after the actual GUI attempt:

```powershell
.venv\Scripts\python.exe scripts/record_member5_autopsy.py CASE-M5-TRUNC-S01-CONTROL --csv results/EXP-M5-TRUNC-S01/autopsy/control.csv --provenance results/EXP-M5-TRUNC-S01/autopsy/control-source.json --support results/EXP-M5-TRUNC-S01/autopsy/control-viewer.png --observed-gui --observation "Opened this source's history.sqlite, selected urls and exported the entire table" --run-id RUN-AUTOPSY-CONTROL-001
```

For a genuinely failed viewer attempt, use `--failed --error "actual observed
error"` instead of `--csv`. A partial exported result accepts `--partial --error
"actual limitation"` alongside `--csv`. Attach screenshots, reports or logs with
repeatable `--support`. Supply `--performed-at` only when the actual timestamp is
known, including its timezone; omitted execution time and duration stay unknown.

The tool identity is **Autopsy SQLite viewer**, version **4.23.1**. Settings
describe the active `urls` full-table CSV task with no ingest modules and raw
Chrome microsecond timestamps. Recorded input kind is **evidence**. Source paths
and per-case IDs live in provenance, rather than splitting otherwise compatible
tool settings into a different condition group for every case.

The original CSV is archived unchanged. Standalone cases use the explicit
generic CSV mapping for `id`, `url`, `title`, `visit_count` and `last_visit_time`.
WAL cases use only `sqlite-wal-urls-csv` against that case's validated
`expected_results.json` committed-prefix target.

A malformed CSV is preserved as an unscored observed export with its evaluation
limitation. It is not converted to a failed attempt with discarded output or to
an invented zero score. Failed viewer attempts have diagnostics and no export or
score. A valid evaluated empty CSV is a separate measured outcome.

`--normalize-export autopsy-sqlite-title-quotes-v1` explicitly requests the
existing narrow five-column title-quote derivation. The profile must validate
the exact supported shape; it does not apply to ordinary seven-column native
`urls` exports. An inapplicable request keeps the raw export unscored and records
why. Any applicable derivation is replayed and visibly qualified by the existing
core recording service. No values are silently rewritten.

Saved runs are under `results/<experiment-ID>/runs/`. The default run ID is
`RUN-AUTOPSY-001`; all three cases in one experiment share that runs folder, so
use distinct explicit IDs such as `RUN-AUTOPSY-CONTROL-001`,
`RUN-AUTOPSY-M001-001` and `RUN-AUTOPSY-M002-001`. Repeated actual examinations
need new run IDs. Existing records are protected.
