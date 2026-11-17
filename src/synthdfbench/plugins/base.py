from __future__ import annotations

import logging
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, TYPE_CHECKING

if TYPE_CHECKING:
    from ..wal_models import WalFixtureMetadata

from pydantic import BaseModel, JsonValue

from ..models import (
    ArtifactSet, EmptyOptions, GroundTruth, Metrics, MutationChange, PluginIdentity,
)


@dataclass(frozen=True)
class PluginContext:
    case_id: str
    seed: int
    work_dir: Path
    logger: logging.Logger

    def rng(self) -> random.Random:
        """Call once per invocation and keep the returned local RNG."""
        return random.Random(self.seed)


@dataclass(frozen=True)
class GenerationResult:
    artifacts: ArtifactSet
    ground_truth: GroundTruth
    fixture_metadata: WalFixtureMetadata | None = None


@dataclass(frozen=True)
class MutationResult:
    artifacts: ArtifactSet
    changes: list[MutationChange]
    notes: str = ""


@dataclass(frozen=True)
class EvaluationResult:
    metrics: Metrics
    matching_policy: str
    diagnostics: dict[str, JsonValue] | None = None


class Plugin(ABC):
    name: ClassVar[str]
    version: ClassVar[str]
    options_model: ClassVar[type[BaseModel]] = EmptyOptions

    @property
    def identity(self) -> PluginIdentity:
        return PluginIdentity(name=self.name, version=self.version)


class Generator(Plugin):
    @abstractmethod
    def generate(self, ctx: PluginContext, options: BaseModel) -> GenerationResult:
        """Write only to ctx.work_dir; return all artifact files and semantic truth."""
        raise NotImplementedError


class Mutator(Plugin):
    @abstractmethod
    def mutate(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        severity: float, options: BaseModel,
    ) -> MutationResult:
        """Read the clean bundle; write a separate bundle to ctx.work_dir."""
        raise NotImplementedError


class ImageBuilder(Plugin):
    @abstractmethod
    def build(
        self, ctx: PluginContext, source: ArtifactSet, source_dir: Path,
        options: BaseModel,
    ) -> ArtifactSet:
        """Package mutated files only; return all produced image/container files."""
        raise NotImplementedError


class Evaluator(Plugin):
    @abstractmethod
    def evaluate(
        self, ctx: PluginContext, truth: GroundTruth, results_path: Path,
        options: BaseModel,
    ) -> EvaluationResult:
        """Normalize a tool export and score it; leave the case and export unchanged."""
        raise NotImplementedError

