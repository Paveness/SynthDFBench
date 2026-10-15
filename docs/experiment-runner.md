# Matching control and corrupted experiments

An experiment is a group of related cases. Each case starts with the same clean
evidence; the mutation severity is the variable you change. This lets you compare
the effects of damage without accidentally comparing different starting data.

This runner automates evidence preparation. Running Autopsy, exporting its real
results and evaluating those results are still separate steps.

## 1. Choose the recipe and the variable

Open Windows Command Prompt in your project folder with your virtual environment
activated. The existing **examples/sqlite-demo-title-bitflip.toml** recipe uses:

| Setting | Value | Purpose |
|---|---|---|
| Generator | sqlite-demo | Create the same custom SQLite visits schema |
| Records | 200 | Hold the dataset size constant |
| Seed | 12345 | Repeat the generated content and mutation selection |
| Mutator | sqlite-demo-title-bitflip | Change selected title bytes while keeping rows readable |
| Builder | zip-bundle | Package the test files; this is a ZIP, not a disk image |

The experiment command takes its severity levels from **--severities**, replacing
the single-case **run.severity** in the recipe. It adds severity **0** automatically.
Pass unique positive values up to **1**; zero, duplicates, NaN and infinity are
rejected. Levels are sorted before case IDs are assigned.

For this particular plugin, severity means the fraction of titles changed,
rounded up. Other plugins define severity differently. For example, tail truncation
uses a fraction of eligible pages, not a fraction of records.

## 2. Generate the experiment

~~~cmd
python -m synthdfbench experiment --config examples/sqlite-demo-title-bitflip.toml --severities 0.1 0.2 0.4 --experiment-id EXP-BITFLIP-001
~~~

The command creates:

| Case ID | Role | Severity | Expected changed titles |
|---|---|---:|---:|
| CASE-BITFLIP-001-CONTROL | Unchanged control | 0 | 0 |
| CASE-BITFLIP-001-M001 | Corrupted variant | 0.1 | 20 |
| CASE-BITFLIP-001-M002 | Corrupted variant | 0.2 | 40 |
| CASE-BITFLIP-001-M003 | Corrupted variant | 0.4 | 80 |

**M001** means the first positive severity in sorted order. It is an identifier,
not a percentage; always use **experiment.json** to look up the actual severity.

The control uses the same mutator at severity zero, keeping every other setting
constant. The runner requires the control's evidence to match the clean bytes
and requires an empty change log. A positive severity must actually change the
evidence. A plugin that violates these conditions makes generation fail.

If **EXP-BITFLIP-001** already exists, it is preserved. Inspect the existing set,
use a fresh ID such as **EXP-BITFLIP-002**, or omit **--experiment-id** to get an
automatically generated ID. IDs start with **EXP-**, followed by 1-40 uppercase
letters, digits, underscores or hyphens; the first character after EXP- must be
a letter or digit.

To override the recipe's seed and record count:

~~~cmd
python -m synthdfbench experiment --config examples/sqlite-demo-title-bitflip.toml --seed 42 --records 500 --severities 0.1 0.2 --experiment-id EXP-BITFLIP-002
~~~

