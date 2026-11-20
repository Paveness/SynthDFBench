# SynthDFBench

**[User manual](docs/user-manual.md)** · **[Installable wheel](release/README.md)** · **[Evaluation results](docs/member5-results-20261118/README.md)** · **[Project guide](docs/project-guide.md)**

SynthDFBench generates synthetic SQLite evidence, applies controlled damage, and
compares forensic exports with independently recorded answers. Its CLI and local
dashboard share the same generation, validation, recording and reporting services.
Profiles include Chrome URLs, visits and downloads, Android SMS, and paired
SQLite databases and write-ahead logs. Evidence can be packaged as ZIP or raw
FAT16, verified by SHA-256 and reproduced from its saved recipe.

The completed comparison used 18 FAT16 images and two examination methods.
It records 28 scored successes and eight failures across 36 attempts.
The study measures active-row extraction and field fidelity under its declared
conditions. See the [results and limitations](docs/member5-outcomes.md).

Member 5 workflows now include [consolidated study analysis](docs/member5-analysis.md),
[recording actual Autopsy exports](docs/member5-autopsy-recording.md), and
[append-only input-attribution corrections](docs/run-attribution-corrections.md).
The [bounded study protocol](docs/member5-study-protocol.md) defines the selected
cases, methods, scoring rules and interpretation limits.

