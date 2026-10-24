"""Validated GUI requests and one background generation job per local server."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, ValidationError

from .dashboard_data import DashboardStore
from .errors import SynthDFBenchError
from .experiment_models import ExperimentID, ExperimentPlan, PositiveSeverity
from .experiments import generate_experiment, new_experiment_id
from .models import Contract, PluginSelection, RunConfig
from .pipeline import STAGES
from .plugins.registry import Registry, default_registry


class CreationConflict(SynthDFBenchError):
    """An active job or a reused request prevents accepting this submission."""


class CreationRequest(Contract):
    # HTTP-only input contract, not a new saved experiment schema.
    request_id: UUID
    mode: Literal["corruption", "extraction"] = "corruption"
    experiment_id: ExperimentID | None = None
    # Text preserves all 63-bit seeds when submitted by a JavaScript browser.
    seed: Annotated[str, Field(pattern=r"^[0-9]{1,19}$")] = "12345"
    generator: PluginSelection
    mutator: PluginSelection
    image_builder: PluginSelection
    severities: list[PositiveSeverity] = Field(max_length=20)


def validation_message(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, item['loc'])) or 'recipe'}: {item['msg']}"
                     for item in error.errors(include_url=False, include_input=False))


class CreationJobs:
    def __init__(self, store: DashboardStore, *, registry: Registry | None = None, generator=None):
        self.store = store
        self.registry = registry or default_registry()
        self.generate = generator or generate_experiment
        self._lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="synthdfbench-generate")
        self._jobs: dict[str, dict] = {}
        self._requests: dict[str, CreationRequest] = {}
        self._latest: str | None = None

    def options(self) -> dict:
        plugins = self.registry.describe()
        plugins = {kind: [plugin for plugin in plugins[kind]
                          if kind != "mutator" or plugin["name"] != "noop"] for kind in STAGES}
        return {"plugins": plugins, "experiments_dir": str(self.store.experiments_dir),
                "max_severities": 20, "max_seed": str(2**63 - 1),
                "defaults": {"seed": "12345", "severities": [.1, .2, .4],
                    "generator": {"name": "sqlite-demo", "options": {"records": 200}},
                    "mutator": {"name": "sqlite-demo-title-bitflip", "options": {}},
                    "image_builder": {"name": "zip-bundle", "options": {}}}}

    def latest(self) -> dict | None:
        with self._lock:
            return dict(self._jobs[self._latest]) if self._latest else None

    def start(self, payload: dict) -> dict:
        try:
            request = CreationRequest.model_validate(payload)
            plan = ExperimentPlan(experiment_id=request.experiment_id or new_experiment_id(),
                                  severities=request.severities, mode=request.mode)
            run = RunConfig(seed=int(request.seed), generator=request.generator,
                            mutator=request.mutator, image_builder=request.image_builder)
            normalized = run.model_dump()
            for kind in STAGES:
                plugin, options = self.registry.resolve(kind, getattr(run, kind))
                normalized[kind] = {"name": plugin.name, "options": options.model_dump(mode="json")}
            run = RunConfig.model_validate(normalized)
        except ValidationError as error:
            raise ValueError(validation_message(error)) from error
        if request.mode == "extraction" and run.mutator.name != "noop":
            raise ValueError("Clean extraction requires the noop mutator.")
        if request.mode == "corruption" and run.mutator.name == "noop":
            raise ValueError("Choose a corruption method. The unchanged control is added automatically.")
        key = str(request.request_id)
        with self._lock:
            if key in self._jobs:
                if self._requests[key] != request:
                    raise CreationConflict("This submission ID was already used for a different recipe.")
                return dict(self._jobs[key])  # A retry must not generate a second automatic ID.
            if self._latest and self._jobs[self._latest]["status"] == "running":
                raise CreationConflict("An experiment is already being generated. Wait for it to finish.")
            destination = self.store.experiments_dir / plan.experiment_id
            if destination.exists() or destination.is_symlink():
                raise ValueError("That experiment ID already exists. Choose a new ID; saved experiments are preserved.")
            if (self.store.experiments_dir / ".locks" / plan.experiment_id).exists():
                raise CreationConflict("That experiment ID is reserved by another generation. Choose another ID.")
            job = {"request_id": key, "experiment_id": plan.experiment_id, "status": "running",
                   "case_count": len(plan.severities) + 1, "key": None,
                   "message": f"Generating and verifying {len(plan.severities) + 1} matching cases…",
                   "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None}
            self._jobs[key], self._requests[key], self._latest = job, request, key
            try:
                self._executor.submit(self._generate, key, run, plan)
            except Exception:
                del self._jobs[key], self._requests[key]
                self._latest = None
                raise
            return dict(job)

    def _generate(self, key: str, run: RunConfig, plan: ExperimentPlan) -> None:
        try:
            destination = self.generate(run, self.store.experiments_dir, severities=plan.severities,
                                        experiment_id=plan.experiment_id, registry=self.registry, mode=plan.mode)
            result = {"status": "succeeded", "key": destination.name,
                      "message": ("Clean extraction case generated and verified. External tool tests have not been run."
                                  if plan.mode == "extraction" else
                                  "Matching cases generated and verified. External tool tests have not been run.")}
        except Exception as error:
            logging.getLogger("synthdfbench.dashboard").exception("experiment creation failed")
            result = {"status": "failed", "key": None, "message": str(error)}
        with self._lock:
            self._jobs[key].update(**result, finished_at=datetime.now(timezone.utc).isoformat())

    def close(self) -> None:
        # Let atomic publication finish on a normal server shutdown.
        self._executor.shutdown(wait=True)
