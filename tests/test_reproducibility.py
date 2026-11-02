import json
from pathlib import Path

import pytest

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.experiments import validate_experiment
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.builtin import SQLiteDemoGenerator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reproducibility import generate_batch, reproduce_case
from synthdfbench.storage import bundle_hashes
from synthdfbench.validation import validate_case


def recipe():
    return RunConfig(generator=PluginSelection(name="sqlite-demo", options={"records": 20}),
                     mutator=PluginSelection(name="sqlite-demo-title-bitflip"), severity=.2)


def test_reproduction_compares_bytes_and_keeps_source(tmp_path):
    source = generate_case(Settings(output_dir=tmp_path / "original", run=recipe()), case_id="CASE-SOURCE")
    before = validate_case(source)
    result = reproduce_case(source, tmp_path / "copies", case_id="CASE-COPY")
    after = validate_case(result)
    for stage in ("clean", "mutated", "evidence"):
        assert bundle_hashes(source, getattr(before, stage)) == bundle_hashes(result, getattr(after, stage))
    assert validate_case(source) == before
    with pytest.raises(SynthDFBenchError, match="already exists"):
        reproduce_case(source, tmp_path / "copies", case_id="CASE-COPY")


def test_reproduction_mismatch_is_not_published(tmp_path):
    source = generate_case(Settings(output_dir=tmp_path / "original", run=recipe()), case_id="CASE-SOURCE")

    class ChangedGenerator(SQLiteDemoGenerator):
        def generate(self, ctx, options):
            from dataclasses import replace
            return super().generate(replace(ctx, seed=ctx.seed + 1), options)

    registry = default_registry()
    registry._plugins["generator"]["sqlite-demo"] = ChangedGenerator()
    with pytest.raises(SynthDFBenchError, match="reproduction differs"):
        reproduce_case(source, tmp_path / "copies", case_id="CASE-CHANGED", registry=registry)
    assert not (tmp_path / "copies" / "CASE-CHANGED").exists()
    validate_case(source)


def test_batch_matching_seeds_and_invalid_input(tmp_path):
    batch = generate_batch(recipe(), tmp_path, seeds=[7, 8], severities=[.4, .2], batch_id="BATCH-TEST")
    index = json.loads((batch / "batch.json").read_text())
    assert index["tool_status"] == "not_run"
    assert [item["seed"] for item in index["experiments"]] == [7, 8]
    for item in index["experiments"]:
        manifest = validate_experiment(batch / item["path"])
        assert manifest.baseline_config.seed == item["seed"]
        assert [case.severity for case in manifest.cases] == [0, .2, .4]
    with pytest.raises(ValueError, match="unique"):
        generate_batch(recipe(), tmp_path, seeds=[7, 7], severities=[.2], batch_id="BATCH-DUP")
    assert not (tmp_path / "BATCH-DUP").exists()


def test_batch_later_failure_rolls_back(tmp_path):
    class FailsOnSecond(SQLiteDemoGenerator):
        def generate(self, ctx, options):
            if ctx.seed == second_seed:
                raise RuntimeError("second seed failure")
            return super().generate(ctx, options)

    from synthdfbench.ids import stage_seed
    second_seed = stage_seed(8, "generator")
    registry = default_registry()
    registry._plugins["generator"]["sqlite-demo"] = FailsOnSecond()
    with pytest.raises(SynthDFBenchError, match="second seed failure"):
        generate_batch(recipe(), tmp_path, seeds=[7, 8], severities=[.2],
                       batch_id="BATCH-FAIL", registry=registry)
    assert not (tmp_path / "BATCH-FAIL").exists()
    assert list((tmp_path / ".locks").iterdir()) == []
