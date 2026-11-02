# Run the complete local smoke workflow

From the repository directory after installing `.[dev,member3]`:

```powershell
.venv\Scripts\python.exe scripts\smoke.py
```

The command creates a fresh folder under `smoke/` and prints its `summary.json`
path. Existing output is never replaced. To choose the folder or build filesystem
images as part of the same workflow:

```powershell
.venv\Scripts\python.exe scripts\smoke.py --output-dir smoke\filesystem-check --image-builder fat16-image
```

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

Read `summary.json` for observed counts and paths, and
`results/robustness/reports/REPORT-SMOKE-ROBUSTNESS/report.md` for comparisons.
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
