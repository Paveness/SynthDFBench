from pathlib import Path

import pytest

from synthdfbench.config import Settings
from synthdfbench.errors import SynthDFBenchError
from synthdfbench.models import PluginSelection, RunConfig
from synthdfbench.pipeline import generate_case
from synthdfbench.plugins.builtin import SQLiteDemoGenerator
from synthdfbench.plugins.registry import default_registry
from synthdfbench.reproducibility import reproduce_case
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
