from pathlib import Path

from .config import Settings
from .batches import BatchManifest
from .correction_models import RunAttributionCorrection
from .experiment_models import ExperimentManifest
from .models import EvaluationReport, GroundTruth, Manifest, MutationLog
from .report_models import ExperimentReport
from .robustness import RobustnessReport
from .storage import write_json
from .tool_run_models import ToolRun
from .wal_models import WalExpectedResults

SCHEMAS = {
    "batch": BatchManifest,
    "config": Settings, "manifest": Manifest, "ground_truth": GroundTruth,
    "mutation": MutationLog, "evaluation": EvaluationReport, "experiment": ExperimentManifest,
    "expected_results": WalExpectedResults,
    "tool_run": ToolRun,
    "run_attribution_correction": RunAttributionCorrection,
    "experiment_report": ExperimentReport,
    "robustness_report": RobustnessReport,
}


def schema_for(model: type) -> dict:
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **model.model_json_schema()}


def export_schemas(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for name, model in SCHEMAS.items():
        write_json(output / f"{name}.schema.json", schema_for(model), overwrite=True)