The default output is **experiments/** relative to your current directory.
Use **--output-dir** to choose another experiment directory. The recipe's
**output_dir** continues to apply to single-case generation; it does not redirect
the experiment output. Existing **cases/** are not modified.

## 3. Understand what makes the cases match

The runner calls the existing **generate_case** pipeline once per case using
the same seed, generator, mutator, builder and options. The severity changes.
The source database is regenerated for each case, then verified; it is not simply
assumed to match because the seed is the same.

Before publication, the runner checks:

1. Every case passes the existing package, schema and SHA-256 checks.
2. All clean artifact files have identical paths and hashes across the set.
3. All original ground-truth contents match. Case IDs are excluded from this
   comparison and records are sorted by ID; the records themselves are preserved.
4. Plugin names, versions, options and seeds agree across the cases.
5. The control is unchanged, and positive-severity variants change evidence.

Ground-truth JSON file hashes normally differ because each file contains its own
case ID. **ground_truth_content_sha256** is a separate canonical content digest
that permits an honest comparison without discarding those unique case IDs.

These checks catch a future generator that uses the clock, the case ID or an
unseeded random source. If it produces different data, the experiment fails.
Matching evidence has been tested in the same environment; this is not a promise
of identical SQLite bytes across Python, SQLite or operating-system versions.

## 4. Inspect the experiment record

~~~text
experiments/
  EXP-BITFLIP-001/
    experiment.json
    experiment.sha256
    run.log
    cases/
      CASE-BITFLIP-001-CONTROL/
      CASE-BITFLIP-001-M001/
      CASE-BITFLIP-001-M002/
      CASE-BITFLIP-001-M003/
~~~

Each case contains its own clean and mutated artifacts, evidence ZIP, ground
truth, mutation log, manifest, checksums and run log, just like earlier cases.

~~~cmd
type experiments\EXP-BITFLIP-001\experiment.json
~~~

| Field | Meaning |
|---|---|
| experiment_id | Identifies this complete experiment set |
| status: generated | Preparation completed; no forensic-tool result is implied |
| baseline_config | Effective settings including defaults; severity zero is the reference |
| clean_sha256 | Expected clean evidence hashes shared by every case |
| ground_truth_content_sha256 | Expected original truth content shared by every case |
| cases[].severity | Mutation level for this particular case |
| cases[].case_path | Case location relative to the experiment folder |
| cases[].artifact_path | Mutated primary artifact location, for direct file testing |
| cases[].evidence_path | Packaged evidence location; currently a ZIP |
| cases[].manifest_sha256 | Links the experiment to the exact case manifest |
| cases[].tool_status: not_run | No external tool was run by this generation operation |

This is an immutable generation record. **not_run** describes the generation
operation, not a live tracker that changes when you later test a case manually.
Keep later tool observations and evaluation reports separately; do not edit the
experiment record to insert scores or statuses.

The experiment checksum links to experiment.json, which links to each case
manifest, which links to its payload hashes. This detects inconsistency and
accidental modification; hashes are not digital signatures proving authorship.

## 5. Validate the complete set

~~~cmd
python -m synthdfbench validate-experiment experiments\EXP-BITFLIP-001
~~~

This rechecks the linked cases, their actual contents and the matching baseline.
It is useful before testing or after copying an experiment folder. All stored
paths are relative, so the complete folder can be moved without rewriting them.

Validation checks packaging and the comparison setup. It does not require a
deliberately corrupted SQLite database to remain readable. A tail-truncated
experiment may pass package validation while Autopsy fails to open its tables.

## 6. Use the cases in Autopsy

Start with the control and the 20% variant to repeat the workflow you already
know. Add the **artifact_path** from each entry as Logical Files in separate
Autopsy cases. Do not add the entire experiment directory: it contains the clean
reference database and ground truth as well as the test inputs.

Control input, relative to the project folder:

~~~text
experiments\EXP-BITFLIP-001\cases\CASE-BITFLIP-001-CONTROL\artifacts\mutated\history.sqlite
~~~

20% input:

~~~text
experiments\EXP-BITFLIP-001\cases\CASE-BITFLIP-001-M002\artifacts\mutated\history.sqlite
~~~

Use the same tool version and settings for both. Export the visits tables from
Autopsy and use names containing the case ID. For example, after saving the real
exports in your project directory:

~~~cmd
python -m synthdfbench evaluate experiments\EXP-BITFLIP-001\cases\CASE-BITFLIP-001-CONTROL --results autopsy-CASE-BITFLIP-001-CONTROL.csv
python -m synthdfbench evaluate experiments\EXP-BITFLIP-001\cases\CASE-BITFLIP-001-M002 --results autopsy-CASE-BITFLIP-001-M002.csv
~~~

Each command writes a separate report under that case's **evaluations/** folder.
Then test M001 and M003 if you want the remaining levels. These are new tool runs;
do not relabel the old Autopsy exports as outputs from these cases.

For faithful exports of the title-bit-flip cases, the existing original-truth
evaluator should return F1 values of 1.0, 0.9, 0.8 and 0.6. Those differences
describe the deliberately altered fields, not mistakes by Autopsy. The runner
does not create fake tool outputs, predict recovery success or score failed
exports. If no usable export exists, record the failure separately with scores
unavailable. Automatic tool-run recording and combined reporting are future work.

## How the code works

| Code | Responsibility and purpose |
|---|---|
| cli.py: experiment command | Reads your recipe and severity list; delegates to the service |
| experiment_models.py | Rejects invalid plans and defines the experiment JSON contract |
| experiments.py: generate_experiment | Builds the control and variants using the existing pipeline |
| experiments.py: _check_matching | Verifies source bytes, truth and settings actually match |
| experiments.py: _check_variant | Ensures control evidence is unchanged and variants are changed |
| experiments.py: validate_experiment | Rechecks the saved experiment and all its linked cases |
| storage.py: staged_directory | Reserves an ID and publishes only a fully prepared folder |
| tests/test_experiments.py | Exercises correct generation, misbehaving plugins, tampering and CLI use |

Generation happens in a newly created temporary folder inside the chosen output
directory. If a later case fails, that temporary experiment is cleaned up and no
finished experiment is published. Existing experiments are never overwritten.
Failure messages go to the console; logs inside failed temporary experiments are
not retained. Successful experiments retain the experiment log and case logs.

~~~cmd
python -m unittest tests.test_experiments -v
python -m unittest discover -s tests -v
~~~

The runner handles one seed and one plugin combination per invocation. That is
enough to establish a fair severity comparison before adding larger experiment
matrices, tool automation or a web interface.
