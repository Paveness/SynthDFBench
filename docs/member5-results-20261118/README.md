# Actual Member 5 findings — 18 November 2026

The declared matrix is complete: **36 recorded outcomes**, comprising 28 successful/scored attempts and eight documented failures. Every one of the 18 cases has one actual Autopsy SQLite-viewer observation and one actual TSK/Python query observation. Both methods have 14 scores and four failures; no planned combination is missing.

Read the [outcome and limitations](../member5-outcomes.md), [generated final analysis](report.md), [comparisons](comparison.csv), [all attempts](attempts.csv), [coverage](coverage.csv), and [failure descriptions](failures.csv). Six PNG/SVG profiles are embedded in the generated report. [study.json](study.json) preserves all validated report snapshots and scoring conditions; [study-manifest.json](study-manifest.json) links the six complete experiment reports and robustness snapshot by their original machine-local paths/hashes.

Both methods agree for each paired case. Controls score 1. Truncated standalone databases fail at both nonzero severities, with no numeric score. Overwrite corrupted-case F1 values are 1.00/0.99 for seed 12345 and 0.99/0.98 for seed 67890. All WAL cases score 1 against their retained-commit-prefix expectations; removed transactions are outside that task. The study covers active-row extraction/field fidelity, two seeds and shared filesystem lineage, without claiming general recovery performance or a tool ranking.

The scored exports in this matrix are raw, without derivative normalization. Source image hashes, native GUI observations/source traces/screenshots and companion execution logs remain in the full saved data. Standalone control seed data are reused across truncation and overwrite, so control positions are not independent datasets. There were no repeated executions of the same case in this matrix.

## Raw evidence and handover

[source-manifest.json](source-manifest.json) identifies the originating machine's full `experiments/`, `results/`, populated native Autopsy case and clean-install handover. Absolute paths in JSON are provenance, not portable GitHub download links. Raw images, source aliases/exports, native case and verification details are excluded from this compact Git snapshot. Obtain the separate `SynthDFBench-Member5-Delivery-20261118` archive from the project owner and verify its external manifest/checksums. Restoring on another machine can require relinking the preserved images in Autopsy.

The release clean-install check is in `results/member5-study-20261118/handover-release/` in the full delivery. It is a same-host non-editable wheel installation, not human teammate or cross-host verification. Earlier handover references inside the original generated study manifest remain historical provenance; the source manifest points to the latest release check.

## Checksums

`checksums.sha256` covers every other file in this tracked snapshot. `analysis-checksums.sha256` is the original analysis inventory, retained unchanged; it covers the copied analysis payloads. Local `.gitattributes` preserve the exact copied bytes across Git checkouts, including CSV line endings. The snapshot contains generated comparison tables, never substituted forensic-tool outputs.
