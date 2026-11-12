# Adding your teammate's component

Start with the abstract classes in **src/synthdfbench/plugins/base.py** and the
small working implementations in **builtin.py**. Each plugin declares a stable
name, version, and options_model. The core validates those options before running.

## Implement and register a plugin

This complete example adds another baseline mutator. It demonstrates copying
every artifact file to the output directory while returning an unchanged-file log.
Replace the copying step with the actual research operator when ready.

~~~python
from pathlib import Path
import shutil

from pydantic import BaseModel
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import ArtifactSet
from synthdfbench.plugins.base import MutationResult, Mutator, PluginContext
from synthdfbench.storage import safe_file


class TeamBaseline(Mutator):
    name = "team-baseline"
    version = "1.0.0"

    def mutate(
        self,
        ctx: PluginContext,
        source: ArtifactSet,
        source_dir: Path,
        severity: float,
        options: BaseModel,
    ) -> MutationResult:
        if severity != 0:
            raise SynthDFBenchError("team-baseline requires severity 0")
        for name in source.files:
            target = ctx.work_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_file(source_dir, name), target)
        return MutationResult(
            artifacts=source,
            changes=[],
            notes="Team baseline: all files copied without modification.",
        )
~~~

Save the class in **src/synthdfbench/plugins/team_baseline.py**. Add its import and
registration inside **default_registry()** in registry.py to make it available
through the CLI:

~~~python
from .team_baseline import TeamBaseline
registry.register("mutator", TeamBaseline())
~~~

Then select it with:

~~~text
synthdfbench generate --mutator team-baseline --severity 0
~~~

For library use, a caller can instead inject a registry:

~~~python
from pathlib import Path
from synthdfbench.config import Settings
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.registry import default_registry
from synthdfbench.plugins.team_baseline import TeamBaseline

registry = default_registry()
registry.register("mutator", TeamBaseline())
settings = Settings(
    output_dir=Path("cases"),
    run=RunConfig(
        seed=42,
        mutator=PluginSelection(name="team-baseline"),
    ),
)
case_dir = generate_case(settings, registry=registry)
~~~

## Options

Create an options class derived from Contract in models.py, using constrained
Pydantic fields. Assign it to the plugin's options_model. All accepted defaults
are expanded into the stored recipe before generation.

~~~python
from pydantic import Field
from synthdfbench.models import Contract

class ExampleOptions(Contract):
    page_size: int = Field(default=4096, strict=True, ge=512, le=65536)
~~~

Place plugin-specific options under the appropriate TOML table, for example
**[run.mutator.options]**. Avoid placing operator-specific parameters on the
shared RunConfig. The CLI's **plugins** command shows each options schema.
Evaluator options are currently available through the Python API's
PluginSelection; the CLI exposes evaluator selection only.

## Integration checklist

- Return the documented result type; do not write manifest.json yourself.
- Write outputs only under ctx.work_dir. Declare every emitted artifact file.
- Treat source bundles and the ground-truth model as immutable, including nested lists.
- Close SQLite connections and all file handles before returning.
- Use ctx.rng() once per call for repeatability; document any other nondeterminism.
- Reject unsupported input formats, options, and severity levels explicitly.
- Record actual modified files and operations, not just a requested severity.
- Keep timestamps and units explicit in semantic ground truth.
- Package mutated evidence without clean copies, mutation descriptions, or answer keys.
- Write contract tests, then run one generation and evaluation through the CLI.

## Member-specific first integration

| Member | First useful deliverable | Integration check |
|---|---|---|
| 2 | A realistic SQLite profile with 10 known records | Open clean DB, compare each field against independent semantic truth |
| 3 | One justified mutation operator | Preserve clean hash, check intended changes, inspect mutation log |
| 4 | One real filesystem/disk-image format | Mount/inspect it and confirm only intended mutated files are included |
| 5 | One real tool export adapter | Normalize known correct/incorrect/missing records and check confusion counts |

The core tests include multi-file sidecar transport, failed-stage cleanup, input
preservation, deterministic demo evidence, duplicate-ID handling, and CLI execution.
Use these as examples; additional plugins need tests specific to their semantics.
Changes to matching, image layout, or corruption behavior require new plugin
versions so old manifests remain meaningful.


## Existing image-builder integration

`fat16-image` implements the same ImageBuilder interface as `zip-bundle`. It
accepts `volume_size_mib` (strict integer 16–256), receives the mutated bundle and
returns `ArtifactSet(format="raw-fat16", primary="evidence.dd", files=["evidence.dd"])`.
The core computes final hashes and case metadata. Keep IDs and manifest writing
in that core rather than importing a second repository implementation. See the
[image guide](fat16-image.md) for supported flat filenames and exact-byte tests.
