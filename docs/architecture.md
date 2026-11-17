# Architecture and integration decisions

## Boundaries and team ownership

Member 1 owns the application boundary, data contracts, orchestrator, registry,
case IDs, validation, and integration tests. Member 4 co-designs the storage and
reproducibility contracts with Member 1 and implements real image construction.
There should be one case-ID allocator and one manifest writer: the core.

| Owner | Input contract | Output contract |
|---|---|---|
| Member 2: Generator | PluginContext + validated options | GenerationResult: ArtifactSet + GroundTruth |
| Member 3: Mutator | Clean ArtifactSet + source directory + severity + options | MutationResult: new ArtifactSet + list of MutationChange |
| Member 4: ImageBuilder | Mutated ArtifactSet + source directory + options | ArtifactSet describing the image/container files |
| Member 5: Evaluator | GroundTruth + exported results + options | EvaluationResult: Metrics + explicit matching policy |

The generator writes into its clean directory. The mutator reads that directory
and writes a separate output directory. The builder receives only the mutated
bundle and writes into the evidence directory. The core computes hashes itself
and verifies that subsequent stages did not change their inputs.

An ArtifactSet describes a primary file and every supporting file. A future
SQLite plugin must include relevant WAL/SHM sidecars instead of assuming one
database file is the entire artifact. The sidecar test only checks file transport;
its fixture is not a valid WAL.

The framework does not impose a universal interpretation of severity. Each
mutator must document its denominator and rounding rule, record actual changes,
and explain the research basis for its corruption scenario. The no-op plugin
rejects nonzero severity to avoid silently mislabeling an experiment.

## Contract design

The Python models are the source of truth. Core case and evaluation documents
use version 1.0 except the bounded WAL case manifest and evaluation, which use 1.1 and retain 1.0 readers. Experiment and robustness report contracts currently emit 1.2
and accept their documented legacy versions. Unknown fields are rejected. The **schemas** command exports
JSON Schema Draft 2020-12 files for team members using other languages or tools.
Update those files alongside model changes; a test catches schema drift.

| Document | Meaning |
|---|---|
| manifest.json | Completed run, effective recipe, plugin versions, environment, stage seeds, artifact inventory and hashes |
| ground_truth.json | Evidence originally generated, before mutation; independent of any tool's output |
| expected_results.json | WAL task 1.0: typed fixture baseline and transaction ledger, hashes, and independently replayed committed-prefix answers; outside submitted evidence |
| mutation.json | Operator, parameters, severity, derived seed, before/after hashes, structural or byte-range changes |
| evaluation report | Case ID, evaluator identity, matching policy, source hashes, confusion counts and metrics |

Byte offsets in MutationChange are **zero-based within the named artifact file**,
not disk-image offsets. Length is a byte count. Both are optional for structural
changes, but they must occur together. Details holds operator-specific
descriptions, such as page numbers, original values, or selected records.
The core validates references and hashes; it cannot prove that a plugin's
description exhaustively represents every physical modification.

Ground truth describes pre-mutation evidence. It does not assert that every
record remains physically recoverable after mutation. Future experiments may
need separately justified recoverability labels and task-specific scoring.

JSON Schema handles structural checks. Python validators additionally enforce
portable paths, unique record IDs, bundle membership, paired byte ranges,
metric consistency, and cross-document integrity. An external JSON Schema
validator alone does not perform all these semantic checks.

Breaking contract changes require a new schema version and an explicit migration
or compatibility reader. Changing fields while retaining 1.0 should be limited
to the initial team review before datasets depend on the contract.

## Reproducibility

The user supplies one 63-bit nonnegative root seed. Each stage receives a derived
seed from the first eight bytes of:

~~~text
SHA256("synthdfbench:v1:<root-seed>:<stage-name>"), masked to 63 bits
~~~

