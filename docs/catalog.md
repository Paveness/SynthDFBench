# Build a derived SQLite experiment catalog

The catalog indexes validated experiment, case, tool-run and saved experiment
report metadata. Portable JSON packages and their evidence/export bytes remain
authoritative. The catalog neither executes tools nor changes source records.
Python's standard SQLite library supplies the database; no database server or
additional installation is required.

```powershell
.venv\Scripts\python.exe -m synthdfbench catalog-build experiments/EXP-EXAMPLE --results-root results --output-dir results/catalogs/CATALOG-FIRST
.venv\Scripts\python.exe -m synthdfbench catalog-summary results/catalogs/CATALOG-FIRST
.venv\Scripts\python.exe -m synthdfbench catalog-list results/catalogs/CATALOG-FIRST --table runs --experiment-id EXP-EXAMPLE
```

Replace the example experiment path with an existing experiment. Provide several
experiment directories to index a larger study, including child directories
from a [generated batch](batch.md). Results are read from
`<results-root>/<experiment-ID>/`. If you specify `--results-root`, give the
existing parent directory of the experiment results folders, such as
`./results`. Common layout errors include passing the project folder when its
results live in a nested `results` folder, passing the experiment inputs parent,
and passing one experiment's results folder. Omitting the option
uses `./results` and permits it to be absent. An existing empty results root or
an experiment without observations produces zero run records. Failures and
unscored results have SQL `NULL` metrics.

The manifest and `catalog-summary` record the selected results root and list
experiments whose results directories were absent when the snapshot was built.
When that list is nonempty, `catalog-build` prints a warning on stderr and still
writes the new catalog path to stdout. Older snapshots may omit this coverage
information.

The new snapshot directory contains `catalog.sqlite`, `manifest.json` and
`checksums.sha256`. SQLite tables are `experiments`, `cases`, `runs` and `reports`.
Each retains source IDs, paths and hashes plus full JSON metadata in
`document_json`. `catalog-list` omits the large JSON column for readable output.
Experiment IDs namespace run/report IDs, so the same run name in two experiments
does not collide. Attribution corrections produce one effective run row under
the original run ID, with original input kind and complete correction provenance.

Source hashes, schemas, cases, captured outputs and correction chains are
validated through the existing core. Saved reports are validated immutable
snapshots; they may predate later observations or corrections. A second source
collection before publication detects newly added, changed or removed source
records. Invalid inputs block publication. Output inside a source experiment or
its result tree is rejected; existing snapshot directories are protected.

Listing and summary open SQLite read-only after verifying snapshot hashes. They
describe the indexed snapshot, not live source freshness. Build a new catalog
directory after adding an observation or changing locations. Absolute source
paths are informational provenance: after moving portable records, verify them
with the supported location overrides and rebuild the catalog with their new
experiment paths/results root. This catalog does not index arbitrary study
analysis folders or cross-experiment robustness reports.
