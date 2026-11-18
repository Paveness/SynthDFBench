"""Explicit registration avoids importing arbitrary modules from case/config data."""

from pydantic import BaseModel

from ..errors import SynthDFBenchError
from ..models import PluginSelection
from .base import Evaluator, Generator, ImageBuilder, Mutator, Plugin

KINDS = {
    "generator": Generator, "mutator": Mutator,
    "image_builder": ImageBuilder, "evaluator": Evaluator,
}


class Registry:
    def __init__(self) -> None:
        self._plugins: dict[str, dict[str, Plugin]] = {kind: {} for kind in KINDS}

    def register(self, kind: str, plugin: Plugin) -> None:
        if kind not in KINDS or not isinstance(plugin, KINDS[kind]):
            raise SynthDFBenchError(f"invalid plugin type for {kind!r}")
        identity = plugin.identity  # Validate name/version at registration.
        if identity.name in self._plugins[kind]:
            raise SynthDFBenchError(f"duplicate {kind} plugin: {identity.name}")
        self._plugins[kind][identity.name] = plugin

    def resolve(self, kind: str, selection: PluginSelection) -> tuple[Plugin, BaseModel]:
        plugin = self._plugins.get(kind, {}).get(selection.name)
        if plugin is None:
            choices = ", ".join(sorted(self._plugins.get(kind, {}))) or "(none)"
            raise SynthDFBenchError(
                f"unknown {kind} plugin {selection.name!r}; available: {choices}"
            )
        return plugin, plugin.options_model.model_validate(selection.options)

    def describe(self) -> dict[str, list[dict]]:
        return {
            kind: [
                {
                    **plugin.identity.model_dump(),
                    "options_schema": plugin.options_model.model_json_schema(),
                }
                for _, plugin in sorted(plugins.items())
            ]
            for kind, plugins in self._plugins.items()
        }


def default_registry() -> Registry:
    from .fat16_image import Fat16ImageBuilder
    from .sqlite_extraction import SQLiteExtractionGenerator, SQLiteExtractionEvaluator
    from .chrome_visits import SQLiteChromeVisitsGenerator, ChromeVisitsCSVEvaluator
    from .builtin import DemoCSVEvaluator, NoOpMutator, SQLiteDemoGenerator, ZipBundleBuilder
    from .sqlite_tail_truncate import SQLiteTailTruncationMutator
    from .sqlite_demo_title_bitflip import SQLiteDemoTitleBitFlipMutator
    from .result_evaluators import AutopsyCSVEvaluator, GenericCSVEvaluator
    from .member3 import (
        SQLiteChromeHistoryGenerator, Member3DatabaseTruncationMutator,
        Member3PartialPageOverwriteMutator,
    )

    from .chrome_downloads import SQLiteChromeDownloadsGenerator
    from .android_sms import SQLiteAndroidSMSGenerator
    from .sqlite_wal import SQLiteChromeWALGenerator, SQLiteWALTailTruncationMutator, SQLiteWALURLsCSVEvaluator
    from .member3_wal import (
        SQLiteChromeWALDamageGenerator, Member3WALTailTruncationMutator,
        Member3WALPartialFrameMutator, Member3WALPayloadOverwriteMutator,
    )

    registry = Registry()
    registry.register("generator", SQLiteChromeWALGenerator())
    registry.register("mutator", SQLiteWALTailTruncationMutator())
    registry.register("evaluator", SQLiteWALURLsCSVEvaluator())
    registry.register("generator", SQLiteDemoGenerator())
    registry.register("generator", SQLiteExtractionGenerator())
    registry.register("generator", SQLiteChromeHistoryGenerator())
    registry.register("generator", SQLiteChromeVisitsGenerator())
    registry.register("generator", SQLiteChromeWALDamageGenerator())
    registry.register("generator", SQLiteChromeDownloadsGenerator())
    registry.register("generator", SQLiteAndroidSMSGenerator())
    registry.register("mutator", NoOpMutator())
    registry.register("mutator", SQLiteTailTruncationMutator())
    registry.register("mutator", SQLiteDemoTitleBitFlipMutator())
    registry.register("mutator", Member3DatabaseTruncationMutator())
    registry.register("mutator", Member3PartialPageOverwriteMutator())
    registry.register("mutator", Member3WALTailTruncationMutator())
    registry.register("mutator", Member3WALPartialFrameMutator())
    registry.register("mutator", Member3WALPayloadOverwriteMutator())
    registry.register("image_builder", ZipBundleBuilder())
    registry.register("image_builder", Fat16ImageBuilder())
    registry.register("evaluator", DemoCSVEvaluator())
    registry.register("evaluator", SQLiteExtractionEvaluator())
    registry.register("evaluator", ChromeVisitsCSVEvaluator())
    registry.register("evaluator", GenericCSVEvaluator())
    registry.register("evaluator", AutopsyCSVEvaluator())
    return registry

