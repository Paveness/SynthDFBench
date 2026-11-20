# SynthDFBench project guide

Start with the [user manual](user-manual.md) and [installable wheel](../release/README.md).
The [evaluation overview](member5-outcomes.md) describes the tested workflows, their
results and the limits of the claims. The [full analysis](member5-results-20261118/report.md)
contains comparison tables, all recorded failure descriptions and severity figures.

| Proposal commitment | Where to inspect or reproduce it |
| --- | --- |
| Seeded SQLite generation and independent ground truth | [Architecture](architecture.md), [Chrome history](chrome-extraction-test.md), [visits](chrome-visits-overwrite-test.md), and [downloads and SMS](member2-generators.md) |
| Page overwrite, database truncation, WAL tail loss and inconsistent WAL fixtures | [Standalone mutation checks](member3-final-acceptance.md), [WAL physical checks](wal-integration.md), and [retained-commit scoring](sqlite-wal.md) |
| Evidence packaging, preserved originals and reproducibility | [FAT16 builder and Sleuth Kit verification](fat16-image.md) and [setup and replay](setup-and-handover.md) |
| Matched controls and parameter sweeps | [Experiment workflow](gui-experiment-creation.md) and [multi-seed batches](batch.md) |
| Experiment records and integrity | [SQLite catalog](catalog.md), [case and observation contracts](architecture.md), and [attribution corrections](run-attribution-corrections.md) |
| Import, exact matching and TP, FP, FN, precision, recall and F1 | [Recording and evaluation guide](member5-evaluation.md) and [native Autopsy import](member5-autopsy-recording.md) |
| Actual external examinations and robustness profiles | [Study protocol](member5-study-protocol.md), [coverage](member5-results-20261118/coverage.csv), [attempts](member5-results-20261118/attempts.csv), and [analysis](member5-results-20261118/report.md) |
| Development and deployment interfaces | [CLI and local dashboard](user-manual.md) and [automated tests](../.github/workflows/tests.yml) |

The proposal specified SQLite as the primary artifact family. The downloads and
Android SMS profiles extend that family. Optional REST and container deployment
remain future work. The additional physical WAL scenarios have their own
acceptance checks. The external comparison covers the three tested mutation
families and uses a retained-commit scoring task for WAL tail loss.

The study archive contains the saved images, actual exports, observation records
and populated Autopsy case. See [study restoration](user-manual.md#restore-the-completed-study).