Source repository: [Paveness/SynthDFBench](https://github.com/Paveness/SynthDFBench)
(private; access must be granted to collaborators).

To obtain a fresh copy after receiving repository access:

~~~cmd
git clone https://github.com/Paveness/SynthDFBench.git
cd SynthDFBench
~~~

Generated cases, experiments, result exports/reports and local virtual environments
are excluded from Git. They remain on the machine that generated them. See the
[GitHub workflow guide](docs/github-workflow.md) for saving changes and collaboration.

## Start here

Use one project environment, **.venv**, for the CLI, dashboard and every
integrated plugin. For the supported **Windows x86-64 setup**, follow
[Setup and handover](docs/setup-and-handover.md). It uses a capable Python/SQLite
build from **.runtime**, installs project dependencies into **.venv**, and checks
DBSTAT/deserialize. An existing environment with a different base interpreter is
preserved until a deliberate backup/rebuild; setup never silently replaces it.

After setup, run these Windows Command Prompt commands from the repository:

~~~cmd
.venv\Scripts\python.exe -m synthdfbench doctor --require-dbstat
.venv\Scripts\python.exe -m pytest tests -q
~~~

Activation is optional. When your prompt already starts with **(.venv)**, use
**python** instead of **.venv\Scripts\python.exe** in these commands.
The installed console command is also available as **.venv\Scripts\synthdfbench.exe**.
On macOS/Linux, create **.venv** with your chosen Python 3.11+ interpreter and
use **.venv/bin/python**. Verify the SQLite capabilities required by the selected
plugins. The full Windows installation steps are in the setup guide; recreate
your own environment after cloning.

### Open the dashboard

With your environment activated, run from this project folder:

~~~cmd
python -m synthdfbench dashboard
~~~

Choose **Create experiment** to select a generator, corruption method, seed,
plugin options and severity levels. The unchanged control is added automatically;
generation uses the same runner and matching checks as the CLI. A completed
experiment appears in the sidebar without replacing existing experiments.

Choose a saved experiment in the sidebar to verify its inputs, inspect every
recorded attempt, open input folders and read saved reports. The GUI discovers
experiments from their saved metadata; it is not tied to one experiment ID or
mutator. Keep the terminal open and press Ctrl+C there to stop it.

After testing a case externally, choose **Record tool run** in the case inspector
to save the tool details, outcome, export and optional evaluation. See the
[GUI recording walkthrough](docs/gui-tool-run-recording.md) for each step and its
purpose. Choose **Generate report** under **Saved reports** to save a combined
snapshot and read it immediately; see the [GUI report walkthrough](docs/gui-report-generation.md).
The report form lets you select test cases and a tool. All cases start selected;
every matching attempt of each chosen case is retained. Include CONTROL for a
baseline comparison. The CLI offers the same scope with repeatable `--case-id`.
Choose **Combined robustness report** in the toolbar to select multiple experiments,
retain all recordings and save a cross-experiment summary using the existing reporting
service. See the [GUI robustness walkthrough](docs/gui-robustness-reporting.md).
For Member 3’s standalone database mutations, follow the [GUI testing guide](docs/member3-gui-testing.md).
The [Member 3 acceptance guide](docs/member3-final-acceptance.md) defines all five
physical operators and their byte/preservation checks. For the three WAL damage
operators and mixed transactions use [Member 3 WAL mutation fixtures](docs/wal-integration.md),
generator `sqlite-chrome-wal-damage`, and [examples/chrome-wal.toml](examples/chrome-wal.toml).
The existing `sqlite-chrome-wal` committed-prefix extraction/scoring task remains
separate and uses [its original recipe and evaluator](docs/sqlite-wal.md).
External tool execution remains manual. See the [GUI creation walkthrough](docs/gui-experiment-creation.md)
for a first experiment and an explanation of each field.

The recording form also has an explicit, narrow derivative option for the
documented Autopsy SQLite title-quote CSV issue. It preserves the raw export,
records the transformation and evaluates only the separately hashed derived
values. Reports visibly retain that qualification.
See the [dashboard walkthrough](docs/dashboard.md) for each step and its purpose,
custom folder options and an explanation of the code.

### First examination in Autopsy

For a defined external extraction test, choose **Create experiment → SQLite
active-row extraction · 12 known rows**. This creates one intact database with
predeclared answers and an exact evaluator. Follow the
[SQLite extraction test walkthrough](docs/sqlite-extraction-test.md) to test it in
Autopsy, record the raw export and save a report. Expected results are TP12,
FP0, FN0 and F1=1; these become observed results only after the external test.
The fixture is a fixed table-viewer/CSV test, not Chrome history or deleted-data recovery.

To generate the same 12-row experiment from the project root in Command Prompt,
use the commands below. If the ID already exists, open that experiment or use
a fresh ID consistently. The [extraction walkthrough](docs/sqlite-extraction-test.md)
continues with the control database, native Autopsy export and report.

~~~cmd
.venv\Scripts\python.exe -m synthdfbench experiment --config examples/sqlite-extraction.toml --clean-only --experiment-id EXP-SQLITE-EXTRACT-001
.venv\Scripts\python.exe -m synthdfbench validate-experiment experiments\EXP-SQLITE-EXTRACT-001
~~~

### Additional extraction tests

For a clean **100-URL Chrome-style history** baseline, follow the
[Chrome extraction walkthrough](docs/chrome-extraction-test.md). It uses the
existing generator and generic CSV evaluator, with an independent reference key
and a manual Autopsy SQLite-viewer export.

For a paired SQLite database/WAL exercise with independently defined committed-prefix answers, follow the [SQLite WAL walkthrough](docs/sqlite-wal.md).

For a matching **100-URL control and one truncated Chrome-style database**, follow
the [Chrome truncation walkthrough](docs/chrome-truncation-test.md) to test both
with the same Autopsy procedure and record their actual outcomes.

For a matching **100-URL control and one localized partial-page overwrite**, follow
the [Chrome overwrite walkthrough](docs/chrome-overwrite-test.md). Positive overwrite
needs a DBSTAT-capable SQLite preparation runtime; the guide explains the local
environment, physical severity and manual Autopsy recording procedure.

For a separate **individual Chrome visits** task, follow the
[Chrome visits overwrite walkthrough](docs/chrome-visits-overwrite-test.md).
It compares all seven raw visits-table columns with pre-mutation visit truth;
the number of visits varies with the generated URL rows. Expected values are
conditional and tool outcomes must be recorded from actual attempts.

For a second, bounded extraction method, **extract-sqlite-urls** queries the active
**urls** table from a verified private SQLite copy and preserves a CSV, row journal
and execution provenance. Recording and scoring are separate supervised steps;
see the [SQLite extraction comparison](docs/sqlite-extraction-comparison.md).
For saved Chrome-style cases, the case inspector now offers **Run SQLite extraction**.
Review its complete rows, errors and preserved outputs, then choose **Review and record**
and explicitly **Save tool run** if wanted. Execution alone creates no recording or score.
For a Chrome visits case, the dashboard selects the fixed active **visits** query
and prepares its original `visits.csv` for **chrome-visits-csv**; for a Chrome
history case, it retains the existing active **urls** query and generic CSV mapping.
See the [GUI SQLite extraction walkthrough](docs/gui-sqlite-extraction.md).

### Automated 10-row demo

In Command Prompt, from the project root, generate the standalone demo case and
read its submitted SQLite file with the supplied Python script. Use fresh case
and export names when repeating the demo.

To let the generator choose a case ID, omit `--case-id CASE-FIRST`. Use the case
ID at the end of the printed path in place of `CASE-FIRST` in each following
command. The generator rejects IDs that are already in use.

~~~cmd
.venv\Scripts\python.exe -m synthdfbench generate --config examples/demo.toml --case-id CASE-FIRST
.venv\Scripts\python.exe -m synthdfbench validate cases\CASE-FIRST
.venv\Scripts\python.exe examples/export_demo_results.py cases/CASE-FIRST --output demo-results.csv
.venv\Scripts\python.exe -m synthdfbench evaluate cases/CASE-FIRST --results demo-results.csv
~~~

The unchanged case yields 10 correct records, precision 1, recall 1 and F1 1.
This checks the framework with an actual Python demo readback. If you record
the demonstration CSV, use `Python demo SQLite reader` as the tool name.

### First SQLite corruption experiment

Start with **sqlite-demo-title-bitflip** for a readable Autopsy export exercise.
It changes one title byte in a seeded subset of demo records, keeps all rows
queryable, and verifies both structural integrity and the intended field changes.
See the [readable corruption walkthrough](docs/readable-sqlite-corruption.md)
for new paired cases, expected scores, and the limits of this experiment.

### Generate a matching experiment in one command

With your virtual environment activated, run:

~~~cmd
python -m synthdfbench experiment --config examples/sqlite-demo-title-bitflip.toml --severities 0.1 0.2 0.4 --experiment-id EXP-BITFLIP-001
python -m synthdfbench validate-experiment experiments\EXP-BITFLIP-001
~~~

This produces an unchanged control and three corrupted cases under
**experiments/EXP-BITFLIP-001/cases/**. All use the same seed and plugin settings.
The runner checks that their actual clean evidence bytes and ground-truth contents
match, checks the control is unchanged, and publishes the whole set together.
Existing experiments are protected; use a new ID or omit it for an automatic ID.
The selected mutator must support a byte-preserving severity-zero control.

**experiment.json** links each severity to its case, artifact and evidence paths.
It describes generation only: tool_status is **not_run**, and it contains no
forensic-tool scores. Autopsy execution, export and evaluation remain separate.
Read the [experiment runner walkthrough](docs/experiment-runner.md) for each
step, its purpose, example output and the implementation map.

### Record a forensic-tool attempt

After testing a case and exporting its results, use **record-run** to save the
tool version, settings, outcome and protected-by-checksum copies of its outputs.
Use **validate-run** to check those copies and their links to the original case.
The default location is **results/<experiment-or-case-ID>/runs/<run-ID>/**.
Folders are created automatically. This records manual observations; it does
not launch Autopsy. Failed exports retain an error description and no score.
Read the [tool run recording walkthrough](docs/tool-run-recording.md) for the
step-by-step explanation and commands for your EXP-BITFLIP-001 results.

### Combine recorded attempts into an experiment report

~~~cmd
python -m synthdfbench report-experiment experiments\EXP-BITFLIP-001 --tool Autopsy --report-id REPORT-AUTOPSY-001
~~~

This validates the experiment and recorded attempts, groups matching tool settings,
and writes **report.md**, **report.csv**, **report.json** and checksums under
**results/EXP-BITFLIP-001/reports/REPORT-AUTOPSY-001/**. Every selected attempt is
retained; failures and missing results have no invented scores. F1 changes require
one eligible matching control. Omit the report ID to create a new snapshot with an
automatic ID. Read the [combined report walkthrough](docs/combined-experiment-report.md)
for the implementation steps, comparison policy and interpretation of your results.

The **sqlite-tail-truncate** plugin removes whole pages from the end of a
standalone SQLite database copy. It preserves page 1, logs the exact deleted
range, and leaves the original evidence and ground truth intact.
See the [step-by-step walkthrough](docs/first-sqlite-corruption.md) for the code,
severity definition, paired control/damaged cases, tests, and Autopsy workflow.

## Architecture

~~~text
CLI (argparse)
  |
  +-- configuration (TOML + validated overrides)
  |
  +-- generate_experiment() ---> matching control + variants + experiment.json
  |       (calls generate_case for each variant, then verifies matching inputs)
  |
  +-- generate_case()
        |
        +-- Generator ------> clean artifact bundle + semantic ground truth
        +-- Mutator --------> separate mutated bundle + exact change descriptions
        +-- ImageBuilder ---> evidence container containing mutated files only
        +-- Core -----------> manifest + checksums + validation + case publication

External forensic tool ---> normalized result export
                                      |
                                 evaluate_case()
                                      |
                                  Evaluator
                                      |
                              evaluation report
                                      |
tool version + settings + outcome ---> record_tool_run()
                                      |
                              run record + output copies
~~~

The CLI is a thin adapter. The reusable service functions are **generate_case**,
**validate_case**, **evaluate_case**, **record_tool_run**, and **validate_tool_run**.
They contain no command-line parsing
and can later be called by a FastAPI layer or a batch runner.

| Part | Responsibility | Starting file |
|---|---|---|
| CLI | Parse commands, configure console logs, return exit codes | src/synthdfbench/cli.py |
| Configuration | Defaults, TOML, CLI precedence, path resolution | src/synthdfbench/config.py |
| Contracts | Typed config, artifacts, truth, mutations, manifest, scores | src/synthdfbench/models.py |
| Interfaces | Generator, Mutator, ImageBuilder, Evaluator | src/synthdfbench/plugins/base.py |
| Registry | Explicit plugin registration and option validation | src/synthdfbench/plugins/registry.py |
| Orchestration | Run stages, preserve evidence, record provenance | src/synthdfbench/pipeline.py |
| Experiments | Generate matching variants, verify and publish the set | src/synthdfbench/experiments.py |
| Experiment contracts | Plan, case links and generation manifest | src/synthdfbench/experiment_models.py |
| Case storage | Safe paths, hashes, ID reservation, staging, logging | src/synthdfbench/storage.py |
| Validation | Schemas, cross-document consistency, file integrity | src/synthdfbench/validation.py |
| Evaluation | Validate case, invoke evaluator, save a separate report | src/synthdfbench/evaluation.py |
| Tool runs | Save manual observations, output copies and verified links | src/synthdfbench/tool_runs.py |
| Tool run contracts | Tool metadata, outcomes, inputs and captured outputs | src/synthdfbench/tool_run_models.py |
| Combined reports | Verified run comparisons and Markdown/CSV/JSON snapshots | src/synthdfbench/reports.py |
| Report contracts | Groups, rows and source snapshots | src/synthdfbench/report_models.py |

### Repository layout

~~~text
synthdfbench/
  pyproject.toml
  constraints.txt
  README.md
  .gitignore
  .github/workflows/tests.yml
  docs/
    architecture.md
    plugin-guide.md
    first-sqlite-corruption.md
    readable-sqlite-corruption.md
    experiment-runner.md
    tool-run-recording.md
    combined-experiment-report.md
  examples/
    demo.toml
    sqlite-tail-truncate.toml
    sqlite-demo-title-bitflip.toml
    export_demo_results.py
    autopsy-file-type-settings.json
  schemas/
    config.schema.json
    manifest.schema.json
    ground_truth.schema.json
    mutation.schema.json
    evaluation.schema.json
    experiment.schema.json
    tool_run.schema.json
    experiment_report.schema.json
  src/synthdfbench/
    __init__.py
    __main__.py
    cli.py
    config.py
    errors.py
    ids.py
    models.py
    pipeline.py
    experiments.py
    experiment_models.py
    tool_runs.py
    tool_run_models.py
    reports.py
    report_models.py
    storage.py
    validation.py
    evaluation.py
    schema_export.py
    plugins/
      base.py
      registry.py
      builtin.py
      sqlite_tail_truncate.py
      sqlite_demo_title_bitflip.py
  tests/
    test_config_contracts.py
    test_pipeline.py
    test_evaluation_cli.py
    test_sqlite_tail_truncate.py
    test_sqlite_demo_title_bitflip.py
    test_experiments.py
    test_tool_runs.py
    test_reports.py
~~~

### Generated case

~~~text
cases/CASE-FIRST/
  manifest.json
  ground_truth.json
  mutation.json
  checksums.sha256
  run.log
  artifacts/
    clean/history.sqlite
    mutated/history.sqlite
  evidence/
    evidence.zip
  evaluations/                # created when evaluate runs
    demo-csv-<unique-id>.json
~~~

## CLI commands

~~~text
synthdfbench generate --config examples/demo.toml
synthdfbench generate --seed 42 --records 100 --output-dir cases
synthdfbench experiment --config examples/sqlite-demo-title-bitflip.toml --severities 0.1 0.2
synthdfbench validate-experiment experiments/EXP-BITFLIP-001
synthdfbench batch --config examples/sqlite-demo-title-bitflip.toml --seeds 11 22 --severities 0.1 0.4 --batch-id BATCH-DEMO
synthdfbench validate-batch batches/BATCH-DEMO
synthdfbench validate cases/CASE-FIRST
synthdfbench evaluate cases/CASE-FIRST --results demo-results.csv
synthdfbench extract-sqlite-urls path/to/history.sqlite --output-dir results/sqlite-extractions
synthdfbench record-run cases/CASE-FIRST --tool "Python demo SQLite reader" --input-kind artifact --status success --results demo-results.csv --evaluate
synthdfbench validate-run results/CASE-FIRST/runs/<run-ID>
synthdfbench report-experiment experiments/EXP-BITFLIP-001 --tool Autopsy
synthdfbench catalog-build experiments/EXP-BITFLIP-001 --results-root results --output-dir results/catalogs/CATALOG-DEMO
synthdfbench catalog-summary results/catalogs/CATALOG-DEMO
synthdfbench doctor
synthdfbench doctor --require-dbstat
synthdfbench reproduce cases/CASE-FIRST --output-dir cases
synthdfbench plugins
synthdfbench schemas --output schemas
synthdfbench --log-level DEBUG generate --config examples/demo.toml
~~~

Run **--help** on the root or a subcommand for all flags. Successful generate
and evaluate commands print one output path on stdout; logs go to stderr.
Exit codes: 0 success, 1 configuration/plugin/case failure, 2 command syntax error.

Config precedence is **defaults < TOML < explicit CLI overrides**.
Paths inside a TOML file are relative to that file; paths supplied on the CLI
are relative to the current directory. Unknown configuration fields and
plugin options are rejected. Switching a plugin by CLI clears the previous
plugin's options. The manifest records effective options, including defaults.

## What is implemented

- A seeded SQLite integration generator and independent RNG seeds per stage.
- A SQLite tail-truncation mutation with exact byte/page logging and a zero-severity control.
- A readable demo title bit-flip mutation with live-record targeting and post-mutation SQL checks.
- Explicit plugin interfaces and a registry with versioned identities.
- Optional deterministic `fat16-image` raw filesystem images containing only mutated files.
- `doctor` runtime/capability diagnostics and `reproduce` with hash/truth comparison before publication.
- Portable case IDs, exclusive reservations, isolated staging, and case publication.
- Pydantic validation and exported versioned JSON Schema contracts with report compatibility readers.
- Clean/mutated artifact separation, multi-file bundles, and SHA-256 inventories.
- Logging to stderr and per-case UTC logs.
- Matching experiment generation with verified control, clean bytes, semantic truth,
  per-case manifest hashes, experiment checksum and atomic publication.
- CSV evaluation with precision, recall, F1, and source export hashes.
- Manual tool-run recording with version/settings, separate outcomes and scores,
  captured exports/reports/attachments, case and experiment links, and validation.
- Combined experiment reports with all attempts, missing-case coverage, separate
  execution outcomes, compatible-control F1 comparisons and source snapshots.
- A local browser dashboard for discovering experiments, verifying evidence,
  inspecting recorded runs and reading saved reports using the same core logic.
- A GUI creation form with registered plugin options, automatic control,
  background generation, input validation and duplicate-submission protection.
- A GUI tool-run form with local file uploads, tool settings and outcomes,
  optional registered evaluation, background recording and retry protection.
- A GUI report form with recorded-tool selection, automatic report IDs,
  background generation, preserved snapshots and immediate report viewing.
- Regression tests using unittest and pytest; the dev extra includes pytest.
- CI on Windows/Linux and Python 3.11, 3.12, and 3.13.

## Current scope

The **sqlite-demo** schema is synthetic and is not a Chrome History schema.
The **noop** mutator only accepts severity 0.
The **sqlite-demo-title-bitflip** mutator changes a seeded fraction of demo title
values, rounded up, with one bit flipped per selected record. All rows remain
readable. This is a field-fidelity exercise using the demo schema, not a general
browser-artifact corruption or recovery algorithm.
The **sqlite-tail-truncate** mutator accepts severity 0 through 1, defined as the
fraction of pages after page 1 to remove, rounded up. It requires a closed,
standalone, initially valid SQLite database in rollback mode. WAL/journal
sidecars are rejected. It models page-aligned tail loss, not a record-loss percentage.
The **zip-bundle** builder produces a deterministic ZIP container; it is not
a raw disk image, filesystem image, or E01 implementation. The optional
**fat16-image** builder writes an MBR and bounded FAT16 filesystem; see
[image construction and limits](docs/fat16-image.md).
The **demo-csv** evaluator expects normalized CSV, not an Autopsy-native export.

Each experiment holds one generator, mutator, image builder and seed fixed
while varying severity. A [batch](docs/batch.md) groups experiments across seeds.
The [SQLite catalog](docs/catalog.md) indexes validated saved records for offline
queries. Cases, observations and reports retain their original file contracts.
The **reproduce** command verifies actual artifact/evidence hashes and semantic
truth before publishing a fresh case. **extract-sqlite-urls** performs an ordinary
active-table query, and Autopsy runs through its normal user interface.
`report-robustness` aggregates compatible experiments and keeps documented
execution failures separate from scores. Generic CSV mappings specify fields and
timestamp conventions for each tested export format.

Repeat runs with the same effective settings produce matching demo evidence
bytes in the same tested environment. Case IDs, timestamps, logs, and manifests
vary. Cross-version or cross-platform SQLite byte equality has not been established.
The case records Python, SQLite, Pydantic, platform, framework, and plugin versions.

## Handover and verification

1. Follow [Setup and handover](docs/setup-and-handover.md) on a clean checkout.
2. Run `doctor --require-dbstat` in the selected full-feature environment.
3. Run the framework and contributed tests; inspect any platform skips.
4. Run the [complete smoke workflow](docs/smoke-test.md) into a fresh output root.
5. Verify FAT16 packaging with an independent filesystem reader, then perform
   the separate human Autopsy experiment and preserve its genuine outputs.
6. Keep experiment/results backups separately; these folders are excluded from Git.

Read [architecture decisions](docs/architecture.md) for ownership, reproducibility,
failure behavior, and schema evolution. Runtime documentation:
[Python TOML loading](https://docs.python.org/3/library/tomllib.html) and
[Pydantic JSON Schema generation](https://docs.pydantic.dev/latest/concepts/json_schema/).

