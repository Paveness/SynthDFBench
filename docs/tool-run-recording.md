# Tool run recording: what we are building and why

A tool run record is a saved account of **one attempt to examine one generated
case with one forensic tool**. It answers: which evidence, which tool version,
which settings, what happened, and which export and score belong to that attempt?

The experiment runner creates the test inputs. The evaluator calculates scores.
The new recorder connects those inputs and scores to your observed tool attempt.

```text
experiment runner -> control and corrupted cases
                                  |
                          you test in Autopsy
                                  |
                         exported CSV / error
                                  |
                             record-run
                                  |
                 run.json + captured output files
                                  |
                            validate-run
```

This first version records manual tests. It does not launch Autopsy, observe
its interface, or prove which database an external tool actually opened. You
provide that attribution. Hashes check that the recorded files still match.

## Step 1: define what one attempt contains

**Purpose:** make every result understandable later and comparable with another
attempt. `tool_run_models.py` defines the validated `ToolRun` contract.

| Information | Why it is saved |
|---|---|
| Run ID | Distinguishes repeated attempts, even on the same case |
| Case and experiment IDs, manifest hashes | Identifies the generated test |
| Input bundle, paths, byte counts and SHA-256 hashes | Identifies the database/container and any associated files |
| Tool name, version and settings | Explains the conditions used for this attempt |
| Status, notes and error/limitation | Records what you observed |
| Export and evaluation copies with hashes | Keeps the evidence behind the score together |
| Optional screenshots or logs | Preserves supporting observations |
| `performed_at` | Actual test time, only if you know it |
| `recorded_at` | Time the framework saved the record |

Unknown version, settings or test time stay `null`. We do not substitute the
evaluation timestamp for the time Autopsy ran. Settings `{}` means a known empty
settings object; `null` means settings were not recorded.

The status describes the attempt, independently of the score:

| Status | When to use it | Requirements |
|---|---|---|
| `success` | The intended examination/export completed and produced a usable file | Export required; evaluation optional |
| `partial` | A usable export exists but the attempt was interrupted or limited | Export and explanation required; evaluation optional |
| `failed` | No usable export was obtained | Error description required; no score |

A low F1 alone does not mean `partial` or `failed`. A successful export can have
F1 0.8. A genuine, valid header-only export can score zero. An export failure
without usable output has **no metrics**, rather than an invented zero score.

## Step 2: connect the observation to the correct evidence

**Purpose:** prevent accidentally pairing M001's CSV with M002's case or score.

`record_tool_run()` first validates the selected case. For cases in the normal
experiment folder, it also validates the experiment and checks membership.
It captures the selected input bundle's hashes. `--input-kind artifact`, the
default, selects `artifacts/mutated/`; this also holds the unchanged control.

Use `--input-kind evidence` only if the packaged evidence was the actual input.
The current builder creates a ZIP, not a disk image. This option records input
selection; it does not add support for a new input format in Autopsy.

For the fixed SQLite extraction export only, an operator can add
`--normalize-export autopsy-sqlite-title-quotes-v1`. The selected
`--results` file remains the archived raw tool output. The recorder creates a
separately hashed derivative, records every inserted quote, and evaluates that
derived file. Validation replays the transformation from the raw bytes. This
option rejects ambiguous input and never consults ground truth to repair values.

If you supply an existing evaluation, the recorder checks its case ID,
ground-truth hash, export filename and export hash. A mismatch stops recording.
Do not rename the CSV after evaluating it: the evaluator records its basename.
Moving it to another folder is fine.

## Step 3: preserve the output in one run folder

**Purpose:** keep a run understandable even if the original export is later moved.

For your experiment, the recorder automatically creates folders like:

```text
results/EXP-BITFLIP-001/
  autopsy/
    csv/CONTROL.csv                  <- your original export
    json/CONTROL.json                <- your original evaluation
  runs/
    RUN-AUTOPSY-CONTROL-001/
      run.json                       <- tool, settings, outcome and file links
      run.sha256                     <- checksum of run.json
      exports/CONTROL.csv            <- preserved export copy
      derived/CONTROL.normalized.csv <- explicit derivative, when selected
      evaluation.json                <- preserved evaluation copy
      attachments/                   <- only if attachments were supplied
```

These copies are intentional. Originals remain in place. Files are copied into
a temporary folder, checked, then published together. A copy or evaluation failure
does not publish an incomplete run. Reusing an existing run ID is rejected.
The recorder does not make files read-only at the operating-system level;
`validate-run` detects changes against the saved hashes. Checksums are integrity
checks, not digital signatures or proof against coordinated alteration.

Generated case and experiment documents are preserved. The `tool_status: not_run`
field in `experiment.json` describes the generation-time snapshot. Later attempts
live in these separate run records; editing the old manifest would break its hash.

