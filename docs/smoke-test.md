# Run the complete local smoke workflow

From the repository directory after [setup](setup-and-handover.md) and
installing `.[dev,member3]`:

```powershell
.venv\Scripts\python.exe scripts\smoke.py
```

The command creates a fresh folder under `smoke/` and prints its `summary.json`
path. Existing output is never replaced. To choose the folder or build filesystem
images as part of the same workflow:

```powershell
.venv\Scripts\python.exe scripts\smoke.py --output-dir smoke\filesystem-check --image-builder fat16-image
```

## URL and truncation workflow

Use a new `--output-dir` on every run. The script accepts `--seeds`, `--records`
and `--severities`. At least two distinct seeds and 25 URL records are required.
The default uses 100 URL records, seeds 12345 and 67890, and severity 0.25 and
0.5. Severity means the configured physical tail-page loss, not the fraction of
records that a tool must lose.

For each seed, the script:

1. Generates and validates an unchanged Chrome-style SQLite control and matching
   page-truncated variants, retaining independent semantic truth and evidence.
2. Executes the actual isolated Python SQLite active-`urls` query on each mutated
   artifact. The extractor receives the database and expected input hash only.
3. Evaluates usable CSV output, then records the measured execution status,
   runtime, settings, output, implementation source and diagnostics. Every run
   is validated after recording.
4. Saves the Markdown, JSON and CSV experiment report, then a robustness report
   combining both seeds with the existing compatibility rules.

The command succeeds only when the workflow finishes and every unchanged control
extracts all requested rows with TP equal to the record count, FP0 and FN0.
Damaged SQLite queries may succeed, return partial rows or fail. A failed query
is recorded with diagnostics and no score. An export rejected by the evaluator
is retained as an unscored attempt with an explicit limitation. Neither outcome
is replaced by invented zero metrics.

## Chrome visits workflow

To run the separate visits smoke test, choose a new destination:

```powershell
.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
.venv\Scripts\python.exe scripts\smoke.py --mode chrome-visits --output-dir smoke\visits-check
```

This mode has a fixed recipe: seed 12345, 100 generated URLs, one unchanged
CONTROL, and one M001 with a 0.25 partial-page overwrite, each packaged as ZIP.
The number of individual visits is taken from the pre-insertion ground truth,
so it is not assumed to equal 100. The severity is a fraction of eligible
SQLite pages, not a predicted percentage of records lost. `--seeds`, `--records`,
`--severities` and `--image-builder` are URL-mode options and are rejected when
explicitly supplied with this fixed visits recipe. A working SQLite DBSTAT and
serialize/deserialize round trip are required; the script checks them before
creating the destination. Existing destinations are rejected.

The visits command:

1. Generates and validates the matched cases. It checks that CONTROL's submitted
   bytes are unchanged and that M001's logged windows reconstruct actual changed
   bytes, including an overwrite on a page belonging to the `visits` table.
2. Uses the dashboard's case-bound extraction service to run the fixed, ordinary
   active-`visits` query against each mutated artifact in a private copy. The
   extractor receives no expected rows. It checks the original output and
   prepares the same CSV and provenance archive used by the dashboard.
3. Records each actual outcome and preserves those prepared bytes. The recording
   service scores usable exports with `chrome-visits-csv` and its fixed options;
   the evaluator compares all seven raw columns against the independent truth.
   An evaluator-rejected damaged export is retained with an explanation and no
   score. A genuine damaged query may also fail without an export or score.
4. Creates an experiment report, reopens it through the dashboard store to check
   all three report-file checksums and its experiment association, and checks
   that it contains both validated runs with their actual statuses and scores.

CONTROL must finish successfully and match every expected visit, with no false
positives or false negatives. A damaged score is observed, not prescribed.
Infrastructure, integrity, or publication errors fail the command. Read the
printed `summary.json` for the expected count, observed outcomes and paths to the
experiment, runs and report. The visits workflow does not create a robustness
report; it covers one fixed seed. Linux/Python 3.12 CI runs this mode in a fresh
destination, separately from the existing filesystem-image smoke workflow.

## Inspect the outputs

Read `summary.json` for observed counts and paths. For the URL workflow, use
`results/robustness/reports/REPORT-SMOKE-ROBUSTNESS/report.md` for comparisons.
For visits, use the experiment report path in the summary.
Generated experiment metadata retains `tool_status: not_run` because it describes
generation; actual observations live in separate `results/.../runs/` records.

To inspect these outputs in the dashboard:

```powershell
.venv\Scripts\python.exe -m synthdfbench dashboard --experiments-dir smoke\filesystem-check\experiments --results-dir smoke\filesystem-check\results
```

This validates the application integration and an ordinary active-table query.
It does not execute Autopsy, recover deleted rows, carve damaged pages or prove
that another forensic product works. An external Autopsy test still requires an
examiner to import the generated artifact/image, export its actual findings and
record those findings under the Autopsy tool identity. Building a filesystem
image in this workflow verifies construction; the built-in query reads the
artifact, rather than examining that image through a filesystem forensic tool.