The stages are generator, mutator, image_builder, and evaluator. Plugins use a
local Random instance from ctx.rng(), retain it for the call, and avoid global
RNG state, wall-clock timestamps, unordered iteration, or case IDs in artifact bytes.
The demo generator uses a fixed epoch; the ZIP builder fixes entry metadata.

A case ID identifies a run, not a content hash. Repeating a recipe creates a
new ID by default. Manifest timestamps, IDs, and logs are intentionally excluded
from claims about deterministic evidence bytes. The **reproduce** command calls
**reproduce_case** to replay manifest.config with matching registered plugin
identities. It publishes a new case only after clean, mutated and evidence bundle
hashes and semantic truth agree. IDs, timestamps and logs may differ. A runtime
that produces different evidence bytes fails verification; byte equality across
runtimes is not promised.

The manifest records effective plugin defaults and runtime versions. The supplied
constraints file records the Python package versions used locally; it does not
lock the interpreter, operating system, SQLite build, or plugin source revision.
Before published experiments, pin those as well and record a Git commit.
Do not claim cross-platform reproducibility until it is tested.

## Files, failure, and integrity

Each output root has a .locks directory. A run exclusively reserves its case ID,
then builds under a fresh temporary directory within that root. It validates the
case and closes logging handles before renaming the case into its final location.
The rename stays on the same filesystem.

Handled plugin failures clean up their staging directory and reservation.
The CLI reports the failed stage; DEBUG includes the traceback. Existing cases
are never replaced. A process kill or machine crash may leave staging and a stale
reservation. Before manually removing either, check that no process owns the run.
This MVP does not promise crash durability or network-filesystem lock semantics.

The manifest hashes all declared artifact and truth/mutation payloads.
checksums.sha256 also covers manifest.json. Logs and later evaluation reports
are outside the generation inventory. Validation ignores unrelated extra files.
SHA-256 detects changes against the stored inventory; it is not an authenticated
signature if someone can replace both the case and its checksum documents.

Plugin files must be declared using portable relative paths. Paths escaping a
stage and symbolic links are rejected. Plugins are trusted in-process Python code;
these checks detect common integration errors and are not an execution sandbox.

## Evaluation semantics

The demo CSV needs record_id plus the scalar field names present in ground truth.
For the default profile: url, title, visit_count, and visited_at.
Header order is irrelevant. A UTF-8 BOM is accepted; extra columns are ignored.
Duplicate/empty IDs, duplicate/missing headers, and malformed rows are rejected.

A record is a true positive only if its ID and all expected fields match exactly
after converting expected scalars to strings. Booleans use lowercase true/false;
null becomes an empty field. Nested fields need another evaluator.
A known ID with incorrect fields contributes one false positive and one false
negative. Unknown IDs contribute false positives; absent expected records
contribute false negatives. Zero denominators produce 0.

This deliberately simple matching policy must be replaced or extended for
tool-specific timestamps, partial recovery, carving, duplicate records, and
records without stable identifiers. Never create expected evidence from the
tool output being scored.

## Optional layers later

Keep FastAPI outside the core. A future POST /cases endpoint should validate
Settings, call the same application service through a suitable job runner,
and return a job/case ID. File access control, authentication, cancellation,
concurrency limits, and worker isolation become relevant at that boundary.
The CLI-first MVP needs none of those services to run.

The registry is explicit and local. Config values select already registered
plugins and never become import paths. If the team later ships plugins as
separate distributions, add opt-in discovery via
[Python package entry points](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/).


## Registered filesystem-image packaging

`fat16-image` is an optional implementation of the existing ImageBuilder contract.
It receives only the mutated bundle and writes one raw MBR/FAT16 image; the core
still owns IDs, manifests, hashes and publication. `zip-bundle` remains the default.
The image is allocated-file packaging, not a full OS image, acquisition or recovery
method. See [FAT16 images](fat16-image.md) for its size/name limits and independent
filesystem verification. The standalone Member 4 repository format is not imported
as a second core case repository.