## Step 4: use the CLI after an actual tool test

**Purpose:** turn your observation into a repeatable framework operation.

Run commands from the project root in Windows Command Prompt with your virtual
environment activated. The `^` character continues a command on the next line;
do not add spaces after it. These continuation lines are for Command Prompt.

The example settings file contains the module you confirmed using:

```json
{"ingest_modules": ["File Type Identification"]}
```

To record an existing successful export and its existing evaluation:

```cmd
python -m synthdfbench record-run experiments\EXP-BITFLIP-001\cases\CASE-BITFLIP-001-CONTROL ^
  --tool Autopsy --tool-version 4.23.1 ^
  --settings-file examples\autopsy-file-type-settings.json ^
  --status success ^
  --results results\EXP-BITFLIP-001\autopsy\csv\CONTROL.csv ^
  --evaluation results\EXP-BITFLIP-001\autopsy\json\CONTROL.json ^
  --run-id RUN-AUTOPSY-CONTROL-001 ^
  --notes "Retrospective record of the completed test; exact execution time was not recorded."
```

This ID is reserved for the existing control attempt. If it has already been
recorded, validate it below instead of creating a duplicate record. For a genuinely
new attempt, save a new export and use a new ID, or omit `--run-id` for an automatic
one. Do not register the same old export as if another tool test had occurred.

For M001, M002 and M003, use the matching case suffix, matching CSV/JSON and
matching run ID. The recorder cannot detect a mislabeled export if you assign
the wrong source case and then score it against that same wrong case, so always
check the selected data source in Autopsy when naming your export.

For future tests that do not yet have an evaluation JSON, replace
`--evaluation <path>` with `--evaluate`. This scores the captured export and saves
`evaluation.json` in the run folder. It uses `demo-csv` by default, which expects
the normalized demo columns. Use only one of `--evaluation` and `--evaluate`.

If an attempt actually fails, use `--status failed --error "what you observed"`
and omit `--results`, `--evaluation` and `--evaluate`. If a usable but incomplete
export exists, use `--status partial`, supply that export and explain the limitation.
Keep screenshots, exception text or diagnostic files with repeated
`--attachment <path>` options. An error text file can be an attachment; an error
message is not a substitute CSV export.

Optional `--performed-at "2026-10-15T14:30:00+08:00"` records a known actual test
time (example only). Omit it when unknown. Run IDs are uppercase `RUN-` followed
by 1-40 letters, digits, underscores or hyphens, starting with a letter or digit.

## Step 5: validate the saved record

**Purpose:** check that the record, export, report and original case still agree.

```cmd
python -m synthdfbench validate-run results\EXP-BITFLIP-001\runs\RUN-AUTOPSY-CONTROL-001
```

Repeat with `RUN-AUTOPSY-M001-001`, `RUN-AUTOPSY-M002-001` and
`RUN-AUTOPSY-M003-001`. `validate-run` checks the saved copies; it does not need
the original CSV/JSON to remain at their old locations. It does need the generated
case and associated experiment. If you move the project, supply `--case-dir`
with the new case path; normal experiment membership is detected there.
`--experiment-dir` allows an explicit experiment location when needed.

`validate-experiment` checks generated inputs. `validate-run` additionally checks
one recorded tool attempt. Neither command opens Autopsy or proves the scientific
validity of an experiment.

## Step 6: verify the implementation

**Purpose:** keep recording changes from breaking generation or scoring.

```cmd
python -m unittest discover -s tests -v
```

The 20 new tests cover success/partial/failure, unknown metadata, timestamp
validation, archive preservation, incorrect report associations, changed files,
duplicate IDs, failed copies, experiment linkage, relocation and CLI usage.
Test fixtures create their own CSVs; those are software tests, not Autopsy results.

| File | Role |
|---|---|
| `src/synthdfbench/tool_run_models.py` | Defines valid tool observations and run records |
| `src/synthdfbench/tool_runs.py` | Checks associations, archives files and validates runs |
| `src/synthdfbench/cli.py` | Exposes `record-run` and `validate-run` |
| `schemas/tool_run.schema.json` | Published machine-readable contract |
| `examples/autopsy-file-type-settings.json` | Your confirmed ingest module setting |
| `tests/test_tool_runs.py` | Regression tests for this feature |

Your current bitflip results remain a field-fidelity exercise: F1 falls as the
generator's original titles are deliberately changed. All 200 records remain
readable. Recording these runs documents the experiment; it does not establish
that Autopsy lost records or should reconstruct the original title bytes.

Use the [combined experiment report](combined-experiment-report.md) to read these
run records together, distinguish execution failures from scored exports, and
compare settings across cases. More realistic artifact profiles remain a separate
step in developing the benchmark.
