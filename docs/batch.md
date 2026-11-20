# Generate matching experiments across seeds

Use the same validated recipe as single-experiment generation:

```powershell
.venv\Scripts\python.exe -m synthdfbench batch --config examples/sqlite-demo-title-bitflip.toml --seeds 11 22 --severities 0.1 0.4 --batch-id BATCH-DEMO
.venv\Scripts\python.exe -m synthdfbench validate-batch batches/BATCH-DEMO
.venv\Scripts\python.exe -m synthdfbench dashboard --experiments-dir batches/BATCH-DEMO
```

Each seed produces an independent experiment containing its unchanged control
and selected damaged variants. `batch.json` links the effective recipe, seeds,
relative experiment paths and manifest hashes. Publication is atomic: a failed
child publishes no batch. Existing IDs are protected. At most 100 distinct seeds
are accepted; seeds change generated inputs, rather than representing repeated
tool runs. The framework verifies matching starting evidence within each seed.

For clean extraction experiments use `--clean-only` with a `noop` recipe instead
of `--severities`. Generation invokes no external tools and creates no scores.

Each child has its own experiment ID, so recorded attempts continue to live under
`results/<child-experiment-ID>/runs/`. Pass the printed child experiment paths to
`report-robustness` or the [study analyzer](member5-analysis.md) after recording
actual observations. The dashboard requires the batch folder as its experiments
parent because child experiments are nested there.

Both batch generation and its library API reuse `generate_experiment`; plugin
compatibility, unchanged controls, clean/truth equality, hashing and source
preservation follow the existing [experiment contract](experiment-runner.md).
