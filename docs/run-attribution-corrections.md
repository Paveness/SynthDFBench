# Correct a recorded input attribution

An attribution correction documents that a saved tool attempt used a different
input class than its original recording says. For example, an examiner may have
examined the saved FAT16 image but selected `artifact` when recording that same
attempt. A new tool execution is a separate run, rather than a correction.

From the repository directory, after checking the actual tool source:

```powershell
.venv\Scripts\python.exe -m synthdfbench correct-run-input results\EXP-EXAMPLE\runs\RUN-EXAMPLE --input-kind evidence --operator "Examiner name" --reason "The form selected artifact for the same image examination" --basis "The attached source report identifies the examined image and digest" --observed-input-sha256 <observed-64-character-lowercase-source-hash> --support-file external-observations\data-source-report.txt --same-attempt
.venv\Scripts\python.exe -m synthdfbench inspect-corrections results\EXP-EXAMPLE\runs\RUN-EXAMPLE
```

Replace the example source hash and paths with observed values. The first command
prints the newly saved correction directory. The second validates its entire
chain and prints JSON containing the original recording, effective projection
and supporting provenance. `validate-run` continues to inspect the immutable
original. Add `--previous-correction-id CORR-...` to explicitly correct the current
final attribution again. Relocated cases accept `--case-dir` and
`--experiment-dir` on both commands.

The correction service requires the examiner to provide:

- The original saved run.
- A reason, operator name and observation basis connecting the actual source to
  that same attempt.
- The explicitly observed source SHA-256. It must match the corrected input's
  primary artifact or evidence image in the verified case.
- At least one supporting file, such as the tool's data-source report or an
  examiner's contemporaneous source log.
- `same_attempt=True` as an explicit statement that no new execution occurred.

A field value or matching case hash cannot establish what an external tool
examined. The operator must check the supporting material before recording a
correction. The service verifies that supplied bytes, hashes and case links agree;
it cannot authenticate screenshots, corroborate the examiner or prove tool
execution. Do not create corrections from an assumption about `input_kind`.

Python API example after checking the actual tool source:

```python
from pathlib import Path
from synthdfbench.corrections import correct_run_attribution, resolve_run_attribution

saved = correct_run_attribution(
    Path("results/EXP-EXAMPLE/runs/RUN-EXAMPLE"),
    input_kind="evidence",
    reason="The original form selected artifact while this attempt examined the FAT16 image.",
    operator="Examiner name",
    basis="The attached data-source report identifies the examined image and source digest.",
    observed_input_sha256="<64 lowercase hex characters observed for that actual source>",
    supporting_files=[Path("external-observations/data-source-report.txt")],
    same_attempt=True,
)
resolved = resolve_run_attribution(Path("results/EXP-EXAMPLE/runs/RUN-EXAMPLE"))
print(saved, resolved.effective.input_kind)
```

Original `run.json`, exports, derived values, evaluations and metrics remain
unchanged. The correction is published separately under
`runs/.corrections/<original-run-ID>/CORR-*/`, with its own document, copied
supporting files and SHA-256 inventory. Its original-run hash and predecessor
hash preserve the linkage. Checksums establish integrity relative to the saved
inventory; they are not digital signatures.

The effective projection keeps the original run ID, status, time, tool, results
and scores, changing only `input_kind`, `input_bundle` and `input_files`.
Analysis consumers must count that projection once and retain the original
record plus correction chain in their provenance. The hidden correction folders
are not additional observed attempts.

To correct an already corrected attribution, supply the current final
`previous_correction_id` explicitly. The service links its hash and preserves
the earlier correction. It refuses silent replacement, no-op changes, missing
support, an observed source hash that disagrees with the input, disconnected
predecessors and forked chains. It chooses no result by timestamp. A failed
validation blocks correction-aware analysis rather than silently using a
preferred version.

Saved reports created before a correction remain immutable snapshots. Generate
a new correction-aware report to use the effective attribution. A direct call
to `validate_tool_run` deliberately returns the original saved recording;
`resolve_run_attribution` additionally verifies and resolves its corrections.

Experiment and robustness reports now default to schema version 1.3, carrying
correction snapshots beside the effective attempt. Older uncorrected 1.0–1.2
reports remain readable; corrections require version 1.3. The standalone
correction document uses version 1.0 and is described in
`schemas/run_attribution_correction.schema.json`. Generate a new report after
appending a correction: the dashboard labels the earlier saved report as a
snapshot even though the original `run.json` hash has not changed.
